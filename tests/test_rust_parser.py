"""Rust support: extraction, visibility, rustdoc sections, rendering and chunking."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from code_to_docs.cli import EXIT_OK, main
from code_to_docs.config import DEFAULT_EXCLUDE, DEFAULT_INCLUDE
from code_to_docs.discovery import discover
from code_to_docs.docgen.chunking import Part, plan_chunks
from code_to_docs.docgen.docstrings import parse_docstring
from code_to_docs.docgen.offline import DocstringDocGenerator
from code_to_docs.models import Language, ModuleInfo, Parameter, Symbol, SymbolKind
from code_to_docs.parsing import language_for, parse_source, parser_for
from code_to_docs.parsing.rust import RustParser
from code_to_docs.render import render_module
from tests.conftest import FIXTURES

RUST_PROJECT = FIXTURES / "rust_project"


def parse(src: str, path: str = "src/lib.rs") -> ModuleInfo:
    return parse_source(path, src)


def fixture(name: str) -> ModuleInfo:
    return parse((RUST_PROJECT / "src" / name).read_text(), f"src/{name}")


def by_name(module: ModuleInfo) -> dict[str, Symbol]:
    return {s.qualified_name: s for s in module.walk()}


# -- registry ---------------------------------------------------------------------


def test_rust_is_registered() -> None:
    assert language_for("src/main.rs") is Language.RUST
    assert language_for("LIB.RS") is Language.RUST
    assert isinstance(parser_for(Language.RUST), RustParser)
    assert Language.RUST.display_name == "Rust"
    assert Language.RUST.fence == "rust"


# -- the fixture crate --------------------------------------------------------------


def test_fixture_inventory() -> None:
    module = fixture("lib.rs")
    assert not module.has_syntax_errors
    assert module.docstring is not None
    assert module.docstring.startswith("A small bounded key-value cache.\n\nEntries expire")
    names = {name: s.is_public for name, s in by_name(module).items()}
    assert names == {
        "DEFAULT_CAPACITY": True,
        "Result": True,
        "CacheError": True,
        "CacheError::Full": True,
        "CacheError::ZeroTtl": True,
        "Store": True,
        "Store::Miss": True,
        "Store::get": True,
        "Store::len": True,
        "Store::is_empty": True,
        "Cache": True,
        "Cache.capacity": True,
        "Cache.entries": False,
        "Cache.tick": False,
        "Entry": False,
        "Entry.value": False,
        "Entry.expires_at": False,
        "Entry.used": False,
        "Cache::new": True,
        "Cache::put": True,
        "Cache::peek": True,
        "Cache::put_async": True,
        "Cache::touch": False,  # pub(crate)
        "cache!": True,
    }
    # Top level in source order; the trait impl's `get`/`len` are not listed twice
    # and the #[cfg(test)] module is skipped.
    assert [s.name for s in module.symbols] == [
        "DEFAULT_CAPACITY",
        "Result",
        "CacheError",
        "Store",
        "Cache",
        "Entry",
        "cache!",
    ]


def test_fixture_signatures_and_docs() -> None:
    syms = by_name(fixture("lib.rs"))
    cache = syms["Cache"]
    assert cache.kind is SymbolKind.CLASS
    assert cache.signature == "pub struct Cache<K, V> where K: Eq + Hash"
    assert cache.decorators == ("#[derive(Debug)]",)
    assert cache.start_line == 57  # the doc comment above the attribute
    assert [c.name for c in cache.children] == [
        "capacity",
        "entries",
        "tick",
        "new",
        "put",
        "peek",
        "put_async",
        "touch",
    ]
    assert syms["Cache.tick"].docstring == "logical clock for recency"
    assert syms["Cache.capacity"].returns == "usize"

    put = syms["Cache::put"]
    assert put.kind is SymbolKind.METHOD
    assert put.signature == (
        "pub fn put(&mut self, key: K, value: V, ttl: Duration) -> Result<Option<V>>"
    )
    assert put.parameters == (
        Parameter("key", "K"),
        Parameter("value", "V"),
        Parameter("ttl", "Duration"),
    )
    assert put.returns == "Result<Option<V>>"
    assert syms["Cache::put_async"].is_async
    assert syms["Cache::new"].decorators == ("#[must_use]",)

    error = syms["CacheError"]
    assert error.kind is SymbolKind.ENUM
    assert error.decorators == ("#[derive(Debug, Clone, PartialEq, Eq)]", "#[non_exhaustive]")
    assert syms["CacheError::Full"].signature == "Full { capacity: usize }"
    assert syms["CacheError::ZeroTtl"].docstring == "The entry's time-to-live is zero."

    store = syms["Store"]
    assert store.kind is SymbolKind.INTERFACE
    assert store.signature == "pub trait Store<K, V>"
    assert syms["Store::Miss"].kind is SymbolKind.ATTRIBUTE
    assert syms["Store::Miss"].signature == "type Miss"
    assert syms["Store::is_empty"].signature == "fn is_empty(&self) -> bool"

    assert syms["Result"].signature == "pub type Result<T> = std::result::Result<T, CacheError>"
    assert syms["DEFAULT_CAPACITY"].signature == "pub const DEFAULT_CAPACITY: usize = 128"
    macro = syms["cache!"]
    assert macro.kind is SymbolKind.FUNCTION
    assert macro.signature == "macro_rules! cache"
    assert macro.decorators == ("#[macro_export]",)


def test_methods_of_an_impl_in_another_file_stay_top_level() -> None:
    module = fixture("lru.rs")
    assert module.docstring == "Least-recently-used eviction for [`crate::Cache`]."
    assert [(s.qualified_name, s.kind, s.is_public) for s in module.symbols] == [
        ("Cache::evict_lru", SymbolKind.METHOD, True),
        ("Cache::purge_expired", SymbolKind.METHOD, True),
    ]


# -- declarations -----------------------------------------------------------------


def test_struct_forms_and_unions() -> None:
    module = parse(
        "pub struct Pair(pub i32, String);\n"
        "pub struct Unit;\n"
        "pub(crate) struct Hidden { pub x: u8 }\n"
        "pub union Bits { pub int: u32, float: f32 }\n"
    )
    syms = by_name(module)
    assert syms["Pair"].signature == "pub struct Pair(pub i32, String)"
    assert syms["Pair"].children == ()
    assert syms["Unit"].signature == "pub struct Unit"
    assert not syms["Hidden"].is_public
    assert syms["Hidden.x"].is_public  # reachable once the type is (its own `pub`)
    assert syms["Bits"].kind is SymbolKind.CLASS
    assert syms["Bits"].signature == "pub union Bits"
    assert [(c.name, c.is_public) for c in syms["Bits"].children] == [
        ("int", True),
        ("float", False),
    ]


def test_visibility_rules() -> None:
    module = parse(
        "pub fn a() {}\n"
        "fn b() {}\n"
        "pub(crate) fn c() {}\n"
        "pub(super) fn d() {}\n"
        "pub(in crate::x) fn e() {}\n"
        "pub mod open { pub fn f() {} fn g() {} pub mod deep { pub const H: u8 = 1; } }\n"
        "mod closed { pub fn i() {} }\n"
        "pub(crate) mod internal { pub fn j() {} }\n"
    )
    assert {s.qualified_name: s.is_public for s in module.walk()} == {
        "a": True,
        "b": False,
        "c": False,
        "d": False,
        "e": False,
        "open::f": True,
        "open::g": False,
        "open::deep::H": True,
        "closed::i": False,
        "internal::j": False,
    }


def test_trait_items_and_enum_variants_share_their_parents_visibility() -> None:
    module = parse(
        "trait Private { fn m(&self); }\n"
        "pub trait Public { fn m(&self); const N: u8; }\n"
        "enum E { A }\n"
        "pub enum F { B(u8), C = 2 }\n"
    )
    assert {s.qualified_name: s.is_public for s in module.walk()} == {
        "Private": False,
        "Private::m": False,
        "Public": True,
        "Public::m": True,
        "Public::N": True,
        "E": False,
        "E::A": False,
        "F": True,
        "F::B": True,
        "F::C": True,
    }
    assert by_name(module)["Public::N"].signature == "const N: u8"
    assert by_name(module)["F::C"].signature == "C = 2"


def test_impl_members_nest_and_trait_impls_are_skipped() -> None:
    module = parse(
        "impl Point { pub fn early(&self) {} }\n"
        "/// A point.\n"
        "pub struct Point { pub x: i32 }\n"
        "struct Private;\n"
        "impl Private { pub fn hidden(&self) {} }\n"
        "impl<'a> std::fmt::Display for Point { fn fmt(&self) {} }\n"
        "impl<T> Wrapper<T> { pub fn get(&self) -> &T { todo!() } }\n"
        "impl Point {\n"
        "    /// Origin.\n"
        "    pub const ORIGIN: Point = Point { x: 0 };\n"
        "    pub fn late(self: &Self) {}\n"
        "}\n"
        "impl Other { pub const LONE: u8 = 1; }\n"
        "impl<'a> &'a mut crate::geo::Shape { pub fn scaled(&self) {} }\n"
    )
    syms = by_name(module)
    point = syms["Point"]
    # Children in source order, wherever the impl block sits.
    assert [c.qualified_name for c in point.children] == [
        "Point::early",
        "Point.x",
        "Point::ORIGIN",
        "Point::late",
    ]
    assert syms["Point::ORIGIN"].kind is SymbolKind.ATTRIBUTE
    assert syms["Point::ORIGIN"].docstring == "Origin."
    assert "Point::fmt" not in syms
    assert not syms["Private::hidden"].is_public  # its type is private
    # A type from elsewhere: methods stay top-level; a lone const has no home.
    assert syms["Wrapper::get"].kind is SymbolKind.METHOD
    assert "Other::LONE" not in syms
    assert "Shape::scaled" in syms
    assert [s.qualified_name for s in module.symbols] == [
        "Point",
        "Private",
        "Wrapper::get",
        "Shape::scaled",
    ]


def test_parameters_skip_self_and_keep_patterns() -> None:
    module = parse(
        "pub async unsafe fn f(&mut self, mut buf: Vec<u8>, (a, b): (i32, i32), _: u8,"
        " cb: impl Fn(u8) -> u8) -> std::io::Result<()> where T: Copy {}\n"
    )
    f = module.symbols[0]
    assert f.parameters == (
        Parameter("buf", "Vec<u8>"),
        Parameter("(a, b)", "(i32, i32)"),
        Parameter("cb", "impl Fn(u8) -> u8"),
    )
    assert f.returns == "std::io::Result<()>"
    assert f.is_async
    assert f.signature.endswith("-> std::io::Result<()> where T: Copy")


def test_values_and_aliases() -> None:
    module = parse(
        "pub static mut COUNTER: AtomicUsize = AtomicUsize::new(0);\n"
        'pub const LONG: &str = "' + "x" * 120 + '";\n'
        "pub type Map<K> =\n    HashMap<K, Vec<K>>;\n"
    )
    syms = by_name(module)
    assert syms["COUNTER"].signature == "pub static mut COUNTER: AtomicUsize = AtomicUsize::new(0)"
    assert syms["COUNTER"].returns == "AtomicUsize"
    assert syms["LONG"].signature.endswith("…")
    assert syms["Map"].kind is SymbolKind.TYPE_ALIAS
    assert syms["Map"].signature == "pub type Map<K> =\n    HashMap<K, Vec<K>>"


def test_macros_are_public_only_when_exported() -> None:
    module = parse(
        "/// Exported.\n#[macro_export]\nmacro_rules! up { () => {} }\n"
        "macro_rules! local { () => {} }\n"
        "pub mod m { #[macro_export] macro_rules! nested { () => {} } }\n"
    )
    assert {s.qualified_name: s.is_public for s in module.walk()} == {
        "up!": True,
        "local!": False,
        "nested!": True,  # #[macro_export] puts it at the crate root
    }
    assert by_name(module)["up!"].docstring == "Exported."


def test_doc_comment_rules() -> None:
    module = parse(
        "//! Crate docs.\n"
        "/*! More crate docs. */\n"
        "\n"
        "/// Line docs\n"
        "///   keep their indentation.\n"
        "// an ordinary comment is not docs and does not cut them off\n"
        "#[inline]\n"
        "#[allow(dead_code)]\n"
        "#[doc(hidden)]\n"
        "pub fn a() {}\n"
        "\n"
        "/**\n"
        " * Block docs.\n"
        " *\n"
        " * Second paragraph.\n"
        " */\n"
        "pub fn b() {}\n"
        "\n"
        "// Not docs.\n"
        "pub fn c() {}\n"
        "/* Not docs either. */\n"
        "pub fn d() {}\n"
        "//// Four slashes are an ordinary comment.\n"
        "pub fn e() {}\n"
        "pub struct S {\n"
        "    pub x: u8, // trailing\n"
        "    /// Above y.\n"
        "    pub y: u8, /// not a trailing note\n"
        "    pub z: u8,\n"
        "}\n"
    )
    assert module.docstring == "Crate docs.\nMore crate docs."
    syms = by_name(module)
    a = syms["a"]
    assert a.docstring == "Line docs\n  keep their indentation."
    assert a.decorators == ("#[inline]",)  # lint levels and #[doc] dropped
    assert a.start_line == 4
    assert syms["b"].docstring == "Block docs.\n\nSecond paragraph."
    assert syms["b"].start_line == 12
    assert syms["c"].docstring is None
    assert syms["d"].docstring is None
    assert syms["e"].docstring is None
    assert syms["S.x"].docstring == "trailing"
    assert syms["S.y"].docstring == "Above y."
    # `/// not a trailing note` is an outer doc comment, so it documents `z`.
    assert syms["S.z"].docstring == "not a trailing note"


def test_cfg_test_modules_and_out_of_line_modules_are_skipped() -> None:
    module = parse(
        "pub mod other;\n#[cfg(test)]\nmod tests { #[test] fn t() {} }\n#[test]\nfn lone() {}\n"
    )
    assert [s.qualified_name for s in module.symbols] == ["lone"]
    assert module.symbols[0].decorators == ("#[test]",)


def test_syntax_errors_are_tolerated() -> None:
    module = parse("pub fn ok() {}\npub fn broken( {\n")
    assert module.has_syntax_errors
    assert "ok" in by_name(module)


# -- rustdoc sections ---------------------------------------------------------------

RUSTDOC = """\
Inserts a value.

More detail.

# Arguments

* `key` - the key
  to use.
* `value`: the value

# Returns

The old value.

# Errors

Returns `Full` when full.

* an I/O error
  from disk

# Panics

If capacity is zero.

# Safety

Call with a lock held.

# Examples

Basic use:

```
# use kv::Cache;
let c = Cache::new(3);
#
# // # Errors is not a heading inside a fence
```

```rust
c.put(1);
```
"""


def test_rustdoc_sections() -> None:
    doc = parse_docstring(RUSTDOC)
    assert doc.summary == "Inserts a value."
    assert doc.description == "More detail.\n\n**Safety**\n\nCall with a lock held."
    assert doc.params == {"key": "the key to use.", "value": "the value"}
    assert doc.returns == "The old value."
    assert doc.raises == [
        "Returns `Full` when full.",
        "an I/O error from disk",
        "Panics: If capacity is zero.",
    ]
    assert doc.example == "let c = Cache::new(3);\n\nc.put(1);"


def test_rustdoc_example_without_fences_and_python_examples_untouched() -> None:
    assert parse_docstring("Doc.\n\n# Examples\n\n    f(1)\n").example == "f(1)"
    # A Google-style example keeps its `# comment` lines.
    google = parse_docstring("Doc.\n\nExamples:\n    # setup\n    x = 1\n")
    assert google.example == "# setup\nx = 1"
    # Headings that are not rustdoc sections stay in the prose.
    assert parse_docstring("Doc.\n\n# Notes and more\n").description == "# Notes and more"


# -- discovery defaults -----------------------------------------------------------


def test_default_globs_include_rust_and_skip_target_and_benches(tmp_path: Path) -> None:
    assert "**/*.rs" in DEFAULT_INCLUDE
    root = tmp_path / "repo"
    shutil.copytree(RUST_PROJECT, root)
    for extra in ("target/debug/build/out.rs", "benches/put.rs", "tests/it.rs"):
        (root / extra).parent.mkdir(parents=True, exist_ok=True)
        (root / extra).write_text("fn main() {}\n")
    found = discover(root, (".",), DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs/api")
    assert [f.path for f in found] == ["src/lib.rs", "src/lru.rs", "src/stats.rs"]


# -- rendering --------------------------------------------------------------------


def test_render_rust_module() -> None:
    module = fixture("lib.rs").public_only()
    page = render_module(module, DocstringDocGenerator().generate(module))
    assert "<sub>Rust</sub>" in page
    for title in ("## Structs", "## Traits", "## Types and enums", "## Constants"):
        assert title in page
    assert "## Classes" not in page and "## Interfaces" not in page
    assert "```rust\npub struct Cache<K, V> where K: Eq + Hash\n```" in page
    assert "`#[derive(Debug, Clone, PartialEq, Eq)]` `#[non_exhaustive]`" in page
    assert "@#[" not in page
    assert "#### `Cache::put`" in page and "#### `Cache.capacity`" in page
    assert "| `ttl` | `Duration` | how long the entry stays live. |" in page
    assert "**Errors:**\n\n- [`CacheError::ZeroTtl`] if `ttl` is zero." in page
    assert "- Panics: If `capacity` is zero." in page
    assert "```rust\nuse kvcache::Cache;\n\nlet mut cache = Cache::new(2);" in page
    assert "Cache::touch" not in page and "Entry" not in page
    assert "Cache::fmt" not in page


# -- chunking -----------------------------------------------------------------------

DETACHED_SRC = """\
/// T has methods in a later impl block.
pub struct T {
    pub a: i32,
}

pub fn unrelated() {}

impl T {
    /// First.
    pub fn m1(&self) {}

    /// Second.
    pub fn m2(&self) {}
}
"""


def test_whole_part_excerpt_includes_impl_methods() -> None:
    module = parse(DETACHED_SRC)
    t = module.symbols[0]
    assert [c.name for c in t.children] == ["a", "m1", "m2"]
    excerpt = Part(t).source_excerpt(module.source.splitlines())
    assert "# lines 1-4" in excerpt
    assert "# lines 9-10\n    /// First.\n    pub fn m1(&self) {}" in excerpt
    assert "unrelated" not in excerpt
    chunks = plan_chunks(module, max_symbols=2, max_chars=10_000)
    flat = [s.qualified_name for c in chunks for s in c.walk()]
    assert flat == ["T", "T.a", "T::m1", "T::m2", "unrelated"]


# -- end to end ---------------------------------------------------------------------


def test_offline_generate_documents_a_rust_crate(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(RUST_PROJECT, root)
    env = {
        "GITHUB_WORKSPACE": str(root),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "INPUT_OFFLINE": "true",
    }
    assert main(["generate"], env) == EXIT_OK
    page = (root / "docs/api/src/lib.rs.md").read_text()
    assert "A small bounded key-value cache." in page
    assert "### `Cache`" in page and "### `cache!`" in page
    lru = (root / "docs/api/src/lru.rs.md").read_text()
    assert "### `Cache::evict_lru`" in lru
    index = (root / "docs/api/README.md").read_text()
    assert "| [`src/lib.rs`](src/lib.rs.md) | Rust | A small bounded key-value cache. |" in index


@pytest.mark.parametrize(
    "src",
    ["", "//! Only crate docs.\n", "fn main() {}\n", 'extern "C" { fn abort(); }\n'],
)
def test_small_files(src: str) -> None:
    module = parse(src)
    assert not module.has_syntax_errors
    assert all(s.qualified_name for s in module.walk())
