"""T023 — the CLI exists, lists its commands, and takes per-run overrides."""

from __future__ import annotations

from typer.testing import CliRunner

from bie.cli import app

runner = CliRunner()


def test_help_lists_every_command():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ["ask", "verdict", "evaluate", "serve", "eval"]:
        assert command in result.stdout


def test_overrides_are_documented():
    result = runner.invoke(app, ["ask", "--help"])
    assert result.exit_code == 0
    for option in ["--model", "--effort", "--prompt-version", "--json"]:
        assert option in result.stdout


def test_prompts_commands_need_langfuse():
    result = runner.invoke(app, ["prompts", "push"])
    assert result.exit_code == 1
    assert "LANGFUSE_PUBLIC_KEY" in result.output


def test_prompts_push_reports_what_it_sent(fake_langfuse):
    result = runner.invoke(app, ["prompts", "push"])
    assert result.exit_code == 0
    assert "evaluator/system: new version labelled production, staging" in result.output


def test_eval_run_langfuse_runs_the_experiment(monkeypatch):
    from evals import experiment

    seen = {}

    def fake_main(**kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(experiment, "main", fake_main)
    result = runner.invoke(app, ["eval", "run", "--langfuse", "--case", "padding"])
    assert result.exit_code == 0
    assert seen["only"] == ["padding"]
