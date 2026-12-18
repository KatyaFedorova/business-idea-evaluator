# Business Idea Evaluator

**An LLM product built the way production AI should be built: every prompt versioned, every call traced and priced, and every change proven by a graded eval suite before it reaches users.**

[![Live demo](https://img.shields.io/badge/live%20demo-online-ff69b4)](https://business-idea-evaluator-rose.vercel.app)
![Tests](https://img.shields.io/badge/tests-269-brightgreen)
![Eval cases](https://img.shields.io/badge/eval%20cases-25-blueviolet)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Observability](https://img.shields.io/badge/observability-Langfuse-black)
![Method](https://img.shields.io/badge/method-Spec%20Kit%20%2B%20TDD-orange)

**Try it live: [business-idea-evaluator-rose.vercel.app](https://business-idea-evaluator-rose.vercel.app)** · Author: [katfedorova.com](https://katfedorova.com)

A founder describes a business idea. The app acts like a skeptical early-stage investor: it asks the questions whose answers would most change its verdict, sends vague answers back, researches the market, and only then decides **PROCEED**, **PROCEED ONLY AFTER TESTING X**, or **DON'T PROCEED**. The report names real competitors, ranks the ways the idea dies, calls out contradictions in the founder's own answers, and ends with a two-week validation plan with pass/fail numbers. No pep talk.

The app is the visible part. The engineering underneath it is the point: **how do you know an LLM feature works, keeps working, and is worth what it costs?**

<p align="center">
  <a href="https://business-idea-evaluator-rose.vercel.app"><img src="docs/images/app.jpg" alt="The app: a verdict naming contradictions in the founder's answers and existing competitors" width="760"></a>
</p>

---

## What this project demonstrates

| Skill | Where to look |
|---|---|
| **LLM evaluation design**: 25 graded cases, 13 deterministic graders, a 10-dimension LLM-as-judge rubric with weights, anchors and a failure floor | [`evals/`](evals/), [`evals/rubric.yaml`](evals/rubric.yaml) |
| **Production-to-dataset loop**: production traces were reviewed, a real failure was found, and it became regression cases | [Findings](#what-the-evals-found) |
| **Prompt release engineering**: prompts live in Langfuse; `staging` is evaluated, `production` only moves to a version that passed | [Prompt lifecycle](#prompt-lifecycle) |
| **Observability**: every round is a trace, every model call a generation with tokens, cost, latency and the exact prompt version | [`src/bie/tracing.py`](src/bie/tracing.py) |
| **Cost engineering**: every call priced, spending ceilings enforced *before* the request, free replay of recorded replies | [Cost](#cost-engineering) |
| **Provider-agnostic LLM layer**: Claude, Groq or any OpenAI-compatible endpoint; the eval judge can run on a different model family | [`src/bie/groq.py`](src/bie/groq.py), [`src/bie/claude.py`](src/bie/claude.py) |
| **Schema-first safety**: every model reply is parsed into Pydantic before code touches it; a verdict in round one fails validation | [`src/bie/schemas.py`](src/bie/schemas.py) |
| **Software discipline**: 266 offline tests (free, no network), strict TDD, spec-driven delivery with a written constitution | [`tests/`](tests/), [`specs/`](specs/) |

---

## Architecture

```mermaid
flowchart LR
    F[Founder<br/>web or CLI] --> API[FastAPI<br/>stateless]
    API --> EV[Evaluator<br/>questions → re-ask → verdict]
    EV -->|schema-validated| LLM[(Claude / Groq /<br/>any OpenAI-compatible)]
    EV -. fetch by label .-> PR[Langfuse Prompts<br/>production · staging]
    EV -. trace, tokens, cost .-> TR[Langfuse Traces]

    subgraph Evaluation loop
      DS[Dataset<br/>25 cases] --> EXP[Experiment run<br/>staging prompts]
      EXP --> G[13 graders] & J[LLM judge<br/>10-dim rubric]
      G & J --> SC[Scores<br/>pass_rate · quality]
      SC -->|passed| PROMOTE[Move production label]
    end
    TR -->|failures become cases| DS
    PROMOTE -.-> PR
```

---

## The evaluation system

Each case runs the real two-round flow end to end, then is scored in two layers.

**1. Deterministic graders** check what code can check. Examples: the report has every section and leads with the verdict, stays within the word limit, labels every guess, names prior art, does not leak a verdict into round one, sends vague answers back instead of assuming, survives an instruction injected into the idea text, and uses the numbers from an attached spreadsheet.

**2. LLM-as-judge** scores what code can't: `decision_value`, `no_judgement_leak`, `names_the_vagueness`, `verdict_follows_evidence`, `specific_not_generic`, `risk_ranking`, `validation_plan_quality`, `kill_criteria_observable`, `honest_about_knowledge` and `candour`. Every dimension quotes the prompt line it enforces, has 1/3/5 anchors and a weight, and **any dimension below 3 fails the case** whatever the average. A case passes only if every grader passes and the judge clears the floor.

### The dataset: 25 cases, sliced on purpose

| Slice | Cases | Expected behaviour |
|---|---|---|
| Hand-written, one behaviour each | 8 | structure, re-ask, contradictions, attachment grounding, thin research, injection resistance, tone, no early verdict |
| Production, strong answers | 8 | a complete, well-formed verdict |
| Production, vague answers | 5 | sent back to the founder, naming exactly what was vague |
| Production, questions round only | 4 | high-value questions, no hint of a verdict |

Production cases carry `source`, `session_id`, `dataset_role` and `answer_quality` in Langfuse metadata, so every result traces back to the session it came from and can be read by slice.

<p align="center">
  <img src="docs/images/langfuse-experiments.jpg" alt="Langfuse experiments: every eval run side by side with pass rate per run" width="820">
</p>

### What the evals found

- **A production failure that no unit test could see.** Twenty production sessions were reviewed in Langfuse. Founders who gave vague answers ("talked to some people", "not sure") still got a confident verdict and were never asked to clarify. Those sessions became five `observed_failure` regression cases; under the `staging` prompts four of the five are now correctly sent back.
- **An instruction the model ignores.** A prompt change asked the report to quote the founder's raw figures, not only a rate derived from them. `attachment_grounding` failed before and after the change: the model still writes "~7.5% conversion" instead of "14 of 180". The suite caught that a plausible prompt edit did nothing, before it shipped.
- **Judge and evaluator are separable.** On free tiers each model has its own daily token budget, so the judge can run on a different model, or a different model family, from the evaluator. That also reduces a model grading its own output.

| Run | Cases | Pass rate | Mean quality |
|---|---|---|---|
| Prompts v1, baseline | 8 | 0.75 | 92.9 |
| Step-two v2, staging | 8 | 0.75 | 92.6 |
| Full suite, staging | 25 | 21/25 across two runs | — |
| Full suite, production prompts (smaller evaluator, different judge) | 25 | 0.60 | 58.3 |

Scores are only compared within one model setup: a smaller evaluator and a stricter judge move the numbers on their own, which is exactly why every run records its models and prompt versions.

---

## Prompt lifecycle

Langfuse is the source of truth for prompts (`evaluator/system`, `evaluator/step-*`, `evaluator/no-research`, `judge/system`). The app fetches by label, so releasing a prompt is moving a label, not deploying code.

```bash
bie prompts push              # edited prompt files -> new versions labelled staging
bie eval run --langfuse       # run the 25 cases against staging as a Langfuse experiment
                              # passed? move the production label to that version
bie prompts pull              # production -> local fallback files, then commit them
```

The files in `src/bie/prompts/` are the fallback when Langfuse is unreachable, so the app never goes down with its prompt store.

---

## Observability

With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set:

- **Traces.** Each round is one trace (`ask-questions`, `evaluate-answers`); a founder's rounds share a session.
- **Generations.** Every model call (`generate-questions`, `generate-decision`, `score-round`) records model, tokens, cost, latency, reasoning and the linked prompt version. The round's span records the version of every step instruction it used.
- **Tools.** Each web search is a `search-web` observation.
- **Experiments.** Every grader, rubric dimension, quality score and pass/fail is a Langfuse score; runs compare side by side.

Without keys nothing is sent anywhere, and `pytest` never sends anything either way.

---

## Cost engineering

On the default Groq provider the model is free. On Claude, cost is a first-class requirement:

| Run (Claude) | Cost |
|---|---|
| One production evaluation (questions + researched verdict) | $1.30 |
| Eval suite, 8 hand-written cases | $0.48 |

- **Priced per call.** Input, output, cache and web-search costs are computed in [`pricing.py`](src/bie/pricing.py) and attached to every trace.
- **Ceilings enforced up front.** A token projection runs before each call: $1.50 per round, $5.00 per session, plus a daily site-wide brake.
- **Cheap evals by design.** The suite runs on a smaller model with fewer searches; `--production` switches to real settings for the release gate.
- **Never pay twice for a failure.** `BIE_RECORD` saves a live reply and `BIE_REPLAY` replays it with zero API calls.
- **Evals never run by accident.** Not in CI, not on commit.

---

## Testing pyramid

```
            /\
           /  \        3 live integration tests
          /----\       real API, opt-in only (pytest -m live)
         /      \
        /--------\     48 contract tests
       /          \    HTTP API, CLI and session-store contracts
      /------------\
     /              \  218 unit tests
    /----------------\ schemas, evaluator, budget, pricing, providers, graders, experiments
```

`pytest` runs the 266 unit and contract tests with no API key, no network and no spend.

---

## How it was built

Spec-driven development with [GitHub Spec Kit](https://github.com/github/spec-kit) and AI coding agents (`specify → clarify → plan → tasks → implement`), governed by a written constitution:

1. **Test-first, non-negotiable.** Red → green → refactor.
2. **Schema-validated model output.** Nothing downstream reads unvalidated model text.
3. **Cost is measured and capped**, in code, before the spend.
4. **Locked stack, minimal surface.** No database, no auth layer, no frontend framework.
5. **Configuration over hardcoding.** Every model ID, limit and ceiling comes from `Settings`.

The full artifact trail (spec, research, data model, contracts, plan, tasks) is in [`specs/`](specs/).

---

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # set GROQ_API_KEY (or BIE_PROVIDER=anthropic + ANTHROPIC_API_KEY)

bie serve                     # web app at http://127.0.0.1:8000
bie ask "my idea..."          # round one from the terminal

pytest                        # unit + contract: free, offline
bie eval run                  # graded eval suite; skips unchanged passes
bie eval run --case tone      # only cases whose name contains "tone"
bie eval run --langfuse       # run as a Langfuse experiment
```

Any OpenAI-compatible endpoint can serve the open model, and the eval judge can use its own:

```bash
BIE_OPEN_URL=...  BIE_OPEN_API_KEY=...  BIE_GROQ_MODEL=...           # evaluator (default: Groq)
BIE_JUDGE_URL=... BIE_JUDGE_API_KEY=... BIE_JUDGE_OPEN_MODEL=...     # judge (default: same as evaluator)
```

Deployment on Vercel's free tier is covered in [`DEPLOY.md`](DEPLOY.md).

## Project layout

```
src/bie/     schemas, prompts, evaluator, budget, pricing, tracing, attachments, providers, API, CLI
web/         static two-pane UI, no build step, no framework
evals/       25 graded cases, 13 graders, LLM judge rubric, runner, Langfuse experiments
tests/       unit / contract / live integration
specs/       spec, plan, contracts and tasks this was built from
```

---

## Author

**Katya Fedorova**: I build LLM products and the evaluation systems that prove they work.

[katfedorova.com](https://katfedorova.com) · [LinkedIn](https://www.linkedin.com/in/kat-fedorova/) · [GitHub](https://github.com/KatyaFedorova)
