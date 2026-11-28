from __future__ import annotations

from code_to_docs.docgen.schema import ModuleDoc, ParameterDoc, SymbolDoc
from code_to_docs.parsing import parse_source
from code_to_docs.render import (
    GENERATED_MARKER,
    RenderOptions,
    Slugger,
    doc_path_for,
    render_index,
    render_module,
)
from tests.conftest import FIXTURES, FakeGenerator


def sym(name: str, **kw: object) -> SymbolDoc:
    base: dict[str, object] = {
        "qualified_name": name,
        "summary": "",
        "description": "",
        "parameters": [],
        "returns": "",
        "raises": [],
        "example": "",
    }
    base.update(kw)
    return SymbolDoc.model_validate(base)


SRC = """
class Store:
    def get(self, key: str, default: int | None = None) -> int | None:
        ...

def put(key, value):
    ...
"""


def test_slugger_matches_github() -> None:
    s = Slugger()
    assert s.slug("Cart.add") == "cartadd"
    assert s.slug("to_json") == "to_json"
    assert s.slug("Hello World!") == "hello-world"
    assert s.slug("Cart.add") == "cartadd-1"
    assert s.slug("Cart.add") == "cartadd-2"


def test_doc_path_for() -> None:
    assert doc_path_for("src/a.py") == "src/a.py.md"


def test_render_module_structure() -> None:
    module = parse_source("store.py", SRC)
    doc = ModuleDoc(
        summary="Key-value storage.",
        overview="Use `Store` for reads and `put` for writes.",
        symbols=[
            sym("Store", summary="A store."),
            sym(
                "Store.get",
                summary="Read a key.",
                description="Never raises.",
                parameters=[ParameterDoc(name="key", description="The | key.")],
                returns="The value, or `default`.",
                example="```python\nstore.get('a')\n```",
            ),
            sym("put", summary="Write a key.", raises=["KeyError: never"]),
            sym("hallucinated", summary="Does not exist."),
        ],
    )
    md = render_module(module, doc)
    assert md.startswith(GENERATED_MARKER)
    assert "# `store.py`" in md
    assert "Key-value storage." in md
    assert "## Contents" in md
    assert "- [`Store`](#store): A store." in md
    assert "  - [`Store.get`](#storeget): Read a key." in md
    assert "## Classes" in md and "## Functions" in md
    assert "#### `Store.get`" in md
    assert "```python\ndef get(self, key: str, default: int | None = None) -> int | None\n```" in md
    assert "| Name | Type | Default | Description |" in md
    assert "| `key` | `str` |  | The \\| key. |" in md
    assert "| `default` | `int \\| None` | `None` |  |" in md
    assert "**Returns:** The value, or `default`." in md
    assert "**Example:**\n\n```python\nstore.get('a')\n```" in md
    assert "**Raises:**\n\n- KeyError: never" in md
    assert "hallucinated" not in md
    assert md.endswith("\n") and not md.endswith("\n\n")


def test_untyped_parameters_without_docs_have_no_table() -> None:
    module = parse_source("m.py", "def put(key, value):\n    ...\n")
    md = render_module(module, ModuleDoc(summary="", overview="", symbols=[]))
    assert "**Parameters:**" not in md
    assert "```python\ndef put(key, value)\n```" in md


def test_missing_symbol_doc_still_renders_signature_and_return_type() -> None:
    module = parse_source("m.py", "def f() -> int:\n    return 1\ndef g() -> None: ...\n")
    md = render_module(module, ModuleDoc(summary="", overview="", symbols=[]))
    assert "**Returns:** `int`" in md
    assert md.count("**Returns:**") == 1


def test_source_links_use_branch_and_line_numbers() -> None:
    module = parse_source("pkg/m.py", "\n\ndef f():\n    pass\n")
    options = RenderOptions(source_url="https://github.com/o/r/blob/main")
    md = render_module(module, ModuleDoc(summary="", overview="", symbols=[]), options)
    assert "<sub>Python · [source](https://github.com/o/r/blob/main/pkg/m.py)</sub>" in md
    assert "[source](https://github.com/o/r/blob/main/pkg/m.py#L3-L4)" in md


def test_async_and_decorator_badges() -> None:
    module = parse_source("m.py", "@cached\nasync def f():\n    pass\n")
    md = render_module(module, ModuleDoc(summary="", overview="", symbols=[]))
    assert "`async` `@cached`" in md


def test_typescript_fixture_renders_sections_in_order() -> None:
    src = (FIXTURES / "sample_project/web/cart.ts").read_text()
    module = parse_source("web/cart.ts", src).public_only()
    md = render_module(module, FakeGenerator().generate(module))
    order = [md.index(h) for h in ("## Classes", "## Interfaces", "## Functions")]
    assert order == sorted(order)
    assert "```typescript\nfunction total(items: LineItem[], discount = 0): number\n```" in md


def test_javascript_uses_throws_label() -> None:
    module = parse_source("m.js", "export function f() {}\n")
    doc = ModuleDoc(summary="", overview="", symbols=[sym("f", raises=["TypeError: bad"])])
    assert "**Throws:**\n\n- TypeError: bad" in render_module(module, doc)


def test_duplicate_names_get_unique_anchors() -> None:
    src = (
        "class A:\n    def run(self): ...\nclass B:\n    def run(self): ...\ndef Contents(): ...\n"
    )
    module = parse_source("m.py", src)
    md = render_module(module, FakeGenerator().generate(module))
    # "Contents" heading is taken by the table of contents, so the function gets -1.
    assert "[`Contents`](#contents-1)" in md
    assert "[`A.run`](#arun)" in md and "[`B.run`](#brun)" in md


def test_rendering_is_deterministic() -> None:
    module = parse_source("store.py", SRC)
    doc = FakeGenerator().generate(module)
    assert render_module(module, doc) == render_module(module, doc)


def test_render_index() -> None:
    a = parse_source("b/x.py", "def f(): ...\n")
    b = parse_source("a/y.ts", "export function g() {}\n")
    doc = ModuleDoc(summary="Line | one\nline two", overview="", symbols=[])
    md = render_index([(a, doc), (b, doc)])
    assert "2 modules documented." in md
    lines = md.splitlines()
    assert lines.index(
        "| [`a/y.ts`](a/y.ts.md) | TypeScript | Line \\| one line two |"
    ) < lines.index("| [`b/x.py`](b/x.py.md) | Python | Line \\| one line two |")


def test_render_empty_index() -> None:
    assert "_No documented modules yet._" in render_index([])
