"""mode: check — verify committed docs without generating or writing anything."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from code_to_docs.cache import MANIFEST_FILENAME
from code_to_docs.cli import EXIT_FAILED, EXIT_OK, main, make_generator
from code_to_docs.config import Mode, Settings
from code_to_docs.docgen import CheckOnlyGenerator, ClaudeDocGenerator, claude_fingerprint
from code_to_docs.models import Language, ModuleInfo
from code_to_docs.pipeline import run
from tests.conftest import FakeGenerator
from tests.test_cli import action_env, read_outputs

SettingsFactory = Callable[..., Settings]


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_check_on_fresh_docs_is_up_to_date(
    make_settings: SettingsFactory, fake_generator: FakeGenerator
) -> None:
    run(make_settings(), fake_generator)
    fake_generator.calls.clear()
    result = run(make_settings(mode=Mode.CHECK), fake_generator)
    assert result.up_to_date
    assert fake_generator.calls == []
    assert len(result.reused) == 3


def test_check_without_docs_reports_everything_and_writes_nothing(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    result = run(make_settings(mode=Mode.CHECK), fake_generator)
    assert fake_generator.calls == []
    assert result.outdated == ["src/geometry/shapes.py", "web/cart.ts", "web/util.js"]
    assert result.generated == []
    assert "docs/api/README.md" in result.written
    assert not (sample_project / "docs").exists()
    assert not result.up_to_date


def test_check_detects_changed_source_without_touching_files(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(), fake_generator)
    before = snapshot(sample_project / "docs/api")
    util = sample_project / "web/util.js"
    util.write_text(util.read_text() + "\nexport function extra() {}\n")

    result = run(make_settings(mode=Mode.CHECK), fake_generator)
    assert result.outdated == ["web/util.js"]
    assert result.reused == ["src/geometry/shapes.py", "web/cart.ts"]
    assert "docs/api/web/util.js.md" in result.written  # new symbol changes the page
    assert snapshot(sample_project / "docs/api") == before


def test_check_detects_hand_edited_page(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(), fake_generator)
    page = sample_project / "docs/api/web/cart.ts.md"
    page.write_text(page.read_text() + "\nmanual edit\n")
    result = run(make_settings(mode=Mode.CHECK), fake_generator)
    assert result.outdated == []
    assert result.written == ["docs/api/web/cart.ts.md"]
    assert "manual edit" in page.read_text()


def test_check_detects_deleted_source_but_keeps_page(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(), fake_generator)
    (sample_project / "web/util.js").unlink()
    result = run(make_settings(mode=Mode.CHECK), fake_generator)
    assert result.removed == ["docs/api/web/util.js.md"]
    assert (sample_project / "docs/api/web/util.js.md").exists()
    manifest = json.loads((sample_project / f"docs/api/{MANIFEST_FILENAME}").read_text())
    assert "web/util.js" in manifest["modules"]


def test_check_needs_no_api_key_or_token() -> None:
    Settings(mode=Mode.CHECK).validate()


def test_check_with_claude_settings_uses_fingerprint_only() -> None:
    settings = Settings(mode=Mode.CHECK, model="m", effort="high")
    generator = make_generator(settings)
    assert isinstance(generator, CheckOnlyGenerator)
    assert generator.fingerprint == claude_fingerprint("m", "high")
    with pytest.raises(RuntimeError, match="does not generate"):
        generator.generate(ModuleInfo(path="a.py", language=Language.PYTHON, source=""))


def test_claude_fingerprint_matches_generator() -> None:
    gen = ClaudeDocGenerator(client=None, model="m", effort="low")  # type: ignore[arg-type]
    assert gen.fingerprint == claude_fingerprint("m", "low")


def test_check_recognises_docs_cached_by_claude(
    make_settings: SettingsFactory, sample_project: Path
) -> None:
    # Docs produced by a Claude run are still fresh for a check run with the same
    # model/effort, even though the check run has no API key.
    claude_like = FakeGenerator(fingerprint=claude_fingerprint("claude-x", "medium"))
    run(make_settings(offline=False, model="claude-x"), claude_like)
    checker = make_generator(make_settings(offline=False, model="claude-x", mode=Mode.CHECK))
    result = run(make_settings(offline=False, model="claude-x", mode=Mode.CHECK), checker)
    assert result.up_to_date


def test_cli_check_exit_codes_outputs_and_summary(sample_project: Path, tmp_path: Path) -> None:
    env = action_env(sample_project, tmp_path, offline="true", mode="check")
    assert main(["generate"], env) == EXIT_FAILED
    outputs = read_outputs(tmp_path / "output.txt")
    assert outputs["changed"] == "true"
    assert outputs["generated-count"] == "0"
    summary = (tmp_path / "summary.md").read_text()
    assert "API docs are out of date" in summary
    assert "- `web/cart.ts`" in summary
    assert not (sample_project / "docs").exists()

    assert main(["generate", "--mode", "none"], env) == EXIT_OK
    (tmp_path / "output.txt").unlink()
    assert main(["generate"], env) == EXIT_OK
    assert read_outputs(tmp_path / "output.txt")["changed"] == "false"
    assert "API docs are up to date (3 module(s) checked)." in (tmp_path / "summary.md").read_text()


def test_cli_check_annotates_outdated_files(
    sample_project: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    env = action_env(sample_project, tmp_path, offline="true", mode="check")
    main(["generate"], env)
    out = capsys.readouterr().out
    assert "::error file=web/cart.ts::API docs are out of date for this file" in out
