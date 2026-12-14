"""Fixtures shared by every test. Nothing here touches the network."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Self

import pytest


# --------------------------------------------------------------------------- #
# Fake Anthropic SDK objects
# --------------------------------------------------------------------------- #
@dataclass
class FakeServerToolUse:
    web_search_requests: int = 0


@dataclass
class FakeUsage:
    input_tokens: int = 1000
    output_tokens: int = 500
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    server_tool_use: FakeServerToolUse | None = None


@dataclass
class FakeBlock:
    type: str
    text: str | None = None
    content: Any = None


@dataclass
class FakeMessage:
    content: list[FakeBlock]
    usage: FakeUsage = field(default_factory=FakeUsage)
    model: str = "claude-opus-5"
    stop_reason: str = "end_turn"


def search_result_block(*results: tuple[str, str]) -> FakeBlock:
    """A successful web_search_tool_result block: content is a LIST."""
    return FakeBlock(
        type="web_search_tool_result",
        content=[
            FakeBlock(type="web_search_result", text=None, content=None).__class__(
                type="web_search_result"
            )
            if False
            else _Result(url=url, title=title)
            for url, title in results
        ],
    )


@dataclass
class _Result:
    url: str
    title: str
    type: str = "web_search_result"


@dataclass
class _SearchError:
    error_code: str
    type: str = "web_search_tool_result_error"


def search_error_block(error_code: str = "unavailable") -> FakeBlock:
    """A failed web_search_tool_result block: content is a single OBJECT."""
    return FakeBlock(type="web_search_tool_result", content=_SearchError(error_code=error_code))


class _StreamCtx:
    def __init__(self, message: FakeMessage) -> None:
        self._message = message

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get_final_message(self) -> FakeMessage:
        return self._message


class FakeMessages:
    def __init__(self, message: FakeMessage | Exception) -> None:
        self._message = message
        self.calls: list[dict[str, Any]] = []
        self.token_count = 1200

    def stream(self, **kwargs: Any) -> _StreamCtx:
        self.calls.append(kwargs)
        if isinstance(self._message, Exception):
            raise self._message
        return _StreamCtx(self._message)

    def count_tokens(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return type("TokenCount", (), {"input_tokens": self.token_count})()


class FakeAnthropic:
    def __init__(self, message: FakeMessage | Exception) -> None:
        self.messages = FakeMessages(message)


@pytest.fixture(autouse=True)
def claude_provider(monkeypatch):
    """The suite was written against the Claude path; Groq tests opt in explicitly."""
    monkeypatch.setenv("BIE_PROVIDER", "anthropic")


@pytest.fixture(autouse=True)
def no_langfuse(monkeypatch):
    """No test may send anything to Langfuse, whatever keys .env holds."""
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


class NotFoundError(Exception):
    """Named like the Langfuse API's: what get_prompt raises for an unknown prompt."""


class FakeObservation:
    def __init__(self, recorder: FakeLangfuse, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.updates: dict[str, Any] = {}
        self.ended = False
        recorder.observations.append(self)

    def update(self, **kwargs: Any) -> Self:
        self.updates.update(kwargs)
        return self

    def end(self, **_: Any) -> None:
        self.ended = True

    def __getitem__(self, key: str) -> Any:
        return self.updates.get(key, self.kwargs.get(key))


class FakeLangfuse:
    """Records the observations and prompt fetches the app asks Langfuse for."""

    def __init__(self) -> None:
        self.observations: list[FakeObservation] = []
        self.propagated: list[dict[str, Any]] = []
        self.prompts: dict[str, str] = {}
        self.prompt_requests: list[dict[str, Any]] = []
        self.created: list[dict[str, Any]] = []
        self.flushed = 0
        self.current_observation_id: str | None = None

    def start_as_current_observation(self, **kwargs: Any) -> Any:
        from contextlib import contextmanager

        @contextmanager
        def _cm():
            observation = FakeObservation(self, **kwargs)
            yield observation
            observation.end()

        return _cm()

    def start_observation(self, **kwargs: Any) -> FakeObservation:
        return FakeObservation(self, **kwargs)

    def get_prompt(self, name: str, **kwargs: Any) -> Any:
        self.prompt_requests.append({"name": name, **kwargs})
        found = name in self.prompts
        if not found and kwargs.get("fallback") is None:
            raise NotFoundError(f"prompt {name} not found")
        text = self.prompts[name] if found else kwargs["fallback"]
        return type(
            "FakePrompt",
            (),
            {
                "name": name,
                "prompt": text,
                "version": 7 if found else 0,
                "is_fallback": not found,
                "compile": lambda self, **_: self.prompt,
            },
        )()

    def create_prompt(self, **kwargs: Any) -> None:
        self.created.append(kwargs)
        self.prompts[kwargs["name"]] = kwargs["prompt"]

    def flush(self) -> None:
        self.flushed += 1

    def named(self, name: str) -> list[FakeObservation]:
        return [o for o in self.observations if o.kwargs.get("name") == name]


@pytest.fixture
def fake_langfuse(monkeypatch):
    """Turn tracing on against an in-memory recorder instead of the network."""
    from contextlib import contextmanager

    from bie import tracing

    recorder = FakeLangfuse()
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(tracing, "_langfuse", lambda: recorder)
    monkeypatch.setattr(tracing, "_in_trace", lambda: recorder.current_observation_id is not None)

    @contextmanager
    def _propagate(**kwargs: Any):
        recorder.propagated.append(kwargs)
        yield

    monkeypatch.setattr(tracing, "propagate_attributes", _propagate)
    return recorder


@pytest.fixture(autouse=True)
def isolated_ledger(tmp_path, monkeypatch):
    """No test may touch the real spend ledger in ~/.bie/spend.json."""
    from bie import budget

    monkeypatch.setenv("BIE_LEDGER_PATH", str(tmp_path / "spend.json"))
    monkeypatch.setattr(budget, "daily_spend", budget.DailySpend(path=tmp_path / "spend.json"))
    return budget.daily_spend


@pytest.fixture
def fake_anthropic():
    """Factory: build a fake client whose single call returns `text` (and blocks)."""

    def _make(text: str = "{}", extra_blocks: list[FakeBlock] | None = None, **usage: Any):
        blocks = list(extra_blocks or []) + [FakeBlock(type="text", text=text)]
        return FakeAnthropic(FakeMessage(content=blocks, usage=FakeUsage(**usage)))

    return _make


# --------------------------------------------------------------------------- #
# Sample payloads
# --------------------------------------------------------------------------- #
def text_of(content) -> str:
    """Message content is a list of blocks once attachments are in play."""
    if isinstance(content, str):
        return content
    return "\n".join(b["text"] for b in content if b.get("type") == "text")


@pytest.fixture
def valid_question_set() -> dict:
    topics = [
        "customer",
        "alternative",
        "willingness_to_pay",
        "unfair_advantage",
        "resources",
        "distribution",
        "falsification",
    ]
    return {
        "questions": [
            {"number": i + 1, "text": f"Question about {t}?", "topic": t}
            for i, t in enumerate(topics)
        ],
        "note": None,
    }


@pytest.fixture
def valid_verdict() -> dict:
    return {
        "verdict": "DONT_PROCEED",
        "verdict_condition": None,
        "confidence": "medium",
        "confidence_movers": "Evidence that anyone has paid for this.",
        "works_because": ["Real pain", "Cheap to test", "Founder knows the space"],
        "fails_because": [
            {"rank": 1, "text": "Nobody pays for willpower", "is_guess": False},
            {"rank": 2, "text": "Blockers are free and bundled", "is_guess": False},
            {"rank": 3, "text": "Churn after week two", "is_guess": True},
        ],
        "riskiest_assumption": "That people will pay to be shamed.",
        "validation_plan": {
            "assumption_tested": "Willingness to pay",
            "steps": ["Post in three forums", "Offer pre-orders", "Count buyers"],
            "who_to_talk_to": "People who abandoned a screen-time blocker",
            "pass_threshold": "10 of 50 pre-pay $5",
            "fail_threshold": "Fewer than 3 of 50 pre-pay",
            "duration_days": 10,
            "requires_code": False,
        },
        "kill_criteria": ["Fewer than 3 pre-orders in two weeks"],
        "contradictions": [],
        "prior_art": ["Opal", "one sec"],
    }


@pytest.fixture
def tmp_attachments(tmp_path):
    """A small XLSX, PNG, CSV and TXT on disk."""
    from openpyxl import Workbook

    xlsx = tmp_path / "numbers.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "preorders"
    ws.append(["month", "signups", "paid"])
    ws.append(["Jan", 120, 9])
    ws.append(["Feb", 180, 14])
    wb.create_sheet("costs").append(["item", "usd"])
    wb.save(xlsx)

    png = tmp_path / "shot.png"
    png.write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753"
            "de0000000c4944415408d763f8cfc000000301010018dd8db00000000049454e44ae426082"
        )
    )

    buf = io.StringIO()
    csv.writer(buf).writerows([["channel", "cac"], ["tiktok", "4.10"]])
    csv_path = tmp_path / "cac.csv"
    csv_path.write_text(buf.getvalue())

    txt = tmp_path / "notes.txt"
    txt.write_text("Interview notes: three of five said they would not pay.")

    return {"xlsx": xlsx, "png": png, "csv": csv_path, "txt": txt}
