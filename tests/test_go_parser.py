"""Go support: extraction, discovery defaults, rendering and chunking."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from code_to_docs.cli import EXIT_OK, main
from code_to_docs.config import DEFAULT_EXCLUDE, DEFAULT_INCLUDE
from code_to_docs.discovery import discover
from code_to_docs.docgen.chunking import Chunk, Part, plan_chunks
from code_to_docs.docgen.offline import DocstringDocGenerator
from code_to_docs.docgen.schema import ModuleDoc, SymbolDoc
from code_to_docs.models import Language, ModuleInfo, Parameter, SymbolKind
from code_to_docs.parsing import language_for, parse_source, parser_for
from code_to_docs.parsing.golang import GoParser, is_exported
from code_to_docs.parsing.javascript import JavaScriptParser
from code_to_docs.render import render_module
from tests.conftest import FIXTURES

GO_PROJECT = FIXTURES / "go_project"


def parse(src: str, path: str = "pkg/mod.go") -> ModuleInfo:
    return parse_source(path, src)


def fixture(name: str) -> ModuleInfo:
    return parse((GO_PROJECT / "cache" / name).read_text(), f"cache/{name}")


def by_name(module: ModuleInfo) -> dict[str, object]:
    return {s.qualified_name: s for s in module.walk()}


# -- registry ---------------------------------------------------------------------


def test_go_is_registered() -> None:
    assert language_for("cmd/main.go") is Language.GO
    assert language_for("x.GO") is Language.GO
    assert isinstance(parser_for(Language.GO), GoParser)
    assert Language.GO.display_name == "Go"
    assert Language.GO.fence == "go"
    with pytest.raises(ValueError, match="JavaScript"):
        JavaScriptParser(Language.GO)


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Get", True), ("get", False), ("_Get", False), ("Ünicode", True), ("", False)],
)
def test_is_exported(name: str, expected: bool) -> None:
    assert is_exported(name) is expected


# -- the fixture package ----------------------------------------------------------


def test_fixture_inventory() -> None:
    module = fixture("cache.go")
    assert module.language is Language.GO
    assert not module.has_syntax_errors
    # The `//go:build` directive is separated by a blank line and is not prose.
    assert module.docstring == (
        "Package cache is a small generic LRU cache with per-entry expiry.\n\n"
        "A Cache is safe for concurrent use by multiple goroutines."
    )
    assert [s.qualified_name for s in module.walk()] == [
        "DefaultCapacity",
        "Expired",
        "Capacity",
        "removed",
        "ErrNotFound",
        "Reason",
        "Cache",
        "Cache.OnEvict",
        "Cache.TTL",
        "Cache.mu",
        "Cache.items",
        "Cache.stats",
        "entry",
        "entry.key",
        "entry.value",
        "Store",
        "Store.Get",
        "Store.Set",
        "New",
        "Option",
        "options",
        "stats",
        "stats.hits",
        "stats.misses",
    ]
    assert [s.qualified_name for s in module.public_only().walk()] == [
        "DefaultCapacity",
        "Expired",
        "Capacity",
        "ErrNotFound",
        "Reason",
        "Cache",
        "Cache.OnEvict",
        "Cache.TTL",
        "Store",
        "Store.Get",
        "Store.Set",
        "New",
        "Option",
    ]


def test_fixture_kinds_and_signatures() -> None:
    module = fixture("cache.go")
    syms = {s.qualified_name: s for s in module.walk()}
    assert syms["Cache"].kind is SymbolKind.CLASS
    assert syms["Cache"].signature == "type Cache[K comparable, V any] struct"
    # Line ranges start at the doc comment, so source links and excerpts carry it.
    assert (syms["Cache"].start_line, syms["Cache"].end_line) == (31, 40)
    assert (syms["Cache.OnEvict"].start_line, syms["Cache.OnEvict"].end_line) == (33, 34)
    assert syms["Store"].kind is SymbolKind.INTERFACE
    assert syms["Store"].signature.startswith("type Store[K comparable, V any] interface {\n")
    assert syms["Store.Get"].kind is SymbolKind.METHOD
    assert syms["Store.Get"].signature == "Get(key K) (V, bool)"
    assert syms["Store.Get"].returns == "(V, bool)"
    assert syms["Store.Set"].docstring == "adds or replaces a value"  # trailing comment
    assert syms["Reason"].kind is SymbolKind.TYPE_ALIAS
    assert syms["Reason"].signature == "type Reason int"
    assert syms["Option"].signature == "type Option func(*options)"
    assert syms["Cache.TTL"].kind is SymbolKind.ATTRIBUTE
    assert syms["Cache.TTL"].signature == 'TTL time.Duration `json:"ttl"`'
    assert syms["Cache.TTL"].returns == "time.Duration"
    assert syms["Cache.TTL"].docstring == "zero means entries never expire"
    assert syms["Cache.OnEvict"].docstring == "OnEvict, if set, is called for every evicted entry."
    assert syms["Cache.stats"].signature == "*stats"  # embedded: named after its type

    new = syms["New"]
    assert new.kind is SymbolKind.FUNCTION
    assert new.signature == (
        "func New[K comparable, V any](capacity int, opts ...Option) *Cache[K, V]"
    )
    assert new.parameters == (Parameter("capacity", "int"), Parameter("opts", "...Option"))
    assert new.returns == "*Cache[K, V]"
    assert new.docstring == "New returns an empty cache holding at most capacity entries."
    assert (new.start_line, new.end_line) == (54, 60)


def test_const_group_iota_and_docs() -> None:
    module = fixture("cache.go")
    expired, capacity, removed = module.symbols[1:4]
    assert expired.signature == "const Expired Reason = iota"
    # Implicit repetition: an empty spec keeps the previous spec's type.
    assert capacity.signature == "const Capacity Reason"
    assert removed.signature == "const removed Reason"
    assert expired.docstring == "Expired means the entry outlived its TTL."
    assert capacity.docstring == "evicted to make room"
    # The comment above a multi-spec group describes the group, not each name.
    assert removed.docstring is None
    assert module.symbols[4].signature == 'var ErrNotFound = errors.New("cache: key not found")'


def test_methods_from_another_file_stay_top_level() -> None:
    module = fixture("lru.go")
    assert module.docstring is None
    assert [(s.qualified_name, s.kind, s.is_public) for s in module.symbols] == [
        ("Cache.Get", SymbolKind.METHOD, True),
        ("Cache.Set", SymbolKind.METHOD, True),
        ("Reason.String", SymbolKind.METHOD, True),
        ("Cache.evict", SymbolKind.METHOD, False),
    ]
    get = module.symbols[0]
    assert get.signature == "func (c *Cache[K, V]) Get(key K) (V, bool)"
    assert get.parameters == (Parameter("key", "K"),)  # the receiver is not a parameter
    assert get.docstring == (
        "Get returns the value for key and whether it was present.\n\n"
        "A hit moves the entry to the front of the LRU list."
    )


# -- declarations -----------------------------------------------------------------

METHODS_SRC = """\
package shapes

// Point is a 2D point.
type Point struct {
	X, Y float64
}

// Scale returns p scaled by k.
func (p Point) Scale(k float64) Point { return Point{p.X * k, p.Y * k} }

func (p *Point) reset() { *p = Point{} }

// Origin is the zero point.
var Origin = Point{}

// Len is a method declared before its type.
func (s Segment) Len() float64 { return 0 }

type Segment struct{ A, B Point }

type hidden struct{}

// Show is exported, but its receiver is not.
func (hidden) Show() {}
"""


def test_methods_nest_under_types_declared_in_the_file() -> None:
    module = parse(METHODS_SRC)
    tree = [(s.qualified_name, [c.qualified_name for c in s.children]) for s in module.symbols]
    assert tree == [
        ("Point", ["Point.X", "Point.Y", "Point.Scale", "Point.reset"]),
        ("Origin", []),
        ("Segment", ["Segment.Len", "Segment.A", "Segment.B"]),
        ("hidden", ["hidden.Show"]),
    ]
    syms = {s.qualified_name: s for s in module.walk()}
    assert syms["Point.Scale"].is_public
    assert not syms["Point.reset"].is_public
    assert syms["Point.X"].signature == "X float64"
    assert syms["Point.Y"].signature == "Y float64"
    # A method of an unexported type is not API, wherever it is declared.
    assert "hidden.Show" not in [s.qualified_name for s in module.public_only().walk()]


def test_unnamed_and_blank_parameters_and_results() -> None:
    module = parse(
        "package p\n\n"
        "func Handle(int, string) error { return nil }\n"
        "func Pair(_ int, b, c string) (n int, err error) { return }\n"
        "func Void() {}\n"
    )
    handle, pair, void = module.symbols
    assert handle.parameters == ()
    assert handle.returns == "error"
    assert pair.parameters == (Parameter("b", "string"), Parameter("c", "string"))
    assert pair.returns == "(n int, err error)"
    assert void.returns is None


def test_type_forms() -> None:
    module = parse(
        "package p\n\n"
        "type (\n"
        "\t// ID identifies a user.\n"
        "\tID = string\n"
        "\n"
        "\t// Number is a type set.\n"
        "\tNumber interface {\n"
        "\t\t~int | ~float64\n"
        "\t}\n"
        "\tHandler func(w Writer) error\n"
        ")\n"
    )
    ident, number, handler = module.symbols
    assert (ident.kind, ident.signature, ident.docstring) == (
        SymbolKind.TYPE_ALIAS,
        "type ID = string",
        "ID identifies a user.",
    )
    # The group's indentation is removed from the signature's later lines.
    assert number.kind is SymbolKind.INTERFACE
    assert number.signature == "type Number interface {\n\t~int | ~float64\n}"
    assert number.children == ()
    assert handler.signature == "type Handler func(w Writer) error"
    assert handler.docstring is None
    # Each spec's lines, not the group's.
    assert (number.start_line, number.end_line) == (7, 10)


def test_single_spec_group_uses_the_group_comment() -> None:
    module = parse(
        "package p\n\n// Limit caps requests.\nconst (\n\tLimit = 10\n)\n\n"
        "// Pool of workers.\ntype (\n\tPool struct{}\n)\n"
    )
    assert [s.docstring for s in module.symbols] == ["Limit caps requests.", "Pool of workers."]


def test_values_multi_name_blank_and_mismatched() -> None:
    module = parse(
        "package p\n\nvar A, _, C = 1, 2, 3\nvar X, Y = pair()\nvar Z int\n"
        'const Long = "' + "x" * 200 + '"\n'
    )
    sigs = [s.signature for s in module.symbols]
    assert sigs[:5] == ["var A = 1", "var C = 3", "var X", "var Y", "var Z int"]
    assert sigs[5].endswith("…") and len(sigs[5]) < 100
    assert module.symbols[4].returns == "int"


def test_doc_comment_rules() -> None:
    module = parse(
        "package p\n\n"
        "// Detached by a blank line.\n\n"
        "func A() {}\n\n"
        "var x = 1 // trailing comment of x\n"
        "func B() {}\n\n"
        "/*\n   C does things.\n*/\n"
        "func C() {}\n\n"
        "//go:noinline\n"
        "// D has a directive in its comment group.\n"
        "//\n"
        "//go:generate stringer\n"
        "func D() {}\n\n"
        "//go:noinline\n"
        "func E() {}\n"
    )
    docs = {s.name: s.docstring for s in module.symbols}
    assert docs == {
        "A": None,
        "x": "trailing comment of x",
        "B": None,
        "C": "C does things.",
        "D": "D has a directive in its comment group.",
        "E": None,
    }


def test_package_comment_rules() -> None:
    assert parse("// Package p does p.\npackage p\n").docstring == "Package p does p."
    assert parse("// Copyright 2026.\n\npackage p\n").docstring is None
    assert parse("/* Package p, block style. */\npackage p\n").docstring == (
        "Package p, block style."
    )


def test_syntax_errors_are_tolerated() -> None:
    module = parse("package p\n\nfunc Good() int { return 1 }\n\nfunc Broken( {\n")
    assert module.has_syntax_errors
    assert "Good" in [s.name for s in module.symbols]


# -- discovery defaults -----------------------------------------------------------


def test_default_globs_include_go_and_skip_tests_vendor_testdata(tmp_path: Path) -> None:
    assert "**/*.go" in DEFAULT_INCLUDE
    root = tmp_path / "repo"
    shutil.copytree(GO_PROJECT, root)
    for extra in ("vendor/github.com/x/y/y.go", "cache/testdata/gen.go"):
        (root / extra).parent.mkdir(parents=True)
        (root / extra).write_text("package y\n")
    found = discover(root, (".",), DEFAULT_INCLUDE, DEFAULT_EXCLUDE, "docs/api")
    assert [f.path for f in found] == ["cache/cache.go", "cache/lru.go"]


# -- rendering --------------------------------------------------------------------


def test_render_go_module() -> None:
    module = parse(METHODS_SRC).public_only()
    doc = DocstringDocGenerator().generate(module)
    page = render_module(module, doc)
    assert "## Structs" in page
    assert "## Classes" not in page
    assert "```go\ntype Point struct\n```" in page
    assert "#### `Point.Scale`" in page
    assert "Scale returns p scaled by k." in page


def test_render_top_level_methods_and_errors_label() -> None:
    module = fixture("lru.go").public_only()
    doc = ModuleDoc(
        summary="LRU operations.",
        overview="",
        symbols=[
            SymbolDoc(
                qualified_name=s.qualified_name,
                summary=f"Does {s.name}.",
                description="",
                parameters=[],
                returns="",
                raises=["ErrNotFound when missing"] if s.name == "Get" else [],
                example="",
            )
            for s in module.walk()
        ],
    )
    page = render_module(module, doc)
    assert "## Functions" in page
    assert "- [`Cache.Get`](#cacheget): Does Get." in page
    assert "### `Reason.String`" in page
    assert "**Errors:**\n\n- ErrNotFound when missing" in page
    assert "Cache.evict" not in page


# -- chunking -----------------------------------------------------------------------

DETACHED_SRC = """\
package p

// T is a type whose methods come later.
type T struct {
	A int
}

func Unrelated() {}

// M1 is first.
func (t T) M1() {}

// M2 is second.
func (t T) M2() {}
"""


def test_whole_part_excerpt_includes_detached_methods() -> None:
    module = parse(DETACHED_SRC)
    t = module.symbols[0]
    assert [c.name for c in t.children] == ["A", "M1", "M2"]
    part = Part(t)
    lines = module.source.splitlines()
    excerpt = part.source_excerpt(lines)
    assert "# lines 3-6" in excerpt
    assert "# lines 10-11\n// M1 is first.\nfunc (t T) M1() {}" in excerpt
    assert "# lines 13-14\n// M2 is second.\nfunc (t T) M2() {}" in excerpt
    assert "Unrelated" not in excerpt
    assert part.last_line == 14


def test_detached_methods_count_toward_the_char_budget_and_slice() -> None:
    module = parse(DETACHED_SRC)
    # A whole part of T is lines 3-6 plus two one-line methods; under a budget too
    # small for that, T is sliced and the header stops before its first field.
    chunks = plan_chunks(module, max_symbols=2, max_chars=10_000)
    names = [[s.qualified_name for s in c.walk()] for c in chunks]
    assert [n for chunk in names for n in chunk] == ["T", "T.A", "T.M1", "T.M2", "Unrelated"]
    first = chunks[0]
    assert first.parts[0].is_slice
    excerpt = first.source_excerpt(module)
    assert excerpt.startswith("# lines 3-4\n// T is a type whose methods come later.")
    whole = plan_chunks(module, max_symbols=50, max_chars=10_000)
    assert len(whole) == 1
    assert whole == [Chunk.of(*module.symbols)]


# -- end to end ---------------------------------------------------------------------


def test_offline_generate_documents_a_go_package(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(GO_PROJECT, root)
    env = {
        "GITHUB_WORKSPACE": str(root),
        "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "INPUT_OFFLINE": "true",
    }
    assert main(["generate"], env) == EXIT_OK
    page = (root / "docs/api/cache/cache.go.md").read_text()
    assert "<sub>Go · package [`cache`](README.md)</sub>" in page
    assert "Package cache is a small generic LRU cache with per-entry expiry." in page
    assert "### `Cache`" in page and "#### `Cache.TTL`" in page
    assert "Cache.mu" not in page  # unexported
    lru = (root / "docs/api/cache/lru.go.md").read_text()
    assert "### `Cache.Get`" in lru
    assert not (root / "docs/api/cache/cache_test.go.md").exists()
    index = (root / "docs/api/README.md").read_text()
    assert "| [`cache/cache.go`](cache/cache.go.md) | Go |" in index


def test_embedded_fields_blank_fields_and_long_interfaces() -> None:
    methods = "\n".join(f"\tM{i}()" for i in range(45))
    module = parse(
        "package p\n\n"
        "type Wrapper struct {\n"
        "\t*io.PipeReader\n"
        "\tlist.List[int]\n"
        '\t_ struct{} `json:"-"`\n'
        "\tName string\n"
        "}\n\n"
        f"type Big interface {{\n{methods}\n}}\n"
    )
    wrapper, big = module.symbols
    fields = [(c.name, c.signature) for c in wrapper.children]
    assert fields == [
        ("PipeReader", "*io.PipeReader"),
        ("List", "list.List[int]"),
        ("Name", "Name string"),
    ]
    assert len(big.children) == 45
    assert big.signature.splitlines()[-1] == "\t// …"
    assert len(big.signature.splitlines()) == 41
