"""Prompts: managed in Langfuse, with the files beside this module as the fallback.

Langfuse is the source of truth. Each prompt is fetched by label (`Settings.prompt_label`),
so moving the `production` label is how a new version ships, and the eval suite proves a
version under `staging` first. Without Langfuse keys, or when Langfuse cannot be reached,
the file on disk is used: that keeps pytest offline and the app up.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bie import tracing
from bie.config import Settings

logger = logging.getLogger("bie")

_DIR = Path(__file__).parent
_FILES = {"v3": "v3_interrogator.md"}

# Langfuse name -> local fallback file. "evaluator/system" follows BIE_PROMPT_VERSION.
_FALLBACKS = {
    "evaluator/step-one": "step_one.md",
    "evaluator/step-two": "step_two.md",
    "evaluator/step-two-final": "step_two_final.md",
    "evaluator/no-research": "no_research.md",
    "judge/system": "judge.md",
}
NAMES = ("evaluator/system", *_FALLBACKS)


class UnknownPromptVersion(ValueError):
    """Asked for a prompt version that does not exist on disk."""


class LangfuseNotConfigured(RuntimeError):
    """push and pull talk to Langfuse, so they need its keys."""


@dataclass(frozen=True)
class Prompt:
    name: str
    text: str
    # The Langfuse prompt, for linking to the generation. None when the text is local.
    client: Any = None
    # "langfuse:<label>:v<n>", "fallback" (Langfuse on but unreachable) or "local".
    source: str = "local"


def available_versions() -> tuple[str, ...]:
    return tuple(sorted(_FILES))


def load(version: str) -> str:
    """Return the prompt text for `version`, or raise UnknownPromptVersion."""
    try:
        name = _FILES[version]
    except KeyError:
        raise UnknownPromptVersion(
            f"no prompt for version {version!r}; have {available_versions()}"
        ) from None
    return (_DIR / name).read_text(encoding="utf-8")


def fallback_path(name: str, settings: Settings) -> Path:
    if name == "evaluator/system":
        load(settings.prompt_version)  # raises on an unknown version
        return _DIR / _FILES[settings.prompt_version]
    return _DIR / _FALLBACKS[name]


def fallback(name: str, settings: Settings) -> str:
    """The text on disk for `name`: what runs when Langfuse is off or unreachable."""
    text = fallback_path(name, settings).read_text(encoding="utf-8")
    return text if name == "evaluator/system" else text.strip()


def get(name: str, settings: Settings) -> Prompt:
    local = fallback(name, settings)
    langfuse = tracing.client() if settings.langfuse_enabled else None
    if langfuse is None:
        return Prompt(name=name, text=local)
    managed = langfuse.get_prompt(name, label=settings.prompt_label, fallback=local)
    if managed.is_fallback:
        logger.warning(
            "prompt %s (%s) unavailable; using the local file", name, settings.prompt_label
        )
        return Prompt(name=name, text=local, source="fallback")
    return Prompt(
        name=name,
        text=managed.compile(),
        client=managed,
        source=f"langfuse:{settings.prompt_label}:v{managed.version}",
    )


def fingerprint(settings: Settings) -> str:
    """A hash of every prompt as it would run now: changes whenever any of them does."""
    digest = hashlib.sha256()
    for name in NAMES:
        digest.update(name.encode() + b"\0" + get(name, settings).text.encode() + b"\0")
    return digest.hexdigest()[:20]


def _require_langfuse(settings: Settings) -> Any:
    langfuse = tracing.client() if settings.langfuse_enabled else None
    if langfuse is None:
        raise LangfuseNotConfigured("Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY first.")
    return langfuse


def push(settings: Settings, label: str | None = None) -> dict[str, list[str]]:
    """Upload local edits as new versions labelled `label` (the eval label by default).

    A prompt Langfuse has never seen is also labelled production: it is already live.
    An unchanged prompt is not sent. Returns each new version's name and labels.
    """
    langfuse = _require_langfuse(settings)
    label = label or settings.eval_prompt_label
    pushed: dict[str, list[str]] = {}
    for name in NAMES:
        local = fallback(name, settings)
        try:
            current = langfuse.get_prompt(name, label=label, cache_ttl_seconds=0).prompt
            labels = [label]
        except Exception as exc:
            # Only "no such prompt" means a migration. Anything else (down, unauthorised)
            # must not be mistaken for it, or production would move without the eval gate.
            if type(exc).__name__ != "NotFoundError":
                raise
            current = None
            labels = sorted({"production", label})
        if current == local:
            continue
        langfuse.create_prompt(
            name=name,
            type="text",
            prompt=local,
            labels=labels,
            commit_message="bie prompts push",
        )
        pushed[name] = labels
    return pushed


def pull(settings: Settings) -> list[str]:
    """Write the production versions to the fallback files, so the fallback is what runs.

    Returns the names whose file changed.
    """
    langfuse = _require_langfuse(settings)
    changed = []
    for name in NAMES:
        text = langfuse.get_prompt(name, label="production", cache_ttl_seconds=0).prompt
        if text == fallback(name, settings):
            continue
        path = fallback_path(name, settings)
        path.write_text(text if name == "evaluator/system" else text.strip() + "\n")
        changed.append(name)
    return changed
