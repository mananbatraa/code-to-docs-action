"""Planning and slicing chunks of large modules."""

from __future__ import annotations

import pytest

from code_to_docs.docgen.chunking import (
    PREAMBLE_MAX_CHARS,
    Chunk,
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
    chunks = plan_chunks(MODULE, max_symbols=2, max_chars=80_000)
    # Square has 3 inventory items (class, __init__, area); it is kept whole.
    assert [names(c) for c in chunks] == [
        ["area"],
        ["Square", "Square.__init__", "Square.area"],
        ["perimeter"],
    ]


def test_char_budget() -> None:
    chunks = plan_chunks(MODULE, max_symbols=40, max_chars=60)
    assert [c.symbols[0].name for c in chunks] == ["area", "Square", "perimeter"]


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
    chunks = plan_chunks(MODULE, max_symbols=2, max_chars=80_000)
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
    assert names(left) == ["area", "Square", "Square.__init__", "Square.area"]
    assert names(right) == ["perimeter"]
    assert left.split() is not None
    assert Chunk(left.symbols[:1]).split() is None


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
