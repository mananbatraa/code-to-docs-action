"""Find the source files to document.

Glob patterns use gitignore-like semantics: ``*`` matches within one path segment,
``**`` matches any number of segments (including none), ``?`` one character.
Python 3.11 has no ``PurePath.full_match``, so patterns are compiled to regexes here.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from code_to_docs.parsing import language_for


@lru_cache(maxsize=256)
def compile_glob(pattern: str) -> re.Pattern[str]:
    pattern = pattern.strip().removeprefix("./")
    if pattern.endswith("/"):
        pattern += "**"
    i, n = 0, len(pattern)
    out: list[str] = []
    while i < n:
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            ch = pattern[i]
            if ch == "*":
                out.append("[^/]*")
            elif ch == "?":
                out.append("[^/]")
            else:
                out.append(re.escape(ch))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    return any(compile_glob(p).match(path) for p in patterns)


@dataclass(frozen=True)
class SourceFile:
    path: str
    """Repository-relative POSIX path."""
    absolute: Path


def discover(
    workspace: Path,
    source_paths: Iterable[str],
    include: Iterable[str],
    exclude: Iterable[str],
    output_dir: str,
) -> list[SourceFile]:
    """Return supported source files under ``source_paths``, sorted by path.

    ``output_dir`` is always excluded so generated docs never feed back in.
    """
    include = tuple(include)
    exclude = (*tuple(exclude), output_dir.rstrip("/") + "/**")
    workspace = workspace.resolve()
    seen: dict[str, SourceFile] = {}
    for root in source_paths:
        base = (workspace / root).resolve()
        if not base.is_relative_to(workspace):
            continue  # never walk outside the repository
        for absolute in _walk(base):
            rel = absolute.relative_to(workspace).as_posix()
            if rel in seen or language_for(rel) is None:
                continue
            if matches_any(rel, include) and not matches_any(rel, exclude):
                seen[rel] = SourceFile(path=rel, absolute=absolute)
    return [seen[key] for key in sorted(seen)]


_ALWAYS_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", ".tox"})


def _walk(base: Path) -> Iterator[Path]:
    if base.is_file():
        yield base
        return
    for dirpath, dirnames, filenames in os.walk(base):
        # Prune heavy directories early; exclude globs still apply to the rest.
        dirnames[:] = sorted(d for d in dirnames if d not in _ALWAYS_SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if not path.is_symlink():
                yield path
