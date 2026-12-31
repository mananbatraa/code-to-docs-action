"""Language-neutral description of the code a parser extracted.

Parsers produce these; the doc generator and the renderer consume them. They are
the ground truth for names and signatures: the model only adds prose.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from enum import StrEnum


class Language(StrEnum):
    PYTHON = "python"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"
    TSX = "tsx"
    GO = "go"
    RUST = "rust"
    JAVA = "java"

    @property
    def display_name(self) -> str:
        return {
            Language.PYTHON: "Python",
            Language.JAVASCRIPT: "JavaScript",
            Language.TYPESCRIPT: "TypeScript",
            Language.TSX: "TypeScript (TSX)",
            Language.GO: "Go",
            Language.RUST: "Rust",
            Language.JAVA: "Java",
        }[self]

    @property
    def fence(self) -> str:
        """Code-fence info string for Markdown highlighting."""
        return {
            Language.PYTHON: "python",
            Language.JAVASCRIPT: "javascript",
            Language.TYPESCRIPT: "typescript",
            Language.TSX: "tsx",
            Language.GO: "go",
            Language.RUST: "rust",
            Language.JAVA: "java",
        }[self]


class SymbolKind(StrEnum):
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    INTERFACE = "interface"
    TYPE_ALIAS = "type"
    ENUM = "enum"
    CONSTANT = "constant"
    """A module-level value: ``MAX_SIZE = 10`` or ``export const DEFAULTS = {...}``."""
    ATTRIBUTE = "attribute"
    """A class-level field: dataclass/pydantic fields, enum members, TS properties."""

    @property
    def is_callable(self) -> bool:
        return self in (SymbolKind.FUNCTION, SymbolKind.METHOD)

    @property
    def is_value(self) -> bool:
        return self in (SymbolKind.CONSTANT, SymbolKind.ATTRIBUTE)


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    annotation: str | None = None
    default: str | None = None


@dataclass(frozen=True, slots=True)
class Symbol:
    """A documentable declaration: function, method, class, interface, type, enum,
    constant or class attribute."""

    name: str
    qualified_name: str
    kind: SymbolKind
    signature: str
    start_line: int
    end_line: int
    parameters: tuple[Parameter, ...] = ()
    returns: str | None = None
    docstring: str | None = None
    decorators: tuple[str, ...] = ()
    is_async: bool = False
    is_public: bool = True
    is_hidden: bool = False
    """Public but kept out of the documentation by its author (``#[doc(hidden)]``)."""
    children: tuple[Symbol, ...] = ()

    @property
    def is_type(self) -> bool:
        """Whether this declares a type: something methods can belong to."""
        return not (self.kind.is_callable or self.kind.is_value)

    def walk(self) -> Iterator[Symbol]:
        """Yield this symbol and all nested symbols, depth first."""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class Import:
    """One name a Rust ``use`` declaration brings into its module."""

    path: tuple[str, ...]
    """``("crate", "cache", "Cache")``; starts with ``""`` for a leading ``::``."""
    name: str
    """The name it gets here; ``*`` for a glob."""
    is_public: bool
    is_hidden: bool = False

    @property
    def is_glob(self) -> bool:
        return self.name == "*"

    def __str__(self) -> str:
        path = "::".join(self.path)
        if self.is_glob:
            return f"pub use {path}::*"
        return f"pub use {path}" + (f" as {self.name}" if self.name != self.path[-1] else "")


@dataclass(frozen=True, slots=True)
class Scope:
    """What one Rust module declares: a file, or a ``mod name { ... }`` inside one.

    Unlike :attr:`ModuleInfo.symbols`, visibility here is as declared (``pub`` or not),
    because a private module's items can be re-exported from a public one."""

    name: str = ""
    """Empty for the file itself."""
    prefix: str = ""
    """What qualified names in this scope start with, e.g. ``imp::``."""
    is_public: bool = True
    is_hidden: bool = False
    is_file: bool = False
    """A ``mod name;`` declaration: the contents are in another file."""
    file_path: str | None = None
    """The value of a ``#[path = "..."]`` attribute."""
    docstring: str | None = None
    symbols: tuple[Symbol, ...] = ()
    imports: tuple[Import, ...] = ()
    modules: tuple[Scope, ...] = ()


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    """Everything extracted from one source file."""

    path: str
    """Repository-relative POSIX path, e.g. ``src/pkg/mod.py``."""
    language: Language
    source: str
    symbols: tuple[Symbol, ...] = ()
    docstring: str | None = None
    has_syntax_errors: bool = False
    line_count: int = field(default=0)
    package: str | None = None
    """The name in the file's ``package`` clause (Go, Java)."""
    scope: Scope | None = None
    """The file's module structure (Rust), used to follow a crate across files."""

    def walk(self) -> Iterator[Symbol]:
        for symbol in self.symbols:
            yield from symbol.walk()

    def public_only(self) -> ModuleInfo:
        """Return a copy without private symbols (recursively)."""

        def keep(symbols: tuple[Symbol, ...]) -> tuple[Symbol, ...]:
            return tuple(_replace_children(s, keep(s.children)) for s in symbols if s.is_public)

        return replace(self, symbols=keep(self.symbols))

    @property
    def is_empty(self) -> bool:
        return not self.symbols and not self.docstring


def _replace_children(symbol: Symbol, children: tuple[Symbol, ...]) -> Symbol:
    if children == symbol.children:
        return symbol
    return replace(symbol, children=children)
