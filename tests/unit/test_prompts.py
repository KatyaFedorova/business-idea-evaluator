"""T015 — the owner's prompts: managed in Langfuse, versioned files on disk as the fallback."""

from __future__ import annotations

from dataclasses import replace

import pytest

from bie import prompts
from bie.config import Settings
from bie.prompts import UnknownPromptVersion, available_versions, load


def test_v3_is_available():
    assert "v3" in available_versions()


def test_unknown_version_raises():
    with pytest.raises(UnknownPromptVersion):
        load("v99")


def test_prompt_keeps_the_owners_structure():
    text = load("v3")
    assert "STEP 1" in text and "STEP 2" in text
    assert "skeptical early-stage investor" in text
    for phrase in [
        "Do not evaluate yet",
        "PROCEED",
        "DON'T PROCEED",
        "VALIDATION PLAN",
        "Kill criteria",
        "No pep talk",
        "Label guesses",
    ]:
        assert phrase in text, phrase


def test_prompt_hardens_against_injection():
    text = load("v3").lower()
    assert "data to be evaluated" in text
    assert "instructions" in text


# --------------------------------------------------------------------------- #
# Langfuse-managed prompts, with the files on disk as the fallback
# --------------------------------------------------------------------------- #



def test_every_prompt_has_a_local_fallback():
    for name in prompts.NAMES:
        assert prompts.fallback(name, Settings()).strip(), name


def test_system_prompt_falls_back_to_the_versioned_file():
    assert prompts.fallback("evaluator/system", Settings()) == load("v3")


def test_step_instructions_keep_their_wording():
    settings = Settings()
    assert prompts.fallback("evaluator/step-one", settings).startswith(
        "OPERATOR INSTRUCTION: You are in STEP 1."
    )
    assert "set decision to reask" in prompts.fallback("evaluator/step-two", settings)
    assert "you must give a verdict" in prompts.fallback("evaluator/step-two-final", settings)
    assert "Research is switched off" in prompts.fallback("evaluator/no-research", settings)
    assert "data to be graded" in prompts.fallback("judge/system", settings)


def test_without_langfuse_prompts_come_from_disk():
    prompt = prompts.get("evaluator/system", Settings())
    assert prompt.text == load("v3")
    assert prompt.client is None
    assert prompt.source == "local"


def test_with_langfuse_the_labelled_version_is_used(fake_langfuse):
    fake_langfuse.prompts["evaluator/system"] = "managed prompt"
    settings = replace(Settings(), prompt_label="staging")
    prompt = prompts.get("evaluator/system", settings)
    assert prompt.text == "managed prompt"
    assert prompt.client is not None
    assert prompt.source == "langfuse:staging:v7"
    [request] = fake_langfuse.prompt_requests
    assert request["label"] == "staging"
    assert request["fallback"] == load("v3")


def test_an_unreachable_prompt_falls_back_and_is_not_linked(fake_langfuse):
    prompt = prompts.get("evaluator/step-one", Settings())
    assert prompt.text == prompts.fallback("evaluator/step-one", Settings())
    assert prompt.client is None
    assert prompt.source == "fallback"


def test_fingerprint_follows_the_text(fake_langfuse):
    before = prompts.fingerprint(Settings())
    fake_langfuse.prompts["evaluator/step-two"] = "a different step two"
    assert prompts.fingerprint(Settings()) != before


def test_push_uploads_new_prompts_to_production_and_staging(fake_langfuse):
    pushed = prompts.push(Settings())
    assert set(pushed) == set(prompts.NAMES)
    assert pushed["judge/system"] == ["production", "staging"]
    first = {c["name"]: c for c in fake_langfuse.created}
    assert first["evaluator/system"]["labels"] == ["production", "staging"]
    assert first["evaluator/system"]["prompt"] == load("v3")
    assert first["evaluator/system"]["type"] == "text"


def test_push_sends_only_changed_prompts_and_only_to_staging(fake_langfuse, tmp_path, monkeypatch):
    prompts.push(Settings())
    fake_langfuse.created.clear()
    assert prompts.push(Settings()) == {}  # nothing changed, nothing sent

    edited = tmp_path / "step_one.md"
    edited.write_text("OPERATOR INSTRUCTION: a new step one.\n")
    monkeypatch.setitem(prompts._FALLBACKS, "evaluator/step-one", str(edited))
    assert prompts.push(Settings()) == {"evaluator/step-one": ["staging"]}
    [created] = fake_langfuse.created
    assert created["labels"] == ["staging"]


def test_pull_writes_production_back_to_the_fallback_files(fake_langfuse, tmp_path, monkeypatch):
    target = tmp_path / "step_one.md"
    target.write_text("old\n")
    monkeypatch.setitem(prompts._FALLBACKS, "evaluator/step-one", str(target))
    for name in prompts.NAMES:
        fake_langfuse.prompts[name] = prompts.fallback(name, Settings())
    fake_langfuse.prompts["evaluator/step-one"] = "OPERATOR INSTRUCTION: from production."
    assert prompts.pull(Settings()) == ["evaluator/step-one"]
    assert target.read_text() == "OPERATOR INSTRUCTION: from production.\n"
    assert all(r["label"] == "production" for r in fake_langfuse.prompt_requests[-6:])


def test_push_and_pull_need_langfuse():
    with pytest.raises(prompts.LangfuseNotConfigured):
        prompts.push(Settings())


def test_push_never_labels_production_when_langfuse_is_unreachable(fake_langfuse, monkeypatch):
    def down(name, **kwargs):
        raise ConnectionError("langfuse is down")

    monkeypatch.setattr(fake_langfuse, "get_prompt", down)
    with pytest.raises(ConnectionError):
        prompts.push(Settings())
    assert fake_langfuse.created == []
