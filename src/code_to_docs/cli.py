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
from code_to_docs.docgen import ClaudeDocGenerator, DocGenerator, DocstringDocGenerator
from code_to_docs.errors import CodeToDocsError, ConfigError, FatalGenerationError
from code_to_docs.models import ModuleInfo
from code_to_docs.parsing import parse_source
from code_to_docs.pipeline import RunResult, run
from code_to_docs.publish import PublishResult, publish
from code_to_docs.report import pr_body, step_summary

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

    published = PublishResult()
    if result.failed and settings.fail_on_error and settings.mode is not Mode.NONE:
        log.error("not publishing because %d module(s) failed", len(result.failed))
    else:
        published = publish(settings, pr_body(result, settings.output_dir, settings.sha))

    _report(result, published, env)
    if result.failed and settings.fail_on_error:
        return EXIT_FAILED
    return EXIT_OK


def _report(result: RunResult, published: PublishResult, env: Mapping[str, str]) -> None:
    pr = published.pull_request
    gha.set_outputs(
        {
            "changed": "true" if result.written else "false",
            "files": "\n".join(result.written),
            "generated-count": str(len(result.generated)),
            "failed-count": str(len(result.failed)),
            "commit-sha": published.commit_sha or "",
            "pr-number": str(pr.number) if pr else "",
            "pr-url": pr.url if pr else "",
        },
        env,
    )
    gha.write_summary(step_summary(result, published), env)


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
