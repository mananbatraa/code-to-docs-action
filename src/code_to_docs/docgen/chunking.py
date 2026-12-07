"""Splitting large modules into several requests.

A module with hundreds of symbols does not fit one response: the output would hit
``max-tokens`` long before every symbol is documented. Such a module is split into
*chunks*, and each chunk is sent with only the source lines it needs plus the module
preamble (docstring and imports), which carries the context the model needs to read
types.

A chunk is a run of *parts*. Usually a part is one whole top-level symbol, so a
class travels with its methods. A class too large for one request on its own is
cut into *slices* instead: each slice carries the class header (its signature,
decorators, docstring and anything else above the first member) followed by a run
of whole members. The class entry itself is documented by the first slice only;
later slices repeat the header purely as context, so every inventory item is still
documented exactly once.

Chunks are planned up front from two budgets (symbols and source characters) and
split again in half if a response still runs out of tokens; halving reaches into a
class too, down to a single member.

A member need not sit inside its owner's lines: a Go method is declared after (or
before) its type, so a whole part's excerpt is the owner's lines plus those of each
*detached* member, and only members inside the owner bound its header.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from code_to_docs.models import ModuleInfo, Symbol

PREAMBLE_MAX_CHARS = 8_000
"""Cap on the module preamble repeated in every chunk."""

HEADER_MAX_CHARS = 4_000
"""Cap on the class header repeated in every slice of a sliced class."""


@dataclass(frozen=True, slots=True)
class Part:
    """A top-level symbol, whole or as a slice of its members.

    ``members`` is ``None`` for the whole symbol. Otherwise it is a run of
    consecutive direct children of ``symbol`` (a class), each documented whole,
    and ``documents_owner`` says whether the class entry is in this part's
    inventory or its header is only repeated as context.
    """

    symbol: Symbol
    members: tuple[Symbol, ...] | None = None
    documents_owner: bool = True

    @property
    def is_slice(self) -> bool:
        return self.members is not None

    def walk(self) -> Iterator[Symbol]:
        """The inventory items this part documents, depth first."""
        if self.members is None:
            yield from self.symbol.walk()
            return
        if self.documents_owner:
            yield self.symbol
        for member in self.members:
            yield from member.walk()

    @property
    def inventory_size(self) -> int:
        return sum(1 for _ in self.walk())

    @property
    def first_line(self) -> int:
        if self.members is None or self.documents_owner:
            return self.symbol.start_line
        return self.members[0].start_line

    @property
    def last_line(self) -> int:
        if self.members is None:
            return max([self.symbol.end_line, *(m.end_line for m in _detached(self.symbol))])
        return max(m.end_line for m in self.members)

    def as_slice(self) -> Part:
        """This part as an explicit slice of all of its members (a no-op for a
        part that already is a slice)."""
        if self.members is not None:
            return self
        return Part(self.symbol, self.symbol.children, documents_owner=True)

    def split(self) -> tuple[Part, Part] | None:
        """Halve a class part by its members; ``None`` when it cannot be cut
        (not a class with at least two members)."""
        sliced = self.as_slice()
        units = _units(sliced.members or ())
        if len(units) < 2:
            return None
        middle = _middle([sum(_size(m) for m in unit) for unit in units])
        first = tuple(m for unit in units[:middle] for m in unit)
        second = tuple(m for unit in units[middle:] for m in unit)
        return (
            Part(self.symbol, first, documents_owner=sliced.documents_owner),
            Part(self.symbol, second, documents_owner=False),
        )

    def source_excerpt(self, lines: list[str]) -> str:
        """The source of this part, each block marked with its line range."""
        symbol = self.symbol
        if self.members is None:
            blocks = [_block(lines, symbol.start_line, symbol.end_line)]
            blocks += [_block(lines, m.start_line, m.end_line) for m in _detached(symbol)]
            return "\n\n".join(blocks)
        header_end = _header_end(symbol)
        header = _block(lines, symbol.start_line, header_end, cap=HEADER_MAX_CHARS)
        if not self.documents_owner:
            header = f"# class header (context only, documented in another part)\n{header}"
        members = [_block(lines, m.start_line, m.end_line) for m in _heads(self.members)]
        return "\n\n".join([header, *members])


@dataclass(frozen=True, slots=True)
class Chunk:
    """A run of consecutive parts documented in one request."""

    parts: tuple[Part, ...]

    @classmethod
    def of(cls, *symbols: Symbol) -> Chunk:
        """A chunk of whole top-level symbols."""
        return cls(tuple(Part(s) for s in symbols))

    @property
    def symbols(self) -> tuple[Symbol, ...]:
        """The top-level symbols this chunk touches, whole or sliced."""
        return tuple(part.symbol for part in self.parts)

    @property
    def sliced_classes(self) -> tuple[Symbol, ...]:
        """Classes this chunk documents only some members of."""
        return tuple(part.symbol for part in self.parts if part.is_slice)

    def walk(self) -> Iterator[Symbol]:
        for part in self.parts:
            yield from part.walk()

    @property
    def inventory_size(self) -> int:
        return sum(part.inventory_size for part in self.parts)

    @property
    def first_line(self) -> int:
        return self.parts[0].first_line

    @property
    def last_line(self) -> int:
        return max(part.last_line for part in self.parts)

    def split(self) -> tuple[Chunk, Chunk] | None:
        """Halve the chunk by inventory size. A chunk of one class part is cut
        between the class's members; ``None`` when nothing is left to cut."""
        if len(self.parts) >= 2:
            middle = _balanced_middle(self.parts)
            return Chunk(self.parts[:middle]), Chunk(self.parts[middle:])
        if not self.parts:
            return None
        halves = self.parts[0].split()
        if halves is None:
            return None
        return Chunk((halves[0],)), Chunk((halves[1],))

    def source_excerpt(self, module: ModuleInfo) -> str:
        """The source lines of this chunk's parts, each block marked with its line
        range so the model can tell the excerpts apart."""
        lines = module.source.splitlines()
        return "\n\n".join(part.source_excerpt(lines) for part in self.parts)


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
    """Group parts greedily, in source order, so that each chunk stays within
    ``max_symbols`` inventory items and ``max_chars`` of source.

    A module within both budgets is a single chunk. A top-level class that alone
    exceeds a budget is cut into slices of whole members that fit it (each slice
    repeats the class header). Anything else that exceeds a budget alone (a huge
    function, or a class with a single huge member) becomes its own chunk rather
    than being cut mid-body.
    """
    if max_symbols < 1 or max_chars < 1:
        raise ValueError("chunk budgets must be positive")
    if not module.symbols:
        return [Chunk(())]
    lines = module.source.splitlines()

    chunks: list[Chunk] = []
    current: list[Part] = []
    count = chars = 0
    for symbol in module.symbols:
        for part in _parts_of(symbol, lines, max_symbols=max_symbols, max_chars=max_chars):
            size = part.inventory_size
            length = _part_chars(part, lines)
            if current and (count + size > max_symbols or chars + length > max_chars):
                chunks.append(Chunk(tuple(current)))
                current, count, chars = [], 0, 0
            current.append(part)
            count += size
            chars += length
    chunks.append(Chunk(tuple(current)))
    return chunks


def _parts_of(symbol: Symbol, lines: list[str], *, max_symbols: int, max_chars: int) -> list[Part]:
    """``symbol`` as one whole part, or as slices if it is a class over a budget."""
    whole = Part(symbol)
    fits = whole.inventory_size <= max_symbols and _part_chars(whole, lines) <= max_chars
    units = _units(symbol.children)
    if fits or len(units) < 2:
        return [whole]

    header = _span_chars(lines, symbol.start_line, _header_end(symbol), cap=HEADER_MAX_CHARS)
    slices: list[Part] = []
    run: list[Symbol] = []
    # The first slice also documents the class entry itself.
    count, chars = 1, header
    for unit in units:
        size = sum(_size(m) for m in unit)
        length = _span_chars(lines, unit[0].start_line, unit[0].end_line)
        if run and (count + size > max_symbols or chars + length > max_chars):
            slices.append(Part(symbol, tuple(run), documents_owner=not slices))
            run, count, chars = [], 0, header
        run += unit
        count += size
        chars += length
    slices.append(Part(symbol, tuple(run), documents_owner=not slices))
    return slices


def _part_chars(part: Part, lines: list[str]) -> int:
    if part.members is None:
        symbol = part.symbol
        return _span_chars(lines, symbol.start_line, symbol.end_line) + sum(
            _span_chars(lines, m.start_line, m.end_line) for m in _detached(symbol)
        )
    header = _span_chars(
        lines, part.symbol.start_line, _header_end(part.symbol), cap=HEADER_MAX_CHARS
    )
    return header + sum(_span_chars(lines, m.start_line, m.end_line) for m in _heads(part.members))


def _header_end(symbol: Symbol) -> int:
    """Last line of a class header: the line before its first member inside it."""
    inside = [c.start_line for c in symbol.children if _contains(symbol, c)]
    if not inside:
        return symbol.end_line
    return max(symbol.start_line, min(inside) - 1)


def _detached(symbol: Symbol) -> list[Symbol]:
    """Direct children declared outside ``symbol``'s lines (Go methods), heads only."""
    return _heads(tuple(c for c in symbol.children if not _contains(symbol, c)))


def _span_chars(lines: list[str], start: int, end: int, *, cap: int | None = None) -> int:
    total = sum(len(line) + 1 for line in lines[start - 1 : end])
    return total if cap is None else min(total, cap)


def _block(lines: list[str], start: int, end: int, *, cap: int | None = None) -> str:
    body = "\n".join(lines[start - 1 : end])
    if cap is not None and len(body) > cap:
        body = body[:cap].rstrip() + "\n# … (header truncated)"
    return f"# lines {start}-{end}\n{body}"


def _units(members: tuple[Symbol, ...]) -> list[tuple[Symbol, ...]]:
    """``members`` grouped so that a member whose lines lie inside the previous
    one (an instance attribute set in ``__init__``) travels with it: a slice
    boundary never separates them, and their source is sent once."""
    units: list[list[Symbol]] = []
    for member in members:
        if units and _contains(units[-1][0], member):
            units[-1].append(member)
        else:
            units.append([member])
    return [tuple(unit) for unit in units]


def _heads(members: tuple[Symbol, ...]) -> list[Symbol]:
    """The members whose source is not already part of another member's."""
    return [unit[0] for unit in _units(members)]


def _contains(outer: Symbol, inner: Symbol) -> bool:
    return outer.start_line <= inner.start_line and inner.end_line <= outer.end_line


def _balanced_middle(items: tuple[Symbol, ...] | tuple[Part, ...]) -> int:
    """Index that splits ``items`` into two halves of similar inventory size,
    leaving at least one item on each side."""
    return _middle([_size(item) for item in items])


def _middle(sizes: list[int]) -> int:
    total = sum(sizes)
    running = 0
    for index, size in enumerate(sizes[:-1], start=1):
        running += size
        if running * 2 >= total:
            return index
    return len(sizes) - 1


def _size(item: Symbol | Part) -> int:
    if isinstance(item, Part):
        return item.inventory_size
    return sum(1 for _ in item.walk())
