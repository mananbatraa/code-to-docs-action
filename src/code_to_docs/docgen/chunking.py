"""Splitting large modules into several requests.

A module with hundreds of symbols does not fit one response: the output would hit
``max-tokens`` long before every symbol is documented. Such a module is split into
*chunks* of whole top-level symbols (a class always travels with its methods), and
each chunk is sent with only the source lines it needs plus the module preamble
(docstring and imports), which carries the context the model needs to read types.

Chunks are planned up front from two budgets (symbols and source characters) and
split again in half if a response still runs out of tokens.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from code_to_docs.models import ModuleInfo, Symbol

PREAMBLE_MAX_CHARS = 8_000
"""Cap on the module preamble repeated in every chunk."""


@dataclass(frozen=True, slots=True)
class Chunk:
    """A run of consecutive top-level symbols documented in one request."""

    symbols: tuple[Symbol, ...]

    def walk(self) -> Iterator[Symbol]:
        for symbol in self.symbols:
            yield from symbol.walk()

    @property
    def inventory_size(self) -> int:
        return sum(1 for _ in self.walk())

    @property
    def first_line(self) -> int:
        return self.symbols[0].start_line

    @property
    def last_line(self) -> int:
        return max(s.end_line for s in self.symbols)

    def split(self) -> tuple[Chunk, Chunk] | None:
        """Halve the chunk by symbol count, or ``None`` for a single symbol."""
        if len(self.symbols) < 2:
            return None
        middle = _balanced_middle(self.symbols)
        return Chunk(self.symbols[:middle]), Chunk(self.symbols[middle:])

    def source_excerpt(self, module: ModuleInfo) -> str:
        """The source lines of this chunk's symbols, each block marked with its line
        range so the model can tell the excerpts apart."""
        lines = module.source.splitlines()
        blocks = [
            f"# lines {symbol.start_line}-{symbol.end_line}\n"
            + "\n".join(lines[symbol.start_line - 1 : symbol.end_line])
            for symbol in self.symbols
        ]
        return "\n\n".join(blocks)


def module_preamble(module: ModuleInfo) -> str:
    """Everything above the first symbol (module docstring, imports, setup),
    truncated to :data:`PREAMBLE_MAX_CHARS`."""
    if not module.symbols:
        return module.source[:PREAMBLE_MAX_CHARS]
    first = min(s.start_line for s in module.symbols)
    preamble = "\n".join(module.source.splitlines()[: first - 1]).strip("\n")
    if len(preamble) > PREAMBLE_MAX_CHARS:
        preamble = preamble[:PREAMBLE_MAX_CHARS].rstrip() + "\n# … (preamble truncated)"
    return preamble


def plan_chunks(module: ModuleInfo, *, max_symbols: int, max_chars: int) -> list[Chunk]:
    """Group top-level symbols greedily, in source order, so that each chunk stays
    within ``max_symbols`` inventory items and ``max_chars`` of source.

    A module within both budgets is a single chunk. A top-level symbol that alone
    exceeds a budget (a huge class) becomes its own chunk rather than being cut,
    because a class split from its methods documents badly.
    """
    if max_symbols < 1 or max_chars < 1:
        raise ValueError("chunk budgets must be positive")
    if not module.symbols:
        return [Chunk(())]
    lines = module.source.splitlines()

    chunks: list[Chunk] = []
    current: list[Symbol] = []
    count = chars = 0
    for symbol in module.symbols:
        size = sum(1 for _ in symbol.walk())
        length = sum(len(line) + 1 for line in lines[symbol.start_line - 1 : symbol.end_line])
        if current and (count + size > max_symbols or chars + length > max_chars):
            chunks.append(Chunk(tuple(current)))
            current, count, chars = [], 0, 0
        current.append(symbol)
        count += size
        chars += length
    chunks.append(Chunk(tuple(current)))
    return chunks


def _balanced_middle(symbols: tuple[Symbol, ...]) -> int:
    """Index that splits ``symbols`` into two halves of similar inventory size,
    leaving at least one symbol on each side."""
    sizes = [sum(1 for _ in s.walk()) for s in symbols]
    total = sum(sizes)
    running = 0
    for index, size in enumerate(sizes[:-1], start=1):
        running += size
        if running * 2 >= total:
            return index
    return len(symbols) - 1
