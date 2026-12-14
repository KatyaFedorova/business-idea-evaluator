"""Langfuse tracing: one generation per model call, one trace per round, off without keys."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from bie import tracing
from bie.claude import complete
from bie.config import Settings
from bie.errors import InvalidModelOutput
from bie.evaluator import ask_questions, evaluate
from bie.schemas import FounderMessage, QuestionSet
from tests.conftest import FakeAnthropic, FakeBlock, FakeMessage, FakeUsage

IDEA = "A subscription app that shames you in your own voice when you doomscroll too long."


@dataclass
class ThinkingBlock:
    thinking: str
    type: str = "thinking"


@dataclass
class ServerToolUse:
    id: str
    input: dict
    name: str = "web_search"
    type: str = "server_tool_use"


@dataclass
class _Result:
    url: str
    title: str
    type: str = "web_search_result"


@dataclass
class SearchResult:
    tool_use_id: str
    content: list = field(default_factory=list)
    type: str = "web_search_tool_result"


def _complete(client: Any, **kwargs: Any):
    return complete(
        client,
        system="system prompt",
        messages=[{"role": "user", "content": "idea"}],
        schema=QuestionSet,
        effort="medium",
        settings=Settings(),
        **kwargs,
    )


def test_disabled_without_keys():
    assert tracing.enabled() is False
    with tracing.round_span("ask-questions", input={"idea": IDEA}) as span:
        span.update(output="ignored")
    with tracing.generation("generate-questions", model="m") as gen:
        gen.update(output="ignored")
    tracing.flush()  # must not raise or reach the network


def test_complete_records_one_generation(fake_langfuse, fake_anthropic, valid_question_set):
    client = fake_anthropic(json.dumps(valid_question_set), input_tokens=900, output_tokens=300)
    reply = _complete(client, name="generate-questions", instruction="STEP 1")

    [gen] = fake_langfuse.named("generate-questions")
    assert gen["as_type"] == "generation"
    assert gen["model"] == "claude-opus-5"
    assert gen["model_parameters"]["effort"] == "medium"
    assert gen["usage_details"]["input"] == 900
    assert gen["usage_details"]["output"] == 300
    assert gen["cost_details"] == {"total": reply.usage.cost_usd}
    # The model saw the prompt and the instruction; both are in the recorded input.
    assert gen["input"][0] == {"role": "system", "content": "system prompt\n\nSTEP 1"}
    assert gen["input"][1] == {"role": "user", "content": "idea"}
    assert json.dumps(valid_question_set["questions"][0]["text"])[1:-1] in json.dumps(gen["output"])


def test_thinking_is_captured(fake_langfuse, valid_question_set):
    message = FakeMessage(
        content=[
            ThinkingBlock(thinking="Customer first, then money."),
            FakeBlock(type="text", text=json.dumps(valid_question_set)),
        ],
        usage=FakeUsage(),
    )
    _complete(FakeAnthropic(message), name="generate-questions")
    [gen] = fake_langfuse.named("generate-questions")
    assert {"type": "thinking", "thinking": "Customer first, then money."} in gen["output"][
        "content"
    ]


def test_web_searches_are_tool_observations(fake_langfuse, valid_question_set):
    message = FakeMessage(
        content=[
            ServerToolUse(id="srv_1", input={"query": "screen time apps pricing"}),
            SearchResult(tool_use_id="srv_1", content=[_Result("https://opal.so", "Opal")]),
            FakeBlock(type="text", text=json.dumps(valid_question_set)),
        ],
        usage=FakeUsage(),
    )
    _complete(FakeAnthropic(message), name="generate-decision", research=True)
    [search] = fake_langfuse.named("search-web")
    assert search["as_type"] == "tool"
    assert search["input"] == {"query": "screen time apps pricing"}
    assert search["output"] == [{"url": "https://opal.so", "title": "Opal"}]
    assert search.ended


def test_invalid_reply_marks_the_generation_as_an_error(fake_langfuse, fake_anthropic):
    with pytest.raises(InvalidModelOutput):
        _complete(fake_anthropic("not json"), name="generate-questions")
    [gen] = fake_langfuse.named("generate-questions")
    assert gen["level"] == "ERROR"
    assert gen["cost_details"]["total"] > 0  # billed even though unusable


def test_prompt_is_linked_to_the_generation(fake_langfuse, fake_anthropic, valid_question_set):
    marker = object()
    _complete(fake_anthropic(json.dumps(valid_question_set)), name="g", prompt=marker)
    [gen] = fake_langfuse.named("g")
    assert gen["prompt"] is marker


def test_round_one_is_a_trace_in_the_founders_session(
    fake_langfuse, fake_anthropic, valid_question_set
):
    client = fake_anthropic(json.dumps(valid_question_set))
    ask_questions(IDEA, settings=Settings(), client=client, session_id="s_123")

    [root] = fake_langfuse.named("ask-questions")
    assert root["input"] == {"idea": IDEA, "attachments": []}
    assert root["output"]["questions"][0]["number"] == 1
    assert {
        "session_id": "s_123",
        "trace_name": "ask-questions",
    }.items() <= fake_langfuse.propagated[0].items()
    assert fake_langfuse.named("generate-questions")


def test_verdict_round_trace(fake_langfuse, fake_anthropic, valid_verdict, valid_question_set):
    first = ask_questions(
        IDEA, settings=Settings(), client=fake_anthropic(json.dumps(valid_question_set))
    )
    decision = {"decision": "verdict", "reask": None, "report": valid_verdict}
    evaluate(
        IDEA,
        rounds=[first],
        answers=[FounderMessage(text="My answers.")],
        settings=Settings(),
        client=fake_anthropic(json.dumps(decision)),
        session_id="s_123",
    )
    [root] = fake_langfuse.named("evaluate-answers")
    assert root["input"]["answers"] == ["My answers."]
    assert root["output"]["kind"] == "verdict"
    assert root["output"]["report"]["verdict"] == "DONT_PROCEED"
    assert fake_langfuse.named("generate-decision")
    assert fake_langfuse.propagated[-1]["session_id"] == "s_123"


def test_a_round_inside_an_experiment_keeps_the_experiments_trace_name(fake_langfuse):
    fake_langfuse.current_observation_id = "experiment-item-span"
    with tracing.round_span("ask-questions", input={}, session_id="s"):
        pass
    assert "trace_name" not in fake_langfuse.propagated[0]
    assert fake_langfuse.propagated[0]["session_id"] == "s"
