from __future__ import annotations

import json
from pathlib import Path

import pytest

from code_to_docs.cli import EXIT_CONFIG, EXIT_FAILED, EXIT_OK, cmd_generate, main
from code_to_docs.config import Settings
from code_to_docs.errors import DocGenerationError, FatalGenerationError
from tests.conftest import FakeGenerator


def action_env(workspace: Path, tmp_path: Path, **inputs: str) -> dict[str, str]:
    env = {
        "GITHUB_WORKSPACE": str(workspace),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    env.update({f"INPUT_{k.upper()}": v for k, v in inputs.items()})
    return env


def read_outputs(path: Path) -> dict[str, str]:
    outputs: dict[str, str] = {}
    lines = iter(path.read_text().splitlines())
    for line in lines:
        name, delimiter = line.split("<<", 1)
        value: list[str] = []
        for inner in lines:
            if inner == delimiter:
                break
            value.append(inner)
        outputs[name] = "\n".join(value)
    return outputs


def test_offline_generate_via_env(sample_project: Path, tmp_path: Path) -> None:
    env = action_env(sample_project, tmp_path, offline="true")
    assert main(["generate"], env) == EXIT_OK
    assert (sample_project / "docs/api/web/cart.ts.md").exists()
    outputs = read_outputs(tmp_path / "output.txt")
    assert outputs["changed"] == "true"
    assert outputs["generated-count"] == "3"
    assert outputs["failed-count"] == "0"
    assert "docs/api/README.md" in outputs["files"].splitlines()
    assert outputs["pr-url"] == ""
    summary = (tmp_path / "summary.md").read_text()
    assert "## code-to-docs" in summary
    assert "| 3 | 0 | 0 | 2 | 0 |" in summary


def test_second_run_reports_no_change(sample_project: Path, tmp_path: Path) -> None:
    env = action_env(sample_project, tmp_path, offline="true")
    main(["generate"], env)
    (tmp_path / "output.txt").unlink()
    assert main(["generate"], env) == EXIT_OK
    assert read_outputs(tmp_path / "output.txt")["changed"] == "false"
    assert "Docs are up to date." in (tmp_path / "summary.md").read_text()


def test_cli_flags_override_env(sample_project: Path, tmp_path: Path) -> None:
    env = action_env(sample_project, tmp_path, output_dir="ignored")
    code = main(["generate", "--offline", "--output-dir", "ref", "--paths", "web"], env)
    assert code == EXIT_OK
    assert (sample_project / "ref/web/util.js.md").exists()
    assert not (sample_project / "ref/src").exists()
    assert not (sample_project / "ignored").exists()


def test_workspace_flag(sample_project: Path, tmp_path: Path) -> None:
    code = main(["generate", "--offline", "--workspace", str(sample_project)], {})
    assert code == EXIT_OK
    assert (sample_project / "docs/api/README.md").exists()


def test_missing_api_key_is_config_error(sample_project: Path, tmp_path: Path) -> None:
    assert main(["generate"], action_env(sample_project, tmp_path)) == EXIT_CONFIG


def test_invalid_input_is_config_error(sample_project: Path, tmp_path: Path) -> None:
    env = action_env(sample_project, tmp_path, offline="true", max_concurrency="lots")
    assert main(["generate"], env) == EXIT_CONFIG


def test_module_failure_exit_code(sample_project: Path, tmp_path: Path) -> None:
    gen = FakeGenerator()
    gen.fail["web/util.js"] = DocGenerationError("nope")
    settings = Settings(workspace=sample_project, offline=True)
    env = action_env(sample_project, tmp_path)
    assert cmd_generate(settings, env, gen) == EXIT_FAILED
    assert read_outputs(tmp_path / "output.txt")["failed-count"] == "1"
    assert "`web/util.js`: nope" in (tmp_path / "summary.md").read_text()

    lenient = Settings(workspace=sample_project, offline=True, fail_on_error=False)
    assert cmd_generate(lenient, env, gen) == EXIT_OK


def test_fatal_error_exit_code(
    sample_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gen = FakeGenerator()
    gen.fail["web/cart.ts"] = FatalGenerationError("bad key")
    monkeypatch.setattr("code_to_docs.cli.make_generator", lambda settings: gen)
    env = action_env(sample_project, tmp_path, offline="true", max_concurrency="1")
    assert main(["generate"], env) == EXIT_FAILED


def test_failures_block_publishing(
    sample_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []
    monkeypatch.setattr("code_to_docs.cli.publish", lambda *a, **k: called.append("x"))
    gen = FakeGenerator()
    gen.fail["web/util.js"] = DocGenerationError("nope")
    from code_to_docs.config import Mode

    settings = Settings(
        workspace=sample_project,
        offline=True,
        mode=Mode.COMMIT,
        github_token="t",
        base_branch="main",
    )
    assert cmd_generate(settings, action_env(sample_project, tmp_path), gen) == EXIT_FAILED
    assert called == []


def test_inspect_prints_symbols(capsys: pytest.CaptureFixture[str], sample_project: Path) -> None:
    code = main(["inspect", str(sample_project / "web/cart.ts")], {})
    assert code == EXIT_OK
    (module,) = json.loads(capsys.readouterr().out)
    assert module["language"] == "typescript"
    assert "source" not in module
    names = [s["qualified_name"] for s in module["symbols"]]
    assert names == ["LineItem", "total", "Cart", "formatPrice"]


def test_inspect_unsupported_file(tmp_path: Path) -> None:
    f = tmp_path / "notes.txt"
    f.write_text("hi")
    assert main(["inspect", str(f)], {}) == EXIT_FAILED


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["--version"], {})
    assert info.value.code == 0
    assert "code-to-docs" in capsys.readouterr().out
