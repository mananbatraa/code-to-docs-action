"""Crate pages: a Rust crate's public API, followed through ``mod`` and ``pub use``."""

from __future__ import annotations

from pathlib import Path

import pytest

from code_to_docs.config import Mode, Settings
from code_to_docs.crates import Crate, CrateTarget, build_crates, find_targets
from code_to_docs.docgen import DocstringDocGenerator
from code_to_docs.docgen.schema import ModuleDoc
from code_to_docs.errors import DocGenerationError
from code_to_docs.models import Import
from code_to_docs.parsing import parse_source
from code_to_docs.pipeline import run
from code_to_docs.render import render_crate, render_index, render_module
from tests.conftest import FIXTURES, FakeGenerator

CARGO = '[package]\nname = "my-kv"\nedition = "2021"\n'


def build(files: dict[str, str], edition: str = "2021") -> Crate:
    parsed = {f"src/{name}": parse_source(f"src/{name}", text) for name, text in files.items()}
    documented = {
        path: public for path, m in parsed.items() if not (public := m.public_only()).is_empty
    }
    (crate,) = build_crates([CrateTarget("kv", "src/lib.rs", edition)], parsed, documented)
    return crate


def paths(crate: Crate) -> list[str]:
    return [item.path for item in crate.items]


def methods(crate: Crate, path: str) -> list[tuple[str, str]]:
    item = next(i for i in crate.items if i.path == path)
    return [(m.symbol.name, m.path) for m in item.methods]


def docs_for(crate: Crate) -> dict[str, ModuleDoc]:
    return {m.path: DocstringDocGenerator().generate(m) for m in crate.modules}


# -- module tree -----------------------------------------------------------------


@pytest.mark.parametrize("child", ["net.rs", "net/mod.rs"])
def test_mod_declarations_are_followed_to_their_files(child: str) -> None:
    crate = build(
        {
            "lib.rs": "pub mod net;",
            child: "pub mod tcp; pub struct Net;",
            "net/tcp.rs": "pub fn dial() {}",
            "unused.rs": "pub fn never() {}",
        }
    )
    assert paths(crate) == ["kv::net::Net", "kv::net::tcp::dial"]
    assert [m.path for m in crate.public_modules] == ["kv::net", "kv::net::tcp"]
    assert "src/unused.rs" not in {m.path for m in crate.modules}


def test_file_of_a_module_inside_an_inline_module() -> None:
    crate = build({"lib.rs": "pub mod a { pub mod b; }", "a/b.rs": "pub fn f() {}"})
    assert paths(crate) == ["kv::a::b::f"]
    assert [(m.path, m.is_inline) for m in crate.public_modules] == [
        ("kv::a", True),
        ("kv::a::b", False),
    ]


def test_path_attribute_and_raw_identifier() -> None:
    crate = build(
        {
            "lib.rs": '#[path = "os/linux.rs"]\npub mod sys;\npub mod r#async;',
            "os/linux.rs": "pub mod fd;",
            "os/fd.rs": "pub struct Fd;",
            "async.rs": "pub fn spawn() {}",
        }
    )
    assert paths(crate) == ["kv::async::spawn", "kv::sys::fd::Fd"]


def test_private_hidden_and_test_modules_are_not_public() -> None:
    crate = build(
        {
            "lib.rs": (
                "mod a; pub(crate) mod b; #[doc(hidden)] pub mod c; #[cfg(test)] pub mod d;\n"
                "#[doc(hidden)] pub fn e() {}\n#[cfg(doctest)] pub struct Readme;\n"
                "pub struct S;\nimpl S { #[doc(hidden)] pub fn secret(&self) {} fn own(&self) {} }"
            ),
            **{f"{n}.rs": f"pub fn {n}() {{}}" for n in "abcd"},
        }
    )
    assert paths(crate) == ["kv::S"]
    assert methods(crate, "kv::S") == []
    assert crate.public_modules == ()


# -- re-exports ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        ("pub use imp::Foo;", ["kv::Foo"]),
        ("pub use crate::imp::Foo;", ["kv::Foo"]),
        ("pub use self::imp::{Foo as Bar, make};", ["kv::Bar", "kv::make"]),
        ("pub use imp::*;", ["kv::Foo", "kv::deep::deeper", "kv::make"]),
        ("pub use imp as api;", ["kv::api::Foo", "kv::api::deep::deeper", "kv::api::make"]),
        ("pub use imp::deep::{self};", ["kv::deep::deeper"]),
        ("use imp::deep as d; pub use d::deeper;", ["kv::deeper"]),
        ("pub(crate) use imp::Foo; pub use imp::make;", ["kv::make"]),
        ("#[doc(hidden)] pub use imp::Foo; pub use imp::make;", ["kv::make"]),
        ("pub use imp::Foo as _; pub use imp::make;", ["kv::make"]),
        ("pub mod x { pub use super::imp::Foo; }", ["kv::x::Foo"]),
    ],
)
def test_reexports(use: str, expected: list[str]) -> None:
    imp = "pub struct Foo; struct Own; pub fn make() {} pub mod deep { pub fn deeper() {} }"
    crate = build({"lib.rs": f"mod imp; {use}", "imp.rs": imp})
    assert paths(crate) == expected
    assert crate.reexports == ()


def test_the_shortest_path_wins_and_others_are_aliases() -> None:
    crate = build(
        {
            "lib.rs": "pub mod cache; pub use cache::Cache; pub mod prelude { pub use crate::*; }",
            "cache.rs": "pub struct Cache;",
        }
    )
    (item,) = crate.items
    assert item.path == "kv::Cache"
    assert set(item.aliases) == {"kv::cache::Cache", "kv::prelude::Cache"}


def test_a_declared_name_shadows_a_glob() -> None:
    crate = build(
        {"lib.rs": "mod a; pub use a::*; pub struct X;", "a.rs": "pub struct X; pub struct Y;"}
    )
    assert [(i.path, i.member.path) for i in crate.items] == [
        ("kv::X", "src/lib.rs"),
        ("kv::Y", "src/a.rs"),
    ]


def test_import_cycles_end() -> None:
    crate = build(
        {
            "lib.rs": "pub mod a; pub mod b; pub use a::*; pub use nowhere::Gone;",
            "a.rs": "pub use crate::b::*; pub use crate::b::Lost; pub fn f() {}",
            "b.rs": "pub use crate::a::*; pub use crate::a::Lost;",
        }
    )
    assert paths(crate) == ["kv::f"]
    assert ("kv::Gone", "pub use nowhere::Gone") in {(r.path, r.statement) for r in crate.reexports}


def test_what_other_crates_declare_is_listed_as_written() -> None:
    crate = build(
        {
            "lib.rs": (
                "mod a; pub use serde::Serialize as Ser; pub use ::bytes::*;"
                "pub extern crate alloc; pub use a::Shape::Circle; pub use a::Shape;"
            ),
            "a.rs": "pub enum Shape { Circle, Square }",
        }
    )
    assert paths(crate) == ["kv::Shape"]
    assert [(r.path, r.statement) for r in crate.reexports] == [
        ("kv::*", "pub use ::bytes::*"),
        ("kv::Circle", "pub use a::Shape::Circle"),
        ("kv::Ser", "pub use serde::Serialize as Ser"),
        ("kv::alloc", "pub use ::alloc"),
    ]


def test_edition_2015_paths_start_at_the_crate_root() -> None:
    files = {
        "lib.rs": "mod a; pub mod b;",
        "a.rs": "pub struct A;",
        "b.rs": "pub use a::A; pub fn b() {}",
    }
    assert paths(build(files, "2015")) == ["kv::b::A", "kv::b::b"]
    assert paths(build(files, "2021")) == ["kv::b::b"]


def test_exported_macros_live_at_the_root() -> None:
    crate = build(
        {
            "lib.rs": "#[macro_use] mod m; pub fn f() {}",
            "m.rs": "#[macro_export] macro_rules! kv { () => {} }\nmacro_rules! own { () => {} }",
        }
    )
    assert paths(crate) == ["kv::f", "kv::kv!"]


# -- methods ---------------------------------------------------------------------


def test_methods_are_collected_from_every_impl() -> None:
    crate = build(
        {
            "lib.rs": "mod cache; mod evict; mod admin; pub use cache::Cache as Store;",
            "cache.rs": "pub struct Cache; impl Cache { pub fn get(&self) {} fn own(&self) {} }",
            "evict.rs": "use crate::cache::Cache as C; impl C { pub fn evict(&self) {} }",
            "admin.rs": "impl crate::cache::Cache { pub fn clear(&self) {} pub(crate) fn x() {} }",
        }
    )
    assert methods(crate, "kv::Store") == [
        ("clear", "src/admin.rs"),
        ("evict", "src/evict.rs"),
        ("get", "src/cache.rs"),
    ]


def test_same_named_types_keep_their_own_methods() -> None:
    crate = build(
        {
            "lib.rs": "pub mod a; pub mod b; mod more;",
            "a.rs": "pub struct Iter;",
            "b.rs": "pub struct Iter;",
            "more.rs": "use crate::b::Iter; impl Iter { pub fn next(&self) {} }",
        }
    )
    assert methods(crate, "kv::a::Iter") == []
    assert methods(crate, "kv::b::Iter") == [("next", "src/more.rs")]


def test_platform_variants_share_an_entry() -> None:
    crate = build(
        {
            "lib.rs": (
                '#[cfg(unix)] #[path = "unix.rs"] mod imp;\n'
                '#[cfg(windows)] #[path = "windows.rs"] mod imp;\npub use imp::File;'
            ),
            "unix.rs": "pub struct File; impl File { pub fn fd(&self) {} }",
            "windows.rs": "pub struct File; impl File { pub fn handle(&self) {} }",
        }
    )
    assert paths(crate) == ["kv::File"]
    assert methods(crate, "kv::File") == [("fd", "src/unix.rs"), ("handle", "src/windows.rs")]


# -- parsing and Cargo.toml --------------------------------------------------------


def test_use_trees() -> None:
    source = "use a::{self, b::{c as d, e::*}, /* x */ f}; pub use ::{g, h}; use r#type::X;"
    scope = parse_source("x.rs", source).scope
    assert scope is not None
    assert scope.imports == (
        Import(("a",), "a", False),
        Import(("a", "b", "c"), "d", False),
        Import(("a", "b", "e"), "*", False),
        Import(("a", "f"), "f", False),
        Import(("", "g"), "g", True),
        Import(("", "h"), "h", True),
        Import(("type", "X"), "X", False),
    )


@pytest.mark.parametrize(
    ("cargo", "expected"),
    [
        (CARGO, CrateTarget("my_kv", "c/src/lib.rs", "2021")),
        (CARGO + '[lib]\nname = "kv"\npath = "kv.rs"\n', CrateTarget("kv", "c/kv.rs", "2021")),
        ('[package]\nname = "x"\n', CrateTarget("x", "c/src/lib.rs", "2015")),
        (
            '[package]\nname = "x"\nedition.workspace = true\n',
            CrateTarget("x", "c/src/lib.rs", "2021"),
        ),
        ('[workspace]\nmembers = ["a"]\n', None),
        ("[package]\nname = 3\n", None),
        ("not toml", None),
    ],
)
def test_find_targets(tmp_path: Path, cargo: str, expected: CrateTarget | None) -> None:
    (tmp_path / "c").mkdir()
    (tmp_path / "c/Cargo.toml").write_text(cargo)
    found = find_targets(tmp_path, ["c/src/lib.rs", "c/src/a/b.rs"])
    assert found == ([expected] if expected else [])


# -- rendering -------------------------------------------------------------------


def test_crate_page() -> None:
    crate = build(
        {
            "lib.rs": (
                "//! A store.\n//!\n//! More words.\nmod imp;\n/// Networking.\npub mod net;\n"
                "pub use imp::{Store, LIMIT};\npub use serde::Serialize;\n"
                "mod own { /// Inline.\n pub struct Inner; }\npub use own::Inner;\n"
            ),
            "imp.rs": (
                "/// Holds things.\npub struct Store;\n"
                "impl Store {\n    /// Reads.\n    pub fn get(&self) {}\n}\n"
                "/// Most entries.\npub const LIMIT: u8 = 3;\n"
            ),
            "net.rs": "/// Connects.\npub fn dial() {}\n",
        }
    )
    docs = docs_for(crate)
    page = render_crate(crate, docs)
    assert "# Crate `kv`\n\n<sub>Rust · `src` · 3 files</sub>\n\nA store.\n\nMore words." in page
    assert "| `kv::net` | [`net.rs`](net.rs.md) | Networking. |" in page
    assert "### `kv::Store`\n\n```rust\npub struct Store\npub fn get(&self)\n```" in page
    assert "Holds things. Declared in [`imp.rs`](imp.rs.md#store)." in page
    assert "| [`get`](imp.rs.md#storeget) | `imp.rs` | Reads. |" in page
    assert "| [`kv::net::dial`](net.rs.md#dial) | `net.rs` | Connects. |" in page
    assert "| [`kv::LIMIT`](imp.rs.md#limit) | `imp.rs` | Most entries. |" in page
    assert "| `kv::Serialize` | `pub use serde::Serialize` |" in page
    # Not on lib.rs's own page, so there is nothing to link to.
    assert "### `kv::Inner`" in page
    assert "Inline. Declared in `lib.rs`." in page

    index = render_index([(m, docs[m.path]) for m in crate.modules], [crate])
    assert "| [`kv`](src/README.md) | `src` | Rust | 3 | A store. |" in index


def test_file_pages_show_how_to_import_their_items() -> None:
    crate = build(
        {
            "lib.rs": "mod cache; mod net; pub use cache::Cache;",
            "cache.rs": "pub struct Cache;\npub struct Unexported;",
            "net/mod.rs": "mod tcp;",
            "net/tcp.rs": "use crate::Cache;\nimpl Cache { pub fn serve(&self) {} }",
        }
    )
    docs = docs_for(crate)
    by_path = {m.path: m for m in crate.modules}
    cache = render_module(by_path["src/cache.rs"], docs["src/cache.rs"], package=crate)
    assert "crate [`kv`](README.md)" in cache
    assert cache.count("Exported as") == 1
    assert "Exported as `kv::Cache`." in cache
    tcp = render_module(by_path["src/net/tcp.rs"], docs["src/net/tcp.rs"], package=crate)
    assert "crate [`kv`](../README.md)" in tcp
    assert "Method of [`kv::Cache`](../cache.rs.md#cache)." in tcp


# -- pipeline --------------------------------------------------------------------


def write(root: Path, files: dict[str, str]) -> Settings:
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    return Settings(workspace=root, offline=True)


PROJECT = {
    "Cargo.toml": CARGO,
    "src/lib.rs": "mod a;\npub use a::A;\n",
    "src/a.rs": "pub struct A;\n",
}


def test_run_writes_the_crate_page(tmp_path: Path, fake_generator: FakeGenerator) -> None:
    settings = write(tmp_path, PROJECT)
    result = run(settings, fake_generator)
    # lib.rs has nothing to document itself, but it decides what is public.
    assert fake_generator.calls == ["src/a.rs"]
    page = tmp_path / "docs/api/src/README.md"
    assert "### `my_kv::A`" in page.read_text()
    assert "docs/api/src/README.md" in result.written
    assert run(settings, fake_generator).written == []

    # A re-export changes the pages, without a request.
    write(tmp_path, {"src/lib.rs": "mod a;\npub use a::A as B;\n"})
    result = run(settings, fake_generator)
    assert result.generated == []
    assert result.written == ["docs/api/src/a.rs.md", "docs/api/src/README.md"]
    assert "### `my_kv::B`" in page.read_text()


@pytest.mark.parametrize("gone", ["Cargo.toml", "src/lib.rs", "src/a.rs"])
def test_page_is_removed_with_the_crate(
    tmp_path: Path, fake_generator: FakeGenerator, gone: str
) -> None:
    settings = write(tmp_path, PROJECT)
    run(settings, fake_generator)
    (tmp_path / gone).unlink()
    check = Settings(workspace=tmp_path, offline=True, mode=Mode.CHECK)
    assert "docs/api/src/README.md" in run(check, fake_generator).removed
    assert "docs/api/src/README.md" in run(settings, fake_generator).removed
    assert run(settings, fake_generator).removed == []


def test_failed_file_is_named_without_a_link(tmp_path: Path, fake_generator: FakeGenerator) -> None:
    settings = write(tmp_path, {**PROJECT, "src/lib.rs": "mod a;\npub use a::A;\npub fn f() {}\n"})
    fake_generator.fail["src/a.rs"] = DocGenerationError("rate limited")
    run(settings, fake_generator)
    page = (tmp_path / "docs/api/src/README.md").read_text()
    assert "Declared in `a.rs`." in page
    assert "[`my_kv::f`](lib.rs.md#f)" in page


def test_fixture_crate_page() -> None:
    root = FIXTURES / "rust_project"
    files = {p.relative_to(root).as_posix(): p.read_text() for p in root.glob("src/*.rs")}
    parsed = {path: parse_source(path, text) for path, text in files.items()}
    documented = {path: m.public_only() for path, m in parsed.items()}
    (crate,) = build_crates(find_targets(root, parsed), parsed, documented)
    assert paths(crate) == [
        "kvcache::Cache",
        "kvcache::CacheError",
        "kvcache::CacheStats",
        "kvcache::DEFAULT_CAPACITY",
        "kvcache::Result",
        "kvcache::Store",
        "kvcache::cache!",
    ]
    assert [name for name, _ in methods(crate, "kvcache::Cache")] == [
        "evict_lru",
        "new",
        "peek",
        "purge_expired",
        "put",
        "put_async",
        "stats",
    ]
    assert crate.items[0].aliases == ("kvcache::prelude::Cache",)
