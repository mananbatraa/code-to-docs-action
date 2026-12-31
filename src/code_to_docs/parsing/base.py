"""Shared tree-sitter plumbing for the language parsers."""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Container
from functools import cache

from tree_sitter import Language as TSLanguage
from tree_sitter import Node, Parser

from code_to_docs.models import Language, ModuleInfo, Scope, Symbol


class LanguageParser(ABC):
    """Turns one source file into a :class:`ModuleInfo`."""

    language: Language

    def __init__(self, language: Language) -> None:
        self.language = language
        self._parser = Parser(_ts_language(language))

    def parse(self, path: str, source: str) -> ModuleInfo:
        data = source.encode("utf-8")
        tree = self._parser.parse(data)
        root = tree.root_node
        ctx = SourceContext(data)
        symbols, docstring = self._extract(root, ctx)
        return ModuleInfo(
            path=path,
            language=self.language,
            source=source,
            symbols=tuple(symbols),
            docstring=docstring,
            has_syntax_errors=root.has_error,
            line_count=source.count("\n") + (0 if source.endswith("\n") or not source else 1),
            package=self._package(root, ctx),
            scope=self._scope(root, ctx),
        )

    @abstractmethod
    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        """Return the top-level symbols and the module docstring."""

    def _package(self, root: Node, ctx: SourceContext) -> str | None:
        """The package the file declares itself part of, for languages that have one."""
        return None

    def _scope(self, root: Node, ctx: SourceContext) -> Scope | None:
        """The file's module structure, for languages whose modules nest."""
        return None


class SourceContext:
    """Byte-accurate access to source text (tree-sitter offsets are in bytes)."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def text(self, node: Node | None) -> str:
        if node is None:
            return ""
        return self.data[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    def span(self, start_byte: int, end_byte: int) -> str:
        return self.data[start_byte:end_byte].decode("utf-8", errors="replace")


def line_range(node: Node) -> tuple[int, int]:
    """1-based inclusive line range of a node."""
    return node.start_point[0] + 1, node.end_point[0] + 1


def package_name(root: Node, ctx: SourceContext, clause: str, names: Container[str]) -> str | None:
    """The name in a file's package clause: the first child of the ``clause`` node whose
    type is in ``names`` (annotations and comments may come before it)."""
    for node in root.named_children:
        if node.type == clause:
            return next((ctx.text(c) for c in node.named_children if c.type in names), None)
    return None


def collapse_whitespace(text: str) -> str:
    """Join a multi-line signature onto one line without changing its tokens."""
    return " ".join(text.split())


MAX_VALUE_CHARS = 80


def truncate_value(value: str, limit: int = MAX_VALUE_CHARS) -> str:
    """Shorten a long initializer so signatures stay readable (the source link has
    the full text)."""
    value = collapse_whitespace(value)
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def clean_docstring(text: str) -> str | None:
    cleaned = inspect.cleandoc(text).strip()
    return cleaned or None


@cache
def _ts_language(language: Language) -> TSLanguage:
    # Imported lazily so a missing optional grammar only breaks its own language.
    if language is Language.PYTHON:
        import tree_sitter_python as grammar  # noqa: PLC0415

        return TSLanguage(grammar.language())
    if language is Language.JAVASCRIPT:
        import tree_sitter_javascript as grammar_js  # noqa: PLC0415

        return TSLanguage(grammar_js.language())
    if language is Language.GO:
        import tree_sitter_go as grammar_go  # noqa: PLC0415

        return TSLanguage(grammar_go.language())
    if language is Language.RUST:
        import tree_sitter_rust as grammar_rust  # noqa: PLC0415

        return TSLanguage(grammar_rust.language())
    if language is Language.JAVA:
        import tree_sitter_java as grammar_java  # noqa: PLC0415

        return TSLanguage(grammar_java.language())
    import tree_sitter_typescript as grammar_ts  # noqa: PLC0415

    if language is Language.TSX:
        return TSLanguage(grammar_ts.language_tsx())
    return TSLanguage(grammar_ts.language_typescript())
