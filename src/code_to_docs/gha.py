"""GitHub Actions runner integration: workflow commands, outputs, step summary.

Everything degrades to plain logging when not running inside Actions.
"""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path


def in_actions(env: Mapping[str, str] | None = None) -> bool:
    return (env if env is not None else os.environ).get("GITHUB_ACTIONS") == "true"


def _escape_data(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(value: str) -> str:
    return _escape_data(value).replace(":", "%3A").replace(",", "%2C")


def annotation(level: str, message: str, *, file: str | None = None) -> str:
    """Format a ``::warning``/``::error``/``::notice`` workflow command."""
    props = f" file={_escape_property(file)}" if file else ""
    return f"::{level}{props}::{_escape_data(message)}"


def emit_annotation(level: str, message: str, *, file: str | None = None) -> None:
    if in_actions():
        print(annotation(level, message, file=file), file=sys.stdout, flush=True)


def set_outputs(outputs: Mapping[str, str], env: Mapping[str, str] | None = None) -> None:
    """Append to ``$GITHUB_OUTPUT`` using the multi-line-safe heredoc syntax."""
    env = env if env is not None else os.environ
    target = env.get("GITHUB_OUTPUT")
    if not target:
        return
    with Path(target).open("a", encoding="utf-8") as fh:
        for name, value in outputs.items():
            delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
            fh.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def write_summary(markdown: str, env: Mapping[str, str] | None = None) -> None:
    env = env if env is not None else os.environ
    target = env.get("GITHUB_STEP_SUMMARY")
    if not target:
        return
    with Path(target).open("a", encoding="utf-8") as fh:
        fh.write(markdown.rstrip() + "\n")
