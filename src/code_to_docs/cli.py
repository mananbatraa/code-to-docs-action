"""Command-line entry point, used both by the action and locally.

code-to-docs generate            # reads INPUT_* / GITHUB_* like the action does
code-to-docs generate --offline  # docstrings only, no API key needed
code-to-docs inspect src/app.py  # print what the parser extracted, as JSON
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from code_to_docs import __version__, gha
from code_to_docs.config import EFFORT_LEVELS, Mode, Settings
from code_to_docs.docgen import (
    CheckOnlyGenerator,
    ClaudeDocGenerator,
    DocGenerator,
    DocstringDocGenerator,
    claude_fingerprint,
)
from code_to_docs.errors import (
    CodeToDocsError,
    ConfigError,
    FatalGenerationError,
    PublishError,
)
from code_to_docs.models import ModuleInfo
from code_to_docs.parsing import parse_source
from code_to_docs.pipeline import RunResult, run
from code_to_docs.publish import GitHubClient, PublishResult, publish
from code_to_docs.report import CHECK_COMMENT_MARKER, check_comment, pr_body, step_summary

log = logging.getLogger("code_to_docs")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="code-to-docs",
        description="Generate Markdown API docs from Python and JS/TS source with Claude.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="generate docs (flags override INPUT_* env vars)")
    gen.add_argument("--workspace", type=Path, help="repository root (default: cwd)")
    gen.add_argument("--paths", nargs="+", help="source directories or files to scan")
    gen.add_argument("--output-dir", help="where to write docs (default: docs/api)")
    gen.add_argument("--mode", choices=[m.value for m in Mode])
    gen.add_argument(
        "--offline",
        action="store_true",
        default=None,
        help="build docs from docstrings only; no API calls",
    )
    gen.add_argument("--model")
    gen.add_argument("--effort", choices=EFFORT_LEVELS)
    gen.add_argument("--include-private", action="store_true", default=None)
    gen.add_argument("--max-concurrency", type=int)

    inspect = sub.add_parser("inspect", help="print the symbols extracted from files")
    inspect.add_argument("files", nargs="+", type=Path)
    inspect.add_argument("--include-private", action="store_true")
    return parser


def settings_from(args: argparse.Namespace, env: Mapping[str, str]) -> Settings:
    settings = Settings.from_env(env)
    overrides: dict[str, Any] = {}
    if args.workspace is not None:
        overrides["workspace"] = args.workspace.resolve()
    if args.paths:
        overrides["source_paths"] = tuple(args.paths)
    for name in ("output_dir", "model", "effort", "max_concurrency", "offline", "include_private"):
        value = getattr(args, name)
        if value is not None:
            overrides[name] = value
    if args.mode is not None:
        overrides["mode"] = Mode(args.mode)
    return dataclasses.replace(settings, **overrides)


def make_generator(settings: Settings) -> DocGenerator:
    if settings.offline:
        return DocstringDocGenerator()
    if settings.mode is Mode.CHECK:
        return CheckOnlyGenerator(claude_fingerprint(settings.model, settings.effort))
    return ClaudeDocGenerator.from_settings(settings)


def cmd_generate(
    settings: Settings, env: Mapping[str, str], generator: DocGenerator | None = None
) -> int:
    settings.validate()
    generator = generator or make_generator(settings)
    log.info("generating docs into %s with %s", settings.output_dir, generator.fingerprint)
    result = run(settings, generator)
    log.info(
        "%d regenerated, %d cached, %d removed, %d skipped, %d failed",
        len(result.generated),
        len(result.reused),
        len(result.removed),
        len(result.skipped),
        len(result.failed),
    )

    if settings.mode is Mode.CHECK:
        return _check(settings, result, env)

    published = PublishResult()
    if result.failed and settings.fail_on_error and settings.mode.publishes:
        log.error("not publishing because %d module(s) failed", len(result.failed))
    else:
        published = publish(settings, pr_body(result, settings.output_dir, settings.sha))

    _report(result, published, env)
    if result.failed and settings.fail_on_error:
        return EXIT_FAILED
    return EXIT_OK


def _check(settings: Settings, result: RunResult, env: Mapping[str, str]) -> int:
    _report(result, PublishResult(), env, check=True)
    if settings.pr_comment:
        _comment_on_pull_request(settings, result)
    if result.up_to_date:
        log.info("docs in %s are up to date", settings.output_dir)
        return EXIT_OK
    for path in result.outdated:
        gha.emit_annotation("error", "API docs are out of date for this file", file=path)
    log.error(
        "docs in %s are out of date: %d module(s) changed, %d file(s) differ, %d to remove. "
        "Regenerate them (mode: pr or commit) or run `code-to-docs generate` locally.",
        settings.output_dir,
        len(result.outdated),
        len(result.written),
        len(result.removed),
    )
    return EXIT_FAILED


def _comment_on_pull_request(
    settings: Settings, result: RunResult, client: GitHubClient | None = None
) -> None:
    """Best effort: a missing PR context or a read-only token (pull requests from
    forks) only produces a warning, never a failed check."""
    if settings.pr_number is None or not settings.repository:
        log.info("pr-comment: not a pull_request event, no comment posted")
        return
    if not settings.github_token:
        gha.emit_annotation("warning", "pr-comment needs github-token; no comment posted")
        return
    client = client or GitHubClient(settings.github_token, settings.api_url)
    try:
        url = client.upsert_comment(
            settings.repository,
            settings.pr_number,
            CHECK_COMMENT_MARKER,
            check_comment(result, settings.output_dir),
            # Stay quiet on PRs that never had stale docs; once a comment exists,
            # keep it current so it flips to "up to date" after the fix.
            create=not result.up_to_date,
        )
    except PublishError as exc:
        gha.emit_annotation("warning", f"could not comment on the pull request: {exc}")
        log.warning("could not comment on the pull request: %s", exc)
        return
    if url:
        log.info("pull request comment: %s", url)


def _report(
    result: RunResult, published: PublishResult, env: Mapping[str, str], *, check: bool = False
) -> None:
    pr = published.pull_request
    gha.set_outputs(
        {
            "changed": "false" if result.up_to_date else "true",
            "files": "\n".join(result.written),
            "generated-count": str(len(result.generated)),
            "failed-count": str(len(result.failed)),
            "commit-sha": published.commit_sha or "",
            "pr-number": str(pr.number) if pr else "",
            "pr-url": pr.url if pr else "",
        },
        env,
    )
    gha.write_summary(step_summary(result, published, check=check), env)


def cmd_inspect(files: Sequence[Path], include_private: bool) -> int:
    out: list[dict[str, Any]] = []
    for file in files:
        module = parse_source(file.as_posix(), file.read_text(encoding="utf-8"))
        if not include_private:
            module = module.public_only()
        out.append(_module_json(module))
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return EXIT_OK


def _module_json(module: ModuleInfo) -> dict[str, Any]:
    data = dataclasses.asdict(module)
    data.pop("source")
    return data


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = env if env is not None else os.environ
    args = build_parser().parse_args(argv)
    debug = args.verbose or env.get("RUNNER_DEBUG") == "1"
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )
    if not debug:
        for noisy in ("httpx", "httpcore", "anthropic"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        if args.command == "inspect":
            return cmd_inspect(args.files, args.include_private)
        return cmd_generate(settings_from(args, env), env)
    except ConfigError as exc:
        log.error("configuration error: %s", exc)
        gha.emit_annotation("error", f"configuration error: {exc}")
        return EXIT_CONFIG
    except FatalGenerationError as exc:
        log.error("%s", exc)
        gha.emit_annotation("error", str(exc))
        return EXIT_FAILED
    except CodeToDocsError as exc:
        log.error("%s", exc)
        gha.emit_annotation("error", str(exc))
        return EXIT_FAILED
    except OSError as exc:
        log.error("%s", exc)
        return EXIT_FAILED
