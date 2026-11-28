from __future__ import annotations

from pathlib import Path

import pytest

from code_to_docs.config import DEFAULT_EXCLUDE, DEFAULT_INCLUDE
from code_to_docs.discovery import compile_glob, discover, matches_any


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("**/*.py", "a.py", True),
        ("**/*.py", "src/pkg/a.py", True),
        ("**/*.py", "src/pkg/a.pyc", False),
        ("*.py", "src/a.py", False),
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/sub/a.py", False),
        ("src/**", "src/sub/a.py", True),
        ("src/", "src/sub/a.py", True),
        ("**/tests/**", "tests/test_x.py", True),
        ("**/tests/**", "pkg/tests/unit/x.py", True),
        ("**/tests/**", "pkg/testsuite/x.py", False),
        ("**/*.test.*", "web/cart.test.ts", True),
        ("?.js", "a.js", True),
        ("?.js", "ab.js", False),
        ("./lib/*.js", "lib/x.js", True),
        ("a+b.py", "a+b.py", True),
        ("**/*.d.ts", "types/index.d.ts", True),
    ],
)
def test_glob_semantics(pattern: str, path: str, expected: bool) -> None:
    assert bool(compile_glob(pattern).match(path)) is expected


def test_matches_any() -> None:
    assert matches_any("a/b.py", ["*.js", "**/*.py"])
    assert not matches_any("a/b.py", [])


def test_discover_sample_project(sample_project: Path) -> None:
    files = discover(sample_project, ["."], DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs/api")
    assert [f.path for f in files] == [
        "src/geometry/__init__.py",
        "src/geometry/_internal.py",
        "src/geometry/shapes.py",
        "web/cart.ts",
        "web/util.js",
    ]
    assert all(f.absolute.is_file() for f in files)


def test_output_dir_is_always_excluded(sample_project: Path) -> None:
    out = sample_project / "docs/api"
    out.mkdir(parents=True)
    (out / "leak.py").write_text("def x(): ...\n")
    files = discover(sample_project, ["."], DEFAULT_INCLUDE, (), "docs/api")
    assert "docs/api/leak.py" not in [f.path for f in files]


def test_source_paths_restrict_and_deduplicate(sample_project: Path) -> None:
    files = discover(
        sample_project, ["web", "web/cart.ts"], DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs"
    )
    assert [f.path for f in files] == ["web/cart.ts", "web/util.js"]


def test_paths_outside_workspace_are_ignored(sample_project: Path) -> None:
    assert discover(sample_project, [".."], DEFAULT_INCLUDE, (), "docs") == []


def test_unsupported_extensions_are_ignored(sample_project: Path) -> None:
    (sample_project / "notes.md").write_text("# hi")
    (sample_project / "web/style.css").write_text("a{}")
    files = discover(sample_project, ["."], ["**/*"], DEFAULT_EXCLUDE, "docs")
    assert all(not f.path.endswith((".md", ".css")) for f in files)


def test_custom_include(sample_project: Path) -> None:
    files = discover(sample_project, ["."], ["**/*.ts"], DEFAULT_EXCLUDE, "docs")
    assert [f.path for f in files] == ["web/cart.ts"]


def test_symlinks_are_skipped(sample_project: Path) -> None:
    (sample_project / "link.py").symlink_to(sample_project / "src/geometry/shapes.py")
    files = discover(sample_project, ["."], DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs")
    assert "link.py" not in [f.path for f in files]
