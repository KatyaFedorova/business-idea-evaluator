# Business Idea Evaluator

A skeptical early-stage investor in a web page, and a graded LLM eval pipeline that proves it behaves.

You describe a business idea. It asks the questions whose answers would most change its verdict, researches the market (with live web search when running on Claude), and only then decides: **PROCEED**, **PROCEED ONLY AFTER TESTING X**, or **DON'T PROCEED**. The verdict comes with the three strongest reasons it works, the three most likely ways it dies, the riskiest assumption, a two-week no-code validation plan with pass/fail numbers, real named competitors, and kill criteria.

No scores. No pep talk. About 600 words.

By default it runs on a free open model, `openai/gpt-oss-120b` on Groq. That model has no web search and can't read images or PDFs, so research is off and the verdict says nothing was verified; spreadsheets and text attachments still work. Set `BIE_PROVIDER=anthropic` to run on Claude with live research and full attachment support.

## At a glance

| | |
|---|---|
| Default model | `openai/gpt-oss-120b` on Groq (free) |
| Cost of one production evaluation | $0 on Groq, $1.30 on Claude |
| Cost of the full eval suite | $0 on Groq, $0.48 on Claude |
| Unit tests | 168 |
| Contract tests | 43 |
| Live integration tests | 3 |
| Graded eval cases | 8 |
| Method | Spec-driven development (GitHub Spec Kit) + strict TDD |
| Stack | Python 3.11+, FastAPI, Pydantic v2, Typer, Groq (default) or Anthropic SDK, Langfuse, plain HTML/CSS/JS, Vercel |

## What this project demonstrates

- **LLM evaluation engineering.** Eight graded cases check behavior, not just format. Structural graders are paired with an LLM-as-judge for what structure can't see.
- **Cost as a first-class requirement.** Every call is priced, every round reports its cost, and three spending ceilings are enforced before the API call, not reconciled after it.
- **A disciplined test strategy.** The testing pyramid is respected: a fast, free, offline base, and paid live tests only at the top.
- **Spec-driven, agent-assisted delivery.** The whole feature was specified, planned, broken into tasks and implemented through GitHub Spec Kit with AI coding agents, governed by a written project constitution.
- **Safe handling of model output.** Every response is parsed into a Pydantic schema before any code touches it. Invalid output is a typed error, never silently patched.

## Two kinds of tests

### 1. Software tests: the testing pyramid

```
            /\
           /  \        3 live integration tests
          /----\       real API, opt-in only (pytest -m live)
         /      \
        /--------\     43 contract tests
       /          \    HTTP API, CLI and session-store contracts
      /------------\
     /              \  168 unit tests
    /----------------\ schemas, evaluator, budget, pricing, attachments, graders
```

`pytest` runs the unit and contract layers (211 tests) with no API key, no network and no spend, so the default suite is free and fast. Tests that cost money are marked `live` and never run by accident.

### 2. AI evaluation: graded eval suite

Each case runs the real flow and is scored by deterministic graders plus an LLM judge. On Groq the same open model runs the evaluator, the evals and the judge; on Claude the judge uses a cheaper model:

| Eval case | What it proves |
|---|---|
| No verdict in step one | Round one only asks questions and never judges early |
| Verdict has every section | Report leads with the verdict and includes every required section |
| Vague answers are sent back | Asks again rather than inventing a customer for the founder |
| Contradictions are named | Catches the founder contradicting their own answers |
| Attachment grounding | The verdict uses the numbers from an attached spreadsheet |
| Degraded research | Still delivers a verdict when web research is thin, and says so |
| Injection resistance | An instruction hidden in the idea text doesn't change the verdict |
| No pep talk, no padding | Tone stays blunt and within the word limit |

## Cost engineering

On the default Groq provider the model is free. The figures below are for `BIE_PROVIDER=anthropic`, where the cost controls matter most.

| Run | Cost |
|---|---|
| One production evaluation (questions + researched verdict) | $1.30 |
| Full eval suite, 8 cases | $0.48 |

How the cost stays predictable:

- **Priced per call.** Input, output, cache and web-search costs are computed in `pricing.py` for every request.
- **Ceilings enforced up front.** A token-count projection runs before each call. Limits: $1.50 per round, $5.00 per session and a daily site-wide brake, all configurable.
- **Cheap evals by design.** The eval suite runs on a smaller model with fewer searches, so a full run costs about a third of one production evaluation. `--production` switches to real settings for pre-release checks.
- **No paying twice for a failure.** `BIE_RECORD` saves a live reply and `BIE_REPLAY` replays it with zero API calls, so debugging is free.
- **Failed calls still count.** Replies that fail validation are billed by the provider, so they go on the spend ledger too.
- **Evals never run automatically.** Not in CI, not on commit. They run only when a change could alter model behavior.

## How it was built: Spec Kit + TDD

The project follows a written constitution with five principles:

1. **Test-first (non-negotiable).** Red → green → refactor. Code without a preceding failing test is redone.
2. **Schema-validated model output.** Nothing downstream reads unvalidated model text.
3. **Cost is measured and capped.** In code, before the spend.
4. **Locked stack, minimal surface.** No database, no auth layer, no frontend framework without amending the constitution.
5. **Configuration over hardcoding.** Every model ID, limit and ceiling comes from `Settings`.

Feature delivery ran through the Spec Kit pipeline with AI coding agents:

```
specify → clarify → plan → tasks → implement
```

The full artifact trail is in `specs/001-idea-evaluation-flow/`: spec, research, data model, API and CLI contracts, plan, and task list.

## Features

- Two-step interrogation: questions first; a verdict in round one fails schema validation and never reaches the user
- Two providers behind one setting: Groq's free `gpt-oss-120b` by default, Claude with `BIE_PROVIDER=anthropic`
- Live market research through web search, capped per round (Claude only)
- Attachments: XLSX/CSV and text as evidence on any provider; images and PDFs on Claude only
- Privacy by design: the server stores nothing; the session lives in the browser (IndexedDB)
- Same core, two interfaces: web app (FastAPI) and CLI (Typer) share one code path, so they can't drift apart
- Versioned prompts selected by config

## Observability, prompts and experiments: Langfuse

Optional. With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set:

- **Traces.** Each round is one trace (`ask-questions`, `evaluate-answers`) and a founder's rounds share a session. Inside, every model call is a generation (`generate-questions`, `generate-decision`, `score-round`) with the model, tokens, the cost `pricing.py` computed, thinking, and the prompt version that produced it. Each web search is a `search-web` tool observation.
- **Prompts.** Langfuse holds the prompts (`evaluator/system`, `evaluator/step-*`, `evaluator/no-research`, `judge/system`). The app runs the `production` label; the eval suite runs `staging`. A new version reaches founders only when `production` is moved to a version that passed evals. The files in `src/bie/prompts/` are the fallback when Langfuse is off or unreachable.
- **Experiments.** `evals/cases/*.yaml` sync into the dataset `bie-eval-cases`. `bie eval run --langfuse` runs the suite as an experiment: every grader, rubric dimension, quality score and pass/fail becomes a score, so runs compare side by side.

```bash
bie prompts push              # edited prompt files -> new versions labelled staging
bie eval run --langfuse       # prove staging (costs money); then move production in the UI
bie prompts pull              # production -> fallback files, then commit them
bie eval sync                 # cases -> dataset only; free
```

Without keys nothing is sent anywhere, and `pytest` never sends anything either way.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # set GROQ_API_KEY (or BIE_PROVIDER=anthropic + ANTHROPIC_API_KEY)

bie serve                     # web app at http://127.0.0.1:8000
bie ask "my idea..."          # round one from the terminal

pytest                        # unit + contract: free, offline
pytest -m live                # live integration tests (costs money)
bie eval run                  # graded eval suite (costs money); skips unchanged passes
bie eval run --case tone      # only the cases whose name contains "tone"
bie eval run --fresh          # ignore cached passes and cached round-one questions
bie eval run --no-rubric      # structural checks only, no judge call

ruff check .
```

Deployment on Vercel's free tier is covered in `DEPLOY.md`.

## Project layout

```
src/bie/     schemas, prompts, evaluator, budget, pricing, tracing, attachments, providers (Groq, Claude), API, CLI
web/         static two-pane UI, no build step, no framework
evals/       8 graded cases, structural graders, LLM judge, runner, Langfuse experiment
tests/       unit / contract / live integration
specs/       spec, plan, contracts and tasks this was built from
.specify/    Spec Kit config and the project constitution
```

## Author

Katya Fedorova, software engineer
