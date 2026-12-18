"""The eval suite as a Langfuse experiment.

The cases in evals/cases/ are synced into the dataset `bie-eval-cases`, one item per case
file. A run sends every item through the same flow, the same structural graders and the
same judge as `evals.run`, and records each grade as a score on the item's trace, so prompt
versions can be compared run against run in Langfuse.

This spends money exactly as `bie eval run` does, and is bound by the same rule: never run
it without the owner asking for that run. Unlike the local runner it caches nothing but
round one, because a run that skips cases cannot be compared with the last one.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from langfuse import Evaluation

from bie import tracing
from bie.claude import build_client
from bie.errors import BieError
from bie.schemas import Round
from evals import graders, run
from evals.rubric import RubricResult, load_rubric

DATASET = "bie-eval-cases"

# Keys of a case file that describe the behaviour expected, not the founder's input.
_EXPECTED = ("phase", "expect_reask", "graders")
# Keys of a case file that say where it came from and which slice it covers.
_PROVENANCE = ("source", "session_id", "dataset_role", "answer_quality")


def case_to_item(case: dict) -> dict:
    """A case file as a dataset item: what the founder says, and what must come back."""
    stem = Path(case["path"]).stem
    return {
        "id": f"bie-{stem}",
        "input": {
            "idea": case["idea"],
            "answers": case.get("answers", ""),
            "attachments": case.get("attachments", []),
        },
        "expected_output": {
            "phase": case.get("phase", "verdict"),
            "expect_reask": case.get("expect_reask", False),
            "graders": case.get("graders", []),
        },
        "metadata": {
            "case": case["name"],
            "file": f"evals/cases/{stem}.yaml",
            "max_searches": case.get("max_searches"),
            "rubric": case.get("rubric", True),
            **{k: case[k] for k in _PROVENANCE if k in case},
        },
    }


def item_to_case(input: dict, expected_output: dict, metadata: dict) -> dict:
    """Back to the shape evals.run works on."""
    case = {
        "name": metadata["case"],
        "path": str(run.CASES_DIR.parent.parent / metadata["file"]),
        "idea": input["idea"],
        "answers": input.get("answers", ""),
        "attachments": input.get("attachments", []),
        "rubric": metadata.get("rubric", True),
        **{k: expected_output[k] for k in _EXPECTED if k in expected_output},
    }
    if metadata.get("max_searches") is not None:
        case["max_searches"] = metadata["max_searches"]
    return case


def evaluations(
    results: list[graders.GradeResult], scored: RubricResult | None, failures: int
) -> list[Evaluation]:
    """Every grade as a Langfuse score: graders pass/fail, rubric 1-5, quality 0-100."""
    scores = [
        Evaluation(name=f"grader:{r.name}", value=r.passed, comment=r.detail or None)
        for r in results
    ]
    if scored is not None:
        scores += [
            Evaluation(name=f"rubric:{k}", value=v, comment=scored.evidence.get(k))
            for k, v in scored.scores.items()
        ]
        scores.append(Evaluation(name="quality", value=scored.score))
    scores.append(Evaluation(name="passed", value=failures == 0))
    return scores


def sync_dataset(langfuse: Any, cases: list[dict]) -> None:
    """Create the dataset if it is missing and upsert one item per case, keyed by file."""
    try:
        langfuse.get_dataset(DATASET)
    except Exception as exc:
        if type(exc).__name__ != "NotFoundError":
            raise  # down or unauthorised is not "missing"
        langfuse.create_dataset(
            name=DATASET,
            description="The graded eval cases from evals/cases/, one item per file.",
        )
    for case in cases:
        langfuse.create_dataset_item(dataset_name=DATASET, **case_to_item(case))


def _pass_rate(*, item_results: list, **_: Any) -> Evaluation:
    passed = [e.value for r in item_results for e in r.evaluations if e.name == "passed"]
    rate = sum(passed) / len(passed) if passed else 0.0
    return Evaluation(name="pass_rate", value=rate, comment=f"{sum(passed)}/{len(passed)}")


def _mean_quality(*, item_results: list, **_: Any) -> Evaluation | None:
    values = [e.value for r in item_results for e in r.evaluations if e.name == "quality"]
    if not values:
        return None
    return Evaluation(name="mean_quality", value=round(sum(values) / len(values), 1))


def main(
    production: bool = False,
    use_rubric: bool = True,
    only: list[str] | None = None,
    run_name: str | None = None,
) -> int:
    settings = run.eval_settings(production)
    if (refused := run.refuse_to_run(settings)) is not None:
        return refused
    langfuse = tracing.client()
    if langfuse is None:
        print(
            "No LANGFUSE_PUBLIC_KEY/LANGFUSE_SECRET_KEY set; run `bie eval run` instead.",
            file=sys.stderr,
        )
        return 1

    cases = run.load_cases(run.CASES_DIR)
    sync_dataset(langfuse, cases)
    items = langfuse.get_dataset(DATASET).items
    known = {case_to_item(c)["id"] for c in cases}
    items = [i for i in items if i.id in known]  # items whose case file is gone are ignored
    if only:
        items = [i for i in items if any(o in i.id or o in i.metadata["case"] for o in only)]
        if not items:
            print(f"No case matches {only}.", file=sys.stderr)
            return 1

    client = build_client()
    judge_client = build_client(judge=True)
    rubric = load_rubric() if use_rubric else None

    def task(*, item: Any, **_: Any) -> dict:
        case = item_to_case(item.input, item.expected_output, item.metadata)
        run_settings = run.case_settings(case, settings, production)
        try:
            round_, cost = run._run_case(case, run_settings, client)
        except BieError as exc:
            return {"error": f"{exc.message} [{exc.code}] {(exc.detail or '')[:400]}"}
        return {"round": round_.model_dump(mode="json"), "cost_usd": round(cost, 4)}

    def grade(*, input: dict, output: dict, expected_output: dict, metadata: dict, **_: Any):
        if "error" in output:
            return [
                Evaluation(name="grader:run", value=False, comment=output["error"]),
                Evaluation(name="passed", value=False),
            ]
        case = item_to_case(input, expected_output, metadata)
        round_ = Round.model_validate(output["round"])
        results = run._grade(case, round_)
        failures = [r for r in results if not r.passed]
        scored = None
        if rubric is not None and case.get("rubric", True):
            judge_settings = run.case_settings(case, settings, production)
            scored, judged = run.judge_case(case, round_, judge_settings, judge_client, rubric)
            failures += judged
            results += [r for r in judged if r.name == "rubric"]
        return evaluations(results, scored, len(failures))

    result = langfuse.run_experiment(
        name="bie-eval-suite",
        run_name=run_name,
        description="Structural graders and the rubric judge over every eval case.",
        data=items,
        task=task,
        evaluators=[grade],
        run_evaluators=[_pass_rate, _mean_quality],
        # Groq's free tier is rate limited per minute: parallel cases only queue there.
        max_concurrency=1 if settings.provider == "groq" else settings.concurrency,
        metadata={
            "provider": settings.provider,
            "model": settings.model,
            "judge_model": settings.judge_model if use_rubric else "none",
            "prompt_label": settings.prompt_label,
            "production": str(production),
        },
    )
    langfuse.flush()
    print(result.format())
    passed = [e.value for r in result.item_results for e in r.evaluations if e.name == "passed"]
    return 0 if passed and all(passed) and len(passed) == len(items) else 1
