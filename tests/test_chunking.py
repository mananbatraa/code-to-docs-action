"""Planning and slicing chunks of large modules."""

from __future__ import annotations

import pytest

from code_to_docs.docgen.chunking import (
    PREAMBLE_MAX_CHARS,
    Chunk,
    Part,
    module_preamble,
    plan_chunks,
)
from code_to_docs.parsing import parse_source

SOURCE = '''\
"""Shapes."""

import math

def area(r: float) -> float:
    return math.pi * r * r

class Square:
    def __init__(self, side: float) -> None:
        self.side = side

    def area(self) -> float:
        return self.side**2

def perimeter(side: float) -> float:
    return 4 * side
'''

MODULE = parse_source("shapes.py", SOURCE)


def names(chunk: Chunk) -> list[str]:
    return [s.qualified_name for s in chunk.walk()]


def test_small_module_is_one_chunk() -> None:
    (chunk,) = plan_chunks(MODULE, max_symbols=40, max_chars=80_000)
    assert names(chunk) == [s.qualified_name for s in MODULE.walk()]


def test_symbol_budget_groups_whole_top_level_symbols() -> None:
    chunks = plan_chunks(MODULE, max_symbols=4, max_chars=80_000)
    # Square has 4 inventory items (class, __init__, side, area); it fits, so it is
    # kept whole.
    assert [names(c) for c in chunks] == [
        ["area"],
        ["Square", "Square.__init__", "Square.side", "Square.area"],
        ["perimeter"],
    ]
    assert not any(c.sliced_classes for c in chunks)


def test_class_over_the_symbol_budget_is_sliced_by_members() -> None:
    chunks = plan_chunks(MODULE, max_symbols=3, max_chars=80_000)
    # Square (4 items) exceeds the budget alone, so it is cut between its methods;
    # the class entry is documented by its first slice only, ``side`` stays with the
    # ``__init__`` that sets it, and the second slice still packs with the next
    # top-level symbol.
    assert [names(c) for c in chunks] == [
        ["area"],
        ["Square", "Square.__init__", "Square.side"],
        ["Square.area", "perimeter"],
    ]
    assert [[s.name for s in c.sliced_classes] for c in chunks] == [[], ["Square"], ["Square"]]
    assert all(c.inventory_size <= 3 for c in chunks)


def test_char_budget() -> None:
    chunks = plan_chunks(MODULE, max_symbols=40, max_chars=60)
    assert [names(c) for c in chunks] == [
        ["area"],
        ["Square", "Square.__init__", "Square.side"],
        ["Square.area"],
        ["perimeter"],
    ]
    assert [(c.first_line, c.last_line) for c in chunks] == [(5, 6), (8, 10), (12, 13), (15, 16)]


def test_chunks_cover_every_symbol_once_in_order() -> None:
    source = "".join(f"def f{i}(x):\n    return x\n\n" for i in range(25))
    module = parse_source("many.py", source)
    chunks = plan_chunks(module, max_symbols=4, max_chars=80_000)
    assert len(chunks) == 7
    assert all(c.inventory_size <= 4 for c in chunks)
    flat = [n for c in chunks for n in names(c)]
    assert flat == [f"f{i}" for i in range(25)]


def test_module_without_symbols() -> None:
    module = parse_source("empty.py", '"""Only a docstring."""\n')
    (chunk,) = plan_chunks(module, max_symbols=1, max_chars=1)
    assert chunk.symbols == ()


def test_budgets_must_be_positive() -> None:
    with pytest.raises(ValueError):
        plan_chunks(MODULE, max_symbols=0, max_chars=10)


def test_source_excerpt_has_only_the_chunk_lines() -> None:
    chunks = plan_chunks(MODULE, max_symbols=4, max_chars=80_000)
    excerpt = chunks[1].source_excerpt(MODULE)
    assert excerpt.startswith("# lines 8-13\nclass Square:")
    assert "return self.side**2" in excerpt
    assert "def perimeter" not in excerpt
    assert "def area(r" not in excerpt
    assert (chunks[1].first_line, chunks[1].last_line) == (8, 13)


def test_split_balances_inventory_size() -> None:
    (chunk,) = plan_chunks(MODULE, max_symbols=40, max_chars=80_000)
    halves = chunk.split()
    assert halves is not None
    left, right = halves
    assert names(left) == ["area", "Square", "Square.__init__", "Square.side", "Square.area"]
    assert names(right) == ["perimeter"]
    assert left.split() is not None
    assert Chunk(left.parts[:1]).split() is None  # a lone function cannot be cut


def test_preamble_is_everything_above_the_first_symbol() -> None:
    assert module_preamble(MODULE) == '"""Shapes."""\n\nimport math'


def test_preamble_is_truncated() -> None:
    source = "import os\n" * (PREAMBLE_MAX_CHARS // 5) + "def f():\n    pass\n"
    preamble = module_preamble(parse_source("big.py", source))
    assert len(preamble) < PREAMBLE_MAX_CHARS + 50
    assert preamble.endswith("(preamble truncated)")


def test_typescript_module() -> None:
    source = (
        "import { x } from './x';\n\n"
        "export function a(): number { return 1; }\n\n"
        "export class B {\n  m(): void {}\n}\n"
    )
    module = parse_source("mod.ts", source)
    chunks = plan_chunks(module, max_symbols=1, max_chars=80_000)
    assert [c.symbols[0].name for c in chunks] == ["a", "B"]
    assert module_preamble(module) == "import { x } from './x';"


BIG_CLASS = '''\
"""Store."""

import json


@register
class Store:
    """A key-value store.

    Long description.
    """

    name: str = "store"

    def get(self, key: str) -> str:
        return self.data[key]

    def put(self, key: str, value: str) -> None:
        self.data[key] = value

    @property
    def size(self) -> int:
        return len(self.data)

    class Meta:
        def describe(self) -> str:
            return "meta"


def dump(store: Store) -> str:
    return json.dumps(store.data)
'''

STORE = parse_source("store.py", BIG_CLASS)


def test_slices_cover_every_symbol_exactly_once_in_order() -> None:
    for budget in range(1, 9):
        chunks = plan_chunks(STORE, max_symbols=budget, max_chars=80_000)
        flat = [n for c in chunks for n in names(c)]
        assert flat == [s.qualified_name for s in STORE.walk()], budget


def test_nested_class_travels_whole_inside_a_slice() -> None:
    chunks = plan_chunks(STORE, max_symbols=2, max_chars=80_000)
    for chunk in chunks:
        inventory = names(chunk)
        if "Store.Meta" in inventory:
            assert "Store.Meta.describe" in inventory


def test_slice_excerpt_repeats_the_class_header_as_context() -> None:
    chunks = plan_chunks(STORE, max_symbols=2, max_chars=80_000)
    first, second = chunks[0], chunks[1]
    assert names(first) == ["Store", "Store.name"]
    assert names(second) == ["Store.get", "Store.put"]

    head = first.source_excerpt(STORE)
    assert head.startswith("# lines 6-12\n@register\nclass Store:")
    assert "def get" not in head

    later = second.source_excerpt(STORE)
    assert later.startswith("# class header (context only, documented in another part)\n")
    assert '"""A key-value store.' in later
    assert "def get" in later and "def put" in later
    assert "name: str" not in later and "def size" not in later
    # The chunk's line range covers only the members it documents.
    assert second.first_line > first.last_line


def test_char_budget_slices_a_long_class_and_counts_the_header() -> None:
    lines = STORE.source.splitlines()
    (store,) = [s for s in STORE.symbols if s.name == "Store"]
    header = sum(len(line) + 1 for line in lines[store.start_line - 1 : 12])
    chunks = plan_chunks(STORE, max_symbols=100, max_chars=header + 80)
    store_chunks = [c for c in chunks if "Store" in [s.name for s in c.symbols]]
    assert len(store_chunks) > 1
    for chunk in store_chunks:
        # Each slice is priced with the header it repeats.
        assert len(chunk.source_excerpt(STORE)) < header + 80 + 200


def test_class_header_is_truncated_in_slices() -> None:
    doc = "x" * 10_000
    methods = "\n    def a(self):\n        pass\n\n    def b(self):\n        pass\n"
    source = f'class Big:\n    """{doc}"""\n{methods}'
    module = parse_source("big.py", source)
    chunks = plan_chunks(module, max_symbols=2, max_chars=80_000)
    assert [names(c) for c in chunks] == [["Big", "Big.a"], ["Big.b"]]
    assert "(header truncated)" in chunks[1].source_excerpt(module)
    assert len(chunks[1].source_excerpt(module)) < 5_000


def test_class_with_one_member_is_never_sliced() -> None:
    source = (
        "class One:\n"
        + "".join(f"    # {i}\n" for i in range(50))
        + "    def m(self):\n        pass\n"
    )
    module = parse_source("one.py", source)
    (chunk,) = plan_chunks(module, max_symbols=1, max_chars=10)
    assert chunk.sliced_classes == ()
    assert names(chunk) == ["One", "One.m"]


def test_split_reaches_into_a_lone_class() -> None:
    lone = parse_source("s.py", BIG_CLASS.split("def dump", maxsplit=1)[0])
    (store,) = plan_chunks(lone, max_symbols=100, max_chars=80_000)
    halves = store.split()
    assert halves is not None
    left, right = halves
    assert left.sliced_classes and right.sliced_classes
    assert names(left)[0] == "Store"
    assert "Store" not in names(right)
    assert names(left) + names(right) == names(store)

    # Keep halving: every piece ends as a single member (or the class with one).
    pieces = [store]
    while True:
        nxt: list[Chunk] = []
        for piece in pieces:
            cut = piece.split()
            nxt.extend(cut if cut else [piece])
        if nxt == pieces:
            break
        pieces = nxt
    flat = [n for p in pieces for n in names(p)]
    assert flat == names(store)
    assert names(pieces[0]) == ["Store", "Store.name"]
    assert all(len(p.parts[0].members or ()) == 1 for p in pieces)


def test_part_of_a_whole_function_cannot_be_split() -> None:
    (fn,) = [s for s in STORE.symbols if s.name == "dump"]
    assert Part(fn).split() is None
    assert Chunk.of(fn).split() is None
    assert Chunk(()).split() is None


def test_typescript_class_is_sliced() -> None:
    source = (
        "export class Api {\n"
        "  /** Base URL. */\n"
        "  base = '/';\n"
        "  get(): void {}\n"
        "  post(): void {}\n"
        "  put(): void {}\n"
        "}\n"
    )
    module = parse_source("api.ts", source)
    chunks = plan_chunks(module, max_symbols=2, max_chars=80_000)
    flat = [n for c in chunks for n in names(c)]
    assert flat == [s.qualified_name for s in module.walk()]
    assert len(chunks) > 1
    assert all(c.source_excerpt(module).count("export class Api {") == 1 for c in chunks)


INIT_HEAVY = """\
class Client:
    def __init__(self, url: str) -> None:
        self.url = url
        self.retries = 3
        self.timeout = 5.0

    def get(self) -> None:
        pass

    def post(self) -> None:
        pass
"""


def test_slices_never_separate_init_from_the_attributes_it_sets() -> None:
    module = parse_source("client.py", INIT_HEAVY)
    for budget in range(1, 8):
        chunks = plan_chunks(module, max_symbols=budget, max_chars=80_000)
        for chunk in chunks:
            inventory = names(chunk)
            attrs = [
                n for n in inventory if n in ("Client.url", "Client.retries", "Client.timeout")
            ]
            if attrs or "Client.__init__" in inventory:
                assert "Client.__init__" in inventory, budget
                assert len(attrs) == 3, budget
        flat = [n for c in chunks for n in names(c)]
        assert flat == [s.qualified_name for s in module.walk()], budget


def test_slice_excerpt_sends_init_once() -> None:
    module = parse_source("client.py", INIT_HEAVY)
    chunks = plan_chunks(module, max_symbols=5, max_chars=80_000)
    assert [names(c) for c in chunks] == [
        ["Client", "Client.__init__", "Client.url", "Client.retries", "Client.timeout"],
        ["Client.get", "Client.post"],
    ]
    excerpt = chunks[0].source_excerpt(module)
    assert excerpt.count("self.url = url") == 1
    assert excerpt.count("# lines") == 2  # the class header and __init__, nothing nested


def test_halving_keeps_init_with_its_attributes() -> None:
    module = parse_source("client.py", INIT_HEAVY)
    (chunk,) = plan_chunks(module, max_symbols=40, max_chars=80_000)
    halves = chunk.split()
    assert halves is not None
    left, right = halves
    assert names(left) == [
        "Client",
        "Client.__init__",
        "Client.url",
        "Client.retries",
        "Client.timeout",
    ]
    assert names(right) == ["Client.get", "Client.post"]
    # The __init__ unit alone cannot be cut further.
    lone = Chunk((Part(module.symbols[0], module.symbols[0].children[:4]),))
    assert lone.split() is None
