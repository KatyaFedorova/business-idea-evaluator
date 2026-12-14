# Plan: Langfuse tracing, prompts and experiments

**Branch**: `003-langfuse` | **Date**: 2026-12-10 | **Constitution**: 1.2.0

## Goal

See every model call a founder's session makes, manage the prompts outside the code, and
run the eval suite as Langfuse experiments so prompt versions can be compared over time.

## Decisions

- **Prompt source of truth is Langfuse.** The app fetches each prompt by label
  (`BIE_PROMPT_LABEL`, default `production`). The eval suite fetches `BIE_EVAL_PROMPT_LABEL`
  (default `staging`): a new version is labelled `staging`, evals run against it, and only
  then is `production` moved to it in the Langfuse UI. The files in `src/bie/prompts/` are
  the fallback when Langfuse is unreachable or not configured; `bie prompts pull` refreshes
  them from `production`, `bie prompts push` uploads local edits as a new `staging` version.
- **One generation per model call**, created in `bie.claude.complete`, the single path to
  every provider. This covers Anthropic and Groq alike, which an Anthropic-only
  OpenTelemetry instrumentor would not. Model, token usage, the cost `pricing.py` computed,
  thinking, and the linked system prompt are recorded on it.
- **One trace per round, one session per founder conversation.** The browser already holds
  a session id; it now sends it, and every round's trace carries it.
- **Web searches** are `tool` observations beside the generation that ran them.
- **Experiments reuse the suite.** `evals/cases/*.yaml` sync into the dataset
  `bie-eval-cases`; `bie eval run --langfuse` runs the same flow, the same structural
  graders and the same judge, and records each as a score. Still never run unasked.
- **Off without keys.** No `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` means every tracing
  call is a no-op and prompts come from disk. `tests/conftest.py` clears the keys so
  `pytest` stays offline even with a populated `.env`.

## Dependency justification (Principle IV)

`langfuse` (pinned `>=5.3,<6`). Replacing it means writing an OTLP exporter, a prompt
cache with label resolution, and an experiment/score API client: far beyond fifty lines.
It is the only new runtime dependency.

## Privacy

Founders' ideas and attachments' extracted text are recorded in traces. Attachments sent
as files appear as file ids, not bytes. Self-host or pick the Langfuse region accordingly.
