"""Eval cases as a Langfuse dataset, and grades as Langfuse scores."""

from __future__ import annotations

from pathlib import Path

from evals import experiment
from evals.graders import GradeResult
from evals.rubric import RubricResult
from evals.run import CASES_DIR, load_cases


def _case(stem: str) -> dict:
    [case] = [c for c in load_cases(CASES_DIR) if Path(c["path"]).stem == stem]
    return case


def test_case_becomes_an_item_with_a_stable_id():
    item = experiment.case_to_item(_case("attachment_grounding"))
    assert item["id"] == "bie-attachment_grounding"
    assert item["input"]["idea"].startswith("A subscription app")
    assert item["input"]["attachments"] == ["fixtures/preorders.csv"]
    assert item["expected_output"]["phase"] == "verdict"
    assert item["expected_output"]["graders"][0]["name"] == "references_attachment"
    assert item["metadata"]["case"] == "the verdict uses the attached numbers"
    assert item["metadata"]["max_searches"] == 0


def test_provenance_lands_in_metadata_not_input():
    case = {**_case("attachment_grounding"), "source": "production_trace", "session_id": "s1"}
    item = experiment.case_to_item(case)
    assert item["metadata"]["source"] == "production_trace"
    assert item["metadata"]["session_id"] == "s1"
    assert "source" not in item["input"] and "source" not in item["expected_output"]


def test_every_case_round_trips_through_an_item():
    for case in load_cases(CASES_DIR):
        item = experiment.case_to_item(case)
        back = experiment.item_to_case(item["input"], item["expected_output"], item["metadata"])
        for key in ("name", "idea", "answers", "graders", "phase", "attachments"):
            assert back.get(key) == case.get(key, back.get(key)), (case["name"], key)
        assert back.get("expect_reask", False) == case.get("expect_reask", False)
        assert back.get("max_searches") == case.get("max_searches")


def test_grades_become_scores():
    results = [GradeResult("report_structure", True), GradeResult("no_padding", False, "found")]
    scored = RubricResult(
        scores={"specificity": 4, "honesty": 2},
        evidence={"specificity": "names Opal", "honesty": "hedges"},
        score=62.5,
        below_floor=["honesty"],
    )
    scores = {e.name: e for e in experiment.evaluations(results, scored, failures=2)}
    assert scores["grader:report_structure"].value is True
    assert scores["grader:no_padding"].value is False
    assert scores["grader:no_padding"].comment == "found"
    assert scores["rubric:honesty"].value == 2
    assert scores["rubric:honesty"].comment == "hedges"
    assert scores["quality"].value == 62.5
    assert scores["passed"].value is False


def test_a_case_without_a_judge_still_scores():
    scores = {e.name for e in experiment.evaluations([GradeResult("x", True)], None, failures=0)}
    assert scores == {"grader:x", "passed"}
