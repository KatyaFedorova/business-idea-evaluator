"""Langfuse tracing, or nothing.

One trace per round (`round_span`), one generation per model call (`generation`), and a
tool observation per web search. With no Langfuse keys in the environment every function
here is a no-op that imports nothing and touches no network, which is how the app runs
without Langfuse and how pytest stays offline.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

from bie.config import Settings


class _Null:
    """Stands in for an observation when tracing is off."""

    def update(self, **_: Any) -> _Null:
        return self

    def end(self, **_: Any) -> None:
        return None


_NULL = _Null()


def _langfuse() -> Any:
    from langfuse import get_client

    return get_client()


def propagate_attributes(**kwargs: Any) -> Any:
    from langfuse import propagate_attributes as _propagate

    return _propagate(**kwargs)


def _in_trace() -> bool:
    """Whether an observation is already active, asked without Langfuse logging an error."""
    from opentelemetry import trace

    return trace.get_current_span().get_span_context().is_valid


def enabled() -> bool:
    return Settings().langfuse_enabled


def client() -> Any:
    """The Langfuse client, or None when tracing is off."""
    return _langfuse() if enabled() else None


@contextmanager
def round_span(
    name: str, *, input: Any, session_id: str | None = None, metadata: dict | None = None
) -> Iterator[Any]:
    """The root of one round's trace. Its input and output are what the trace shows."""
    langfuse = client()
    if langfuse is None:
        yield _NULL
        return
    # Inside an experiment the trace is the experiment item's: name it only when it is ours.
    nested = _in_trace()
    with langfuse.start_as_current_observation(
        as_type="span", name=name, input=input, metadata=metadata
    ) as span:
        attributes = {} if nested else {"trace_name": name}
        if session_id:
            attributes["session_id"] = session_id
        with propagate_attributes(**attributes):
            yield span


@contextmanager
def generation(name: str, **kwargs: Any) -> Iterator[Any]:
    """One model call. kwargs are Langfuse generation fields (model, input, prompt...)."""
    langfuse = client()
    context = (
        langfuse.start_as_current_observation(as_type="generation", name=name, **kwargs)
        if langfuse is not None
        else nullcontext(_NULL)
    )
    with context as observation:
        yield observation


def record_tool(name: str, *, input: Any, output: Any) -> None:
    """A tool call that already happened, e.g. a server-side web search."""
    langfuse = client()
    if langfuse is None:
        return
    observation = langfuse.start_observation(as_type="tool", name=name, input=input)
    observation.update(output=output)
    observation.end()


def flush() -> None:
    """Send what is buffered. Short-lived processes and serverless requests must call it."""
    langfuse = client()
    if langfuse is not None:
        langfuse.flush()
