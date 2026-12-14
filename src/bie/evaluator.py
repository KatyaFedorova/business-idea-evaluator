"""The two-step engine. Both the API and the CLI call these functions and nothing else.

Round one asks questions and must not evaluate. Round two researches and delivers the
verdict. Everything the founder types, uploads or links to is wrapped in a labelled data
block, because the prompt treats those blocks as material rather than instructions.

The system prompt and the step instructions come from `bie.prompts`: Langfuse when it is
configured, the files beside that module when it is not. Each round is one trace, and a
founder's rounds share the session id the browser sends.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from bie import prompts, tracing
from bie.attachments import content_blocks
from bie.budget import check_daily, check_round, check_session, project_round_cost
from bie.claude import build_client, complete, research_tools
from bie.config import Settings
from bie.errors import IdeaTooShort
from bie.schemas import (
    Attachment,
    FinalDecision,
    FounderMessage,
    QuestionSet,
    Round,
    RoundDecision,
)


def _block(label: str, body: str) -> str:
    return f"[{label}]\n{body}\n[/{label}]"


def _attachment_blocks(attachments: list[Attachment]) -> list[str]:
    blocks = []
    for a in attachments:
        if not a.readable:
            blocks.append(_block(f"ATTACHMENT {a.filename}", f"(could not be read: {a.error})"))
        elif a.text:
            blocks.append(_block(f"ATTACHMENT {a.filename}", a.text))
        else:
            blocks.append(
                _block(f"ATTACHMENT {a.filename}", f"({a.kind} file, sent with this message)")
            )
    return blocks


def _by_id(attachments: list[Attachment]) -> dict[str, Attachment]:
    return {a.id: a for a in attachments}


def render_questions(questions: QuestionSet) -> str:
    """How an earlier question round is replayed to the model: as plain text.

    Deliberately not the raw assistant blocks — those carry encrypted search content
    that must be echoed back byte for byte, and this application does not keep them.
    """
    lines = []
    if questions.note:
        lines.append(questions.note)
    lines += [f"{q.number}. {q.text}" for q in questions.questions]
    return "\n".join(lines)


def _founder_turn(
    label: str, messages: list[FounderMessage], attachments: list[Attachment]
) -> list[dict]:
    """Text in labelled blocks, images and PDFs as native content blocks."""
    index = _by_id(attachments)
    parts: list[str] = []
    native: list[dict] = []
    for message in messages:
        if message.text.strip():
            parts.append(_block(label, message.text.strip()))
        carried = [index[i] for i in message.attachment_ids if i in index]
        parts.extend(_attachment_blocks(carried))
        native.extend(content_blocks(carried))
    return [*native, {"type": "text", "text": "\n\n".join(parts)}]


def _transcript(
    idea: str, rounds: list[Round], answers: list[FounderMessage], attachments: list[Attachment]
) -> list[dict]:
    opening = [_block("IDEA", idea.strip())]
    native: list[dict] = []
    first_round = rounds[0] if rounds else None
    if first_round:
        for message in first_round.submission:
            carried = [a for a in attachments if a.id in message.attachment_ids]
            opening.extend(_attachment_blocks(carried))
            native.extend(content_blocks(carried))
    messages: list[dict] = [
        {"role": "user", "content": [*native, {"type": "text", "text": "\n\n".join(opening)}]}
    ]

    for round_ in rounds:
        # A re-ask round's submission is the answer that caused the re-ask: it comes first.
        if round_.kind != "questions" and round_.submission:
            messages.append(
                {
                    "role": "user",
                    "content": _founder_turn("ANSWER", round_.submission, attachments),
                }
            )
        if round_.questions is not None:
            messages.append({"role": "assistant", "content": render_questions(round_.questions)})
    messages.append({"role": "user", "content": _founder_turn("ANSWER", answers, attachments)})
    return messages


def _prompt_sources(*used: prompts.Prompt) -> dict[str, str]:
    return {p.name: p.source for p in used}


def ask_questions(
    idea: str,
    *,
    attachments: list[Attachment] | None = None,
    settings: Settings | None = None,
    client: Any | None = None,
    session_id: str | None = None,
) -> Round:
    """Round one. Refuses a too-short idea before spending anything."""
    settings = settings or Settings()
    attachments = attachments or []
    if len(idea.strip()) < settings.min_idea_chars:
        raise IdeaTooShort(
            f"Tell us a bit more — at least {settings.min_idea_chars} characters. "
            "Two or three sentences about who it is for and how it makes money."
        )
    client = client or build_client()

    with tracing.round_span(
        "ask-questions",
        session_id=session_id,
        input={"idea": idea.strip(), "attachments": [a.filename for a in attachments]},
    ) as span:
        system = prompts.get("evaluator/system", settings)
        step_one = prompts.get("evaluator/step-one", settings)
        text = "\n\n".join([_block("IDEA", idea.strip()), *_attachment_blocks(attachments)])
        content = [*content_blocks(attachments), {"type": "text", "text": text}]
        messages = [{"role": "user", "content": content}]

        projected = project_round_cost(
            client, model=settings.model, system=system.text, messages=messages, settings=settings
        )
        check_round(projected, settings)
        check_daily(projected, settings)

        reply = complete(
            client,
            system=system.text,
            instruction=step_one.text,
            messages=messages,
            schema=QuestionSet,
            effort=settings.question_effort,
            settings=settings,
            name="generate-questions",
            prompt=system.client,
        )
        round_ = Round(
            index=0,
            kind="questions",
            submitted_at=datetime.now(UTC),
            submission=[
                FounderMessage(text=idea.strip(), attachment_ids=[a.id for a in attachments])
            ],
            questions=reply.parsed,
            usage=reply.usage,
            cost_usd=reply.usage.cost_usd,
        )
        span.update(
            output=reply.parsed.model_dump(mode="json"),
            metadata={
                "cost_usd": round_.cost_usd,
                "projected_cost_usd": projected,
                "prompts": _prompt_sources(system, step_one),
            },
        )
        return round_


def evaluate(
    idea: str,
    *,
    rounds: list[Round],
    answers: list[FounderMessage],
    attachments: list[Attachment] | None = None,
    settings: Settings | None = None,
    client: Any | None = None,
    spent: float = 0.0,
    session_id: str | None = None,
) -> Round:
    """Round two onwards: research, then the verdict."""
    settings = settings or Settings()
    attachments = attachments or []
    client = client or build_client()

    with tracing.round_span(
        "evaluate-answers",
        session_id=session_id,
        input={
            "idea": idea.strip(),
            "answers": [m.text for m in answers],
            "attachments": [a.filename for a in attachments],
        },
        metadata={"round": len(rounds)},
    ) as span:
        system = prompts.get("evaluator/system", settings)
        messages = _transcript(idea, rounds, answers, attachments)
        tools = research_tools(settings) if settings.research_enabled else None

        projected = project_round_cost(
            client,
            model=settings.model,
            system=system.text,
            messages=messages,
            settings=settings,
            tools=tools,
        )
        check_round(projected, settings)
        check_session(spent=spent, projected=projected, settings=settings)
        check_daily(projected, settings)

        reasks = sum(1 for r in rounds if r.kind == "reask")
        final = reasks >= settings.max_reasks
        used = [system, prompts.get("evaluator/step-two", settings)]
        if final:
            used.append(prompts.get("evaluator/step-two-final", settings))
        if not settings.research_enabled:
            used.append(prompts.get("evaluator/no-research", settings))
        instruction = " ".join(p.text for p in used[1:])

        reply = complete(
            client,
            system=system.text,
            instruction=instruction,
            messages=messages,
            schema=FinalDecision if final else RoundDecision,
            effort=settings.verdict_effort,
            settings=settings,
            research=settings.research_enabled,
            name="generate-decision",
            prompt=system.client,
        )
        decision: RoundDecision = reply.parsed
        is_reask = decision.decision == "reask"
        round_ = Round(
            index=len(rounds),
            kind="reask" if is_reask else "verdict",
            submitted_at=datetime.now(UTC),
            submission=answers,
            questions=decision.reask if is_reask else None,
            report=decision.report,
            sources=reply.sources,
            research_status=reply.research_status,
            usage=reply.usage,
            cost_usd=reply.usage.cost_usd,
        )
        span.update(
            output=round_.model_dump(
                mode="json", include={"kind", "questions", "report", "research_status"}
            ),
            metadata={
                "round": len(rounds),
                "final": final,
                "cost_usd": round_.cost_usd,
                "projected_cost_usd": projected,
                "sources": [s.url for s in round_.sources],
                "prompts": _prompt_sources(*used),
            },
        )
        return round_
