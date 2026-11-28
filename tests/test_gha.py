from __future__ import annotations

from pathlib import Path

import pytest

from code_to_docs import gha


def test_annotation_escaping() -> None:
    line = gha.annotation("warning", "50% done\nnext", file="a,b:c.py")
    assert line == "::warning file=a%2Cb%3Ac.py::50%25 done%0Anext"
    assert gha.annotation("error", "x") == "::error::x"


def test_emit_annotation_only_in_actions(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    gha.emit_annotation("warning", "quiet")
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    gha.emit_annotation("warning", "loud", file="x.py")
    assert capsys.readouterr().out == "::warning file=x.py::loud\n"


def test_outputs_and_summary_are_appended(tmp_path: Path) -> None:
    env = {"GITHUB_OUTPUT": str(tmp_path / "o"), "GITHUB_STEP_SUMMARY": str(tmp_path / "s")}
    gha.set_outputs({"a": "1", "files": "x\ny"}, env)
    gha.set_outputs({"b": "2"}, env)
    text = (tmp_path / "o").read_text()
    assert text.count("<<ghadelimiter_") == 3
    assert "\nx\ny\n" in text
    gha.write_summary("hello\n\n", env)
    gha.write_summary("world", env)
    assert (tmp_path / "s").read_text() == "hello\nworld\n"


def test_noop_outside_actions() -> None:
    gha.set_outputs({"a": "1"}, {})
    gha.write_summary("x", {})
    assert not gha.in_actions({})
    assert gha.in_actions({"GITHUB_ACTIONS": "true"})
