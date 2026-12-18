"""Runtime configuration.

Settings come from three layers, highest priority first:

1. CLI flags (``code-to-docs generate --mode commit``)
2. Environment variables. ``action.yml`` maps every action input to ``INPUT_<NAME>``
   (upper case, dashes become underscores), the same convention JavaScript and
   Docker actions use, and the standard ``GITHUB_*`` variables fill in the rest.
3. Defaults defined here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from code_to_docs.errors import ConfigError

DEFAULT_MODEL = "claude-opus-5-5"

DEFAULT_INCLUDE: tuple[str, ...] = (
    "**/*.py",
    "**/*.js",
    "**/*.jsx",
    "**/*.mjs",
    "**/*.cjs",
    "**/*.ts",
    "**/*.tsx",
    "**/*.mts",
    "**/*.cts",
    "**/*.go",
    "**/*.rs",
    "**/*.java",
)

DEFAULT_EXCLUDE: tuple[str, ...] = (
    "**/node_modules/**",
    "**/.git/**",
    "**/.venv/**",
    "**/venv/**",
    "**/__pycache__/**",
    "**/dist/**",
    "**/build/**",
    "**/coverage/**",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*.d.ts",
    "**/*.min.js",
    "**/*_test.go",
    "**/vendor/**",
    "**/testdata/**",
    "**/target/**",
    "**/benches/**",
    "**/*Test.java",
    "**/*Tests.java",
    "**/*IT.java",
    "**/.gradle/**",
)

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


class Mode(StrEnum):
    """What to do with the generated docs."""

    PR = "pr"
    """Commit to a dedicated branch and open (or update) a pull request."""
    COMMIT = "commit"
    """Commit straight to the checked-out branch and push."""
    NONE = "none"
    """Only write files to the workspace; a later step decides what to do."""
    CHECK = "check"
    """Write nothing and fail if the committed docs are stale. Makes no API calls,
    so it suits pull-request CI and forks without secrets."""

    @property
    def publishes(self) -> bool:
        return self in (Mode.PR, Mode.COMMIT)


@dataclass(frozen=True)
class Settings:
    workspace: Path = field(default_factory=Path.cwd)
    source_paths: tuple[str, ...] = (".",)
    include: tuple[str, ...] = DEFAULT_INCLUDE
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    output_dir: str = "docs/api"
    include_private: bool = False
    max_file_bytes: int = 500_000

    # Doc generation
    offline: bool = False
    """Skip the model and build docs from docstrings/JSDoc only."""
    anthropic_api_key: str | None = None
    model: str = DEFAULT_MODEL
    effort: str = "medium"
    max_tokens: int = 16_000
    max_symbols_per_request: int = 40
    """Modules with more symbols than this are documented in several requests."""
    max_chars_per_request: int = 80_000
    """Modules with more source than this are documented in several requests."""
    max_concurrency: int = 4
    max_retries: int = 4
    request_timeout: float = 600.0
    fail_on_error: bool = True

    # Publishing
    mode: Mode = Mode.NONE
    base_branch: str | None = None
    pr_branch: str = "code-to-docs/update"
    pr_title: str = "docs: update API reference"
    commit_message: str = "docs: update API reference"
    commit_author_name: str = "github-actions[bot]"
    commit_author_email: str = "41898282+github-actions[bot]@users.noreply.github.com"
    github_token: str | None = None
    repository: str | None = None
    """``owner/name``, from ``GITHUB_REPOSITORY``."""
    sha: str | None = None
    pr_comment: bool = False
    """Check mode: post (or update) one comment on the pull request listing stale docs."""
    pr_number: int | None = None
    """The pull request being checked, from ``GITHUB_REF`` (``refs/pull/N/merge``)."""
    server_url: str = "https://github.com"
    api_url: str = "https://api.github.com"

    @property
    def output_path(self) -> Path:
        return self.workspace / self.output_dir

    def validate(self) -> None:
        if not self.offline and not self.anthropic_api_key and self.mode is not Mode.CHECK:
            raise ConfigError(
                "anthropic-api-key is required (or set offline: true to build docs "
                "from docstrings only)"
            )
        if self.effort not in EFFORT_LEVELS:
            raise ConfigError(f"effort must be one of {', '.join(EFFORT_LEVELS)}")
        if self.max_concurrency < 1:
            raise ConfigError("max-concurrency must be at least 1")
        if self.max_tokens < 1024:
            raise ConfigError("max-tokens must be at least 1024")
        if self.max_symbols_per_request < 1:
            raise ConfigError("max-symbols-per-request must be at least 1")
        if self.max_chars_per_request < 1000:
            raise ConfigError("max-chars-per-request must be at least 1000")
        if self.max_file_bytes < 1:
            raise ConfigError("max-file-bytes must be positive")
        out = Path(self.output_dir)
        if out.is_absolute() or ".." in out.parts or out == Path():
            raise ConfigError("output-dir must be a subdirectory inside the repository")
        if self.mode.publishes and not self.github_token:
            raise ConfigError(f"github-token is required for mode '{self.mode}'")
        if self.mode is Mode.PR and not self.repository:
            raise ConfigError("GITHUB_REPOSITORY must be set for mode 'pr'")

    @classmethod
    def from_env(cls, env: Mapping[str, str], *, cwd: Path | None = None) -> Settings:
        """Build settings from action inputs (``INPUT_*``) and ``GITHUB_*`` variables."""

        def get(name: str) -> str | None:
            value = env.get(f"INPUT_{name.upper().replace('-', '_')}")
            if value is None:
                return None
            value = value.strip()
            return value or None

        defaults = cls()
        workspace = Path(env.get("GITHUB_WORKSPACE") or cwd or Path.cwd())

        ref_name = env.get("GITHUB_HEAD_REF") or env.get("GITHUB_REF_NAME") or None

        return cls(
            workspace=workspace,
            source_paths=_parse_list(get("paths")) or defaults.source_paths,
            include=_parse_list(get("include")) or defaults.include,
            exclude=_merge_exclude(get("exclude"), get("extend-exclude"), defaults.exclude),
            output_dir=get("output-dir") or defaults.output_dir,
            include_private=_parse_bool(
                get("include-private"), defaults.include_private, "include-private"
            ),
            max_file_bytes=_parse_int(
                get("max-file-bytes"), defaults.max_file_bytes, "max-file-bytes"
            ),
            offline=_parse_bool(get("offline"), defaults.offline, "offline"),
            anthropic_api_key=get("anthropic-api-key") or env.get("ANTHROPIC_API_KEY") or None,
            model=get("model") or defaults.model,
            effort=(get("effort") or defaults.effort).lower(),
            max_tokens=_parse_int(get("max-tokens"), defaults.max_tokens, "max-tokens"),
            max_symbols_per_request=_parse_int(
                get("max-symbols-per-request"),
                defaults.max_symbols_per_request,
                "max-symbols-per-request",
            ),
            max_chars_per_request=_parse_int(
                get("max-chars-per-request"),
                defaults.max_chars_per_request,
                "max-chars-per-request",
            ),
            max_concurrency=_parse_int(
                get("max-concurrency"), defaults.max_concurrency, "max-concurrency"
            ),
            max_retries=_parse_int(get("max-retries"), defaults.max_retries, "max-retries"),
            fail_on_error=_parse_bool(
                get("fail-on-error"), defaults.fail_on_error, "fail-on-error"
            ),
            mode=_parse_mode(get("mode"), defaults.mode),
            base_branch=get("base-branch") or ref_name,
            pr_branch=get("pr-branch") or defaults.pr_branch,
            pr_title=get("pr-title") or defaults.pr_title,
            commit_message=get("commit-message") or defaults.commit_message,
            commit_author_name=get("commit-author-name") or defaults.commit_author_name,
            commit_author_email=get("commit-author-email") or defaults.commit_author_email,
            github_token=get("github-token") or env.get("GITHUB_TOKEN") or None,
            repository=env.get("GITHUB_REPOSITORY") or None,
            sha=env.get("GITHUB_SHA") or None,
            pr_comment=_parse_bool(get("pr-comment"), defaults.pr_comment, "pr-comment"),
            pr_number=_pull_request_number(env.get("GITHUB_REF")),
            server_url=(env.get("GITHUB_SERVER_URL") or defaults.server_url).rstrip("/"),
            api_url=(env.get("GITHUB_API_URL") or defaults.api_url).rstrip("/"),
        )


def _pull_request_number(ref: str | None) -> int | None:
    match = re.fullmatch(r"refs/pull/(\d+)/(?:merge|head)", ref or "")
    return int(match.group(1)) if match else None


def _parse_list(raw: str | None) -> tuple[str, ...]:
    """Split a comma- or newline-separated list, as YAML multi-line inputs produce."""
    if not raw:
        return ()
    items = (part.strip() for line in raw.splitlines() for part in line.split(","))
    return tuple(item for item in items if item and not item.startswith("#"))


def _merge_exclude(
    exclude: str | None, extend: str | None, default: tuple[str, ...]
) -> tuple[str, ...]:
    base = _parse_list(exclude) or default
    extra = tuple(p for p in _parse_list(extend) if p not in base)
    return base + extra


_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


def _parse_bool(raw: str | None, default: bool, name: str) -> bool:
    if raw is None:
        return default
    lowered = raw.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _parse_int(raw: str | None, default: int, name: str) -> int:
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None


def _parse_mode(raw: str | None, default: Mode) -> Mode:
    if raw is None:
        return default
    try:
        return Mode(raw.lower())
    except ValueError:
        choices = ", ".join(m.value for m in Mode)
        raise ConfigError(f"mode must be one of {choices}, got {raw!r}") from None
