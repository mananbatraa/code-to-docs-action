"""Package pages: a type's methods merged from every file of a Go or Java package."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from code_to_docs.config import Mode, Settings
from code_to_docs.docgen import DocstringDocGenerator
from code_to_docs.errors import DocGenerationError
from code_to_docs.models import ModuleInfo
from code_to_docs.packages import group_packages, package_doc_path
from code_to_docs.parsing import parse_source
from code_to_docs.pipeline import run
from code_to_docs.render import GENERATED_MARKER, Slugger, render_index, render_module
from code_to_docs.render import render_package as render
from tests.conftest import FIXTURES, FakeGenerator

STORE = """// Package kv stores things.
package kv

// Store is a store.
type Store struct{ Size int }

// Open opens a store.
func Open() *Store { return nil }
"""
READ = "package kv\n\n// Get reads.\nfunc (s *Store) Get(k string) string { return k }\n"
WRITE = "package kv\n\nconst Limit = 3\n\n// Add writes.\nfunc (s *Store) Add(k string) {}\n"


def parse(**files: str) -> list[ModuleInfo]:
    """Modules from ``name=source``; ``__`` is a directory separator."""
    return [
        parse_source(f"{name.replace('__', '/')}.go", source).public_only()
        for name, source in files.items()
    ]


def write(root: Path, **files: str) -> Settings:
    for name, source in files.items():
        path = root / f"{name.replace('__', '/')}.go"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    return Settings(workspace=root, offline=True)


# -- grouping --------------------------------------------------------------------


def test_methods_from_every_file_belong_to_their_type() -> None:
    (package,) = group_packages(parse(kv__write=WRITE, kv__store=STORE, kv__read=READ))
    assert (package.name, package.directory, package.doc_path) == ("kv", "kv", "kv/README.md")
    (store,) = package.types
    assert store.declaration.path == "kv/store.go"
    assert [(m.symbol.name, m.path) for m in store.methods] == [
        ("Add", "kv/write.go"),
        ("Get", "kv/read.go"),
    ]
    assert [m.symbol.name for m in package.functions] == ["Open"]
    assert [m.symbol.name for m in package.constants] == ["Limit"]


def test_method_without_a_documented_type_stays_a_function() -> None:
    (package,) = group_packages(parse(kv__read=READ, kv__write=WRITE))
    assert package.types == ()
    assert [m.symbol.qualified_name for m in package.functions] == ["Store.Add", "Store.Get"]


def test_one_file_or_one_directory_each_is_not_a_package() -> None:
    assert group_packages(parse(kv__store=STORE)) == []
    assert group_packages(parse(kv__store=STORE, kv__sub__read=READ)) == []


def test_languages_without_directory_packages_are_left_alone() -> None:
    modules = [parse_source(f"pkg/{n}.py", "def f(): ...\n") for n in "ab"]
    modules += [parse_source(f"src/{n}.rs", "pub fn f() {}\n") for n in "ab"]
    assert group_packages(modules) == []


def test_a_generator_in_the_directory_is_not_part_of_the_library() -> None:
    gen = "//go:build ignore\n\npackage main\n\nfunc Emit() {}\n"
    (package,) = group_packages(parse(kv__a_gen=gen, kv__store=STORE, kv__read=READ))
    assert package.name == "kv"
    assert [m.path for m in package.modules] == ["kv/read.go", "kv/store.go"]


def test_build_constrained_declarations_are_merged() -> None:
    linux = "package kv\n\ntype File struct{}\n\nfunc (f *File) Sync() {}\n"
    windows = linux + "\nfunc (f *File) Handle() int { return 0 }\n"
    package = group_packages(parse(kv__f_linux=linux, kv__f_windows=windows))[0]
    (file,) = package.types
    assert file.declaration.path == "kv/f_linux.go"
    assert [(m.symbol.name, m.path) for m in file.methods] == [
        ("Handle", "kv/f_windows.go"),
        ("Sync", "kv/f_linux.go"),
        ("Sync", "kv/f_windows.go"),
    ]
    page = render(package, {m.path: FakeGenerator().generate(m) for m in package.modules})
    assert page.count("func (f *File) Sync()") == 1


@pytest.mark.parametrize(
    ("path", "source", "expected"),
    [
        ("a.go", "// package wrong\n\n/* package bad */\npackage right // x\n", "right"),
        ("A.java", "/** package wrong; */\n@Deprecated\npackage com.x.y;\n", "com.x.y"),
        ("A.java", "package single;\n", "single"),
        ("A.java", "public class A {}\n", None),
        ("a.py", "package = 1\n", None),
    ],
)
def test_package_name(path: str, source: str, expected: str | None) -> None:
    module = parse_source(path, source)
    assert module.package == expected
    assert module.public_only().package == expected


def test_a_java_file_without_a_package_clause_uses_the_directory_name() -> None:
    modules = [parse_source(f"src/{n}.java", f"public class {n} {{}}\n") for n in "AB"]
    assert group_packages(modules)[0].name == "src"


# -- rendering -------------------------------------------------------------------


def test_package_page_lists_signatures_and_links_to_file_pages() -> None:
    (package,) = group_packages(parse(kv__store=STORE, kv__read=READ, kv__write=WRITE))
    docs = {m.path: DocstringDocGenerator().generate(m) for m in package.modules}
    page = render(package, docs)
    assert page.startswith(f"{GENERATED_MARKER}\n\n# Package `kv`\n")
    assert (
        "```go\ntype Store struct\nfunc (s *Store) Add(k string)\n"
        "func (s *Store) Get(k string) string\n```" in page
    )
    assert "Store is a store. Declared in [`store.go`](store.go.md#store)." in page
    assert "| [`Store.Get`](read.go.md#storeget) | `read.go` | Get reads. |" in page
    assert "| [`Limit`](write.go.md#limit) | `write.go` |" in page
    assert page.count("Package kv stores things.") == 2  # intro and files table

    index = render_index([(m, docs[m.path]) for m in package.modules], [package])
    assert "| [`kv`](kv/README.md) | `kv` | Go | 3 | Package kv stores things. |" in index


def test_file_page_links_to_the_package_and_the_type() -> None:
    (package,) = group_packages(parse(kv__store=STORE, kv__read=READ))
    read = package.modules[0]
    doc = DocstringDocGenerator().generate(read)
    page = render_module(read, doc, package=package)
    assert "<sub>Go · package [`kv`](README.md)</sub>" in page
    assert "Method of [`Store`](store.go.md#store)." in page
    assert "Method of" not in render_module(read, doc)


@pytest.mark.parametrize("fixture", ["go_project", "java_project", "rust_project"])
def test_every_link_between_pages_resolves(tmp_path: Path, fixture: str) -> None:
    shutil.copytree(FIXTURES / fixture, tmp_path / "repo")
    settings = Settings(workspace=tmp_path / "repo", offline=True)
    run(settings, DocstringDocGenerator())
    pages = {p.resolve(): p.read_text() for p in settings.output_path.rglob("*.md")}
    checked = 0
    for page, text in pages.items():
        for target, _, anchor in re.findall(r"\]\(([^)#\s]*)(#(\S+))?\)(?=[ .,:<|\n])", text):
            linked = (page.parent / target).resolve() if target else page
            assert linked in pages, f"{page.name}: {target}"
            if anchor:
                slugger = Slugger()
                body = re.sub(r"```.*?```", "", pages[linked], flags=re.DOTALL)
                slugs = {
                    slugger.slug(h.replace("`", ""))
                    for h in re.findall(r"^#+ (.*)$", body, re.MULTILINE)
                }
                assert anchor in slugs, f"{page.name}: {target}#{anchor}"
            checked += 1
    assert checked > 30


# -- pipeline --------------------------------------------------------------------


def test_run_writes_the_page_without_extra_generation(
    tmp_path: Path, fake_generator: FakeGenerator
) -> None:
    settings = write(tmp_path, kv__store=STORE, kv__read=READ)
    result = run(settings, fake_generator)
    assert "docs/api/kv/README.md" in result.written
    assert sorted(fake_generator.calls) == ["kv/read.go", "kv/store.go"]
    assert run(settings, fake_generator).written == []


def test_changing_one_file_updates_the_package_page(
    tmp_path: Path, fake_generator: FakeGenerator
) -> None:
    settings = write(tmp_path, kv__store=STORE, kv__read=READ)
    run(settings, fake_generator)
    write(tmp_path, kv__read=READ + "\nfunc (s *Store) Has(k string) bool { return true }\n")
    result = run(settings, fake_generator)
    assert result.generated == ["kv/read.go"]
    assert "docs/api/kv/store.go.md" not in result.written
    assert "Store.Has" in (tmp_path / "docs/api/kv/README.md").read_text()


def test_root_package_does_not_replace_the_index(
    tmp_path: Path, fake_generator: FakeGenerator
) -> None:
    run(write(tmp_path, store=STORE, read=READ), fake_generator)
    out = tmp_path / "docs/api"
    assert package_doc_path(".") == "PACKAGE.md"
    assert "# Package `kv`" in (out / "PACKAGE.md").read_text()
    assert "[`kv`](PACKAGE.md)" in (out / "README.md").read_text()


@pytest.mark.parametrize("deleted", [["read"], ["read", "store"]])
def test_page_is_removed_when_the_package_is_no_longer_one(
    tmp_path: Path, fake_generator: FakeGenerator, deleted: list[str]
) -> None:
    settings = write(tmp_path, kv__store=STORE, kv__read=READ, other__store=STORE)
    run(settings, fake_generator)
    for name in deleted:
        (tmp_path / f"kv/{name}.go").unlink()

    check = Settings(workspace=tmp_path, offline=True, mode=Mode.CHECK)
    assert "docs/api/kv/README.md" in run(check, fake_generator).removed
    assert (tmp_path / "docs/api/kv/README.md").exists()

    assert "docs/api/kv/README.md" in run(settings, fake_generator).removed
    assert (tmp_path / "docs/api/kv").exists() is (len(deleted) == 1)
    assert "Packages" not in (tmp_path / "docs/api/README.md").read_text()
    assert run(settings, fake_generator).removed == []


def test_failed_generation_does_not_delete_the_page(
    tmp_path: Path, fake_generator: FakeGenerator
) -> None:
    settings = write(tmp_path, kv__store=STORE, kv__read=READ)
    run(settings, fake_generator)
    (tmp_path / "docs/api/.code-to-docs.json").unlink()  # nothing to fall back on
    fake_generator.fail["kv/read.go"] = DocGenerationError("rate limited")
    result = run(settings, fake_generator)
    assert result.removed == []
    assert (tmp_path / "docs/api/kv/README.md").exists()


def test_handwritten_readme_is_kept(
    tmp_path: Path, fake_generator: FakeGenerator, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = write(tmp_path, kv__store=STORE, kv__read=READ)
    readme = tmp_path / "docs/api/kv/README.md"
    readme.parent.mkdir(parents=True)
    readme.write_text("# My notes\n")
    run(settings, fake_generator)
    assert readme.read_text() == "# My notes\n"
    assert "Packages" not in (tmp_path / "docs/api/README.md").read_text()
    assert "README.md" not in (tmp_path / "docs/api/kv/read.go.md").read_text()

    (tmp_path / "kv/read.go").unlink()  # no longer a package: still not ours to delete
    run(settings, fake_generator)
    assert readme.exists()
