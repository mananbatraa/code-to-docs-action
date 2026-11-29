from __future__ import annotations

import re
from pathlib import Path

import pytest

from code_to_docs.config import DEFAULT_EXCLUDE, DEFAULT_MODEL, Mode, Settings
from code_to_docs.errors import ConfigError


def test_defaults(tmp_path: Path) -> None:
    s = Settings.from_env({}, cwd=tmp_path)
    assert s.workspace == tmp_path
    assert s.model == DEFAULT_MODEL == "claude-opus-5-5"
    assert s.mode is Mode.NONE
    assert s.output_dir == "docs/api"
    assert s.source_paths == (".",)


def test_inputs_and_github_env() -> None:
    env = {
        "GITHUB_WORKSPACE": "/repo",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_SHA": "abc",
        "GITHUB_REF_NAME": "main",
        "GITHUB_SERVER_URL": "https://ghe.example.com/",
        "GITHUB_API_URL": "https://ghe.example.com/api/v3",
        "INPUT_PATHS": "src\nlib, web",
        "INPUT_INCLUDE": "**/*.py",
        "INPUT_EXTEND_EXCLUDE": "**/migrations/**\n# comment\n",
        "INPUT_OUTPUT_DIR": "reference",
        "INPUT_MODE": "PR",
        "INPUT_EFFORT": "HIGH",
        "INPUT_MAX_CONCURRENCY": "8",
        "INPUT_INCLUDE_PRIVATE": "yes",
        "INPUT_FAIL_ON_ERROR": "false",
        "INPUT_ANTHROPIC_API_KEY": "sk-ant-x",
        "INPUT_GITHUB_TOKEN": "ghs_x",
        "INPUT_MODEL": "",
    }
    s = Settings.from_env(env)
    assert s.workspace == Path("/repo")
    assert s.source_paths == ("src", "lib", "web")
    assert s.include == ("**/*.py",)
    assert s.exclude == (*DEFAULT_EXCLUDE, "**/migrations/**")
    assert s.output_dir == "reference"
    assert s.mode is Mode.PR
    assert s.effort == "high"
    assert s.max_concurrency == 8
    assert s.include_private is True
    assert s.fail_on_error is False
    assert s.model == DEFAULT_MODEL  # empty input falls back to the default
    assert s.base_branch == "main"
    assert s.server_url == "https://ghe.example.com"
    assert s.api_url == "https://ghe.example.com/api/v3"
    s.validate()


def test_chunk_inputs() -> None:
    settings = Settings.from_env(
        {"INPUT_MAX_SYMBOLS_PER_REQUEST": "12", "INPUT_MAX_CHARS_PER_REQUEST": "30000"}
    )
    assert settings.max_symbols_per_request == 12
    assert settings.max_chars_per_request == 30_000
    defaults = Settings.from_env({})
    assert (defaults.max_symbols_per_request, defaults.max_chars_per_request) == (40, 80_000)


def test_every_action_input_reaches_the_cli() -> None:
    """action.yml must pass each input through as INPUT_<NAME>, or it is silently
    ignored."""

    action = (Path(__file__).parent.parent / "action.yml").read_text(encoding="utf-8")
    inputs_block = action.split("\ninputs:\n", 1)[1].split("\noutputs:\n", 1)[0]
    inputs = re.findall(r"^  ([a-z][a-z-]*):$", inputs_block, flags=re.M)
    assert "max-symbols-per-request" in inputs
    for name in inputs:
        env = f"INPUT_{name.upper().replace('-', '_')}"
        assert f"{env}: ${{{{ inputs.{name} }}}}" in action, name


@pytest.mark.parametrize(
    ("ref", "number"),
    [
        ("refs/pull/42/merge", 42),
        ("refs/pull/7/head", 7),
        ("refs/heads/main", None),
        ("refs/pull/x/merge", None),
        (None, None),
    ],
)
def test_pull_request_number_from_ref(ref: str | None, number: int | None) -> None:
    env = {"GITHUB_REF": ref} if ref else {}
    assert Settings.from_env(env).pr_number == number


def test_pr_comment_input() -> None:
    assert Settings.from_env({"INPUT_PR_COMMENT": "true"}).pr_comment is True
    assert Settings.from_env({}).pr_comment is False


def test_head_ref_wins_for_pull_request_events() -> None:
    s = Settings.from_env({"GITHUB_REF_NAME": "12/merge", "GITHUB_HEAD_REF": "feature"})
    assert s.base_branch == "feature"


def test_exclude_replaces_defaults() -> None:
    s = Settings.from_env({"INPUT_EXCLUDE": "vendor/**"})
    assert s.exclude == ("vendor/**",)


def test_api_key_from_plain_env() -> None:
    assert Settings.from_env({"ANTHROPIC_API_KEY": "k"}).anthropic_api_key == "k"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"INPUT_MAX_CONCURRENCY": "many"}, "must be an integer"),
        ({"INPUT_OFFLINE": "maybe"}, "true or false"),
        ({"INPUT_MODE": "push"}, "mode must be one of"),
    ],
)
def test_parse_errors(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "anthropic-api-key is required"),
        ({"offline": True, "effort": "extreme"}, "effort must be"),
        ({"offline": True, "max_concurrency": 0}, "max-concurrency"),
        ({"offline": True, "max_tokens": 10}, "max-tokens"),
        ({"offline": True, "max_file_bytes": 0}, "max-file-bytes"),
        ({"offline": True, "max_symbols_per_request": 0}, "max-symbols-per-request"),
        ({"offline": True, "max_chars_per_request": 10}, "max-chars-per-request"),
        ({"offline": True, "output_dir": "../docs"}, "output-dir"),
        ({"offline": True, "output_dir": "/abs"}, "output-dir"),
        ({"offline": True, "output_dir": "."}, "output-dir"),
        ({"offline": True, "mode": Mode.COMMIT}, "github-token is required"),
        ({"offline": True, "mode": Mode.PR, "github_token": "t"}, "GITHUB_REPOSITORY"),
    ],
)
def test_validation(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        Settings(**kwargs).validate()  # type: ignore[arg-type]
