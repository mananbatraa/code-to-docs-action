"""Parser registry: maps file extensions to language parsers."""

from __future__ import annotations

from functools import cache
from pathlib import PurePosixPath

from code_to_docs.errors import ParseError
from code_to_docs.models import Language, ModuleInfo
from code_to_docs.parsing.base import LanguageParser
from code_to_docs.parsing.golang import GoParser
from code_to_docs.parsing.java import JavaParser
from code_to_docs.parsing.javascript import JavaScriptParser
from code_to_docs.parsing.python import PythonParser
from code_to_docs.parsing.rust import RustParser

EXTRACTOR_VERSION = 3
"""Bump when parsers extract different symbols from the same source (v2: constants
and class attributes; v3: instance attributes set in ``__init__``), so cached docs
are regenerated with the new inventory."""

EXTENSIONS: dict[str, Language] = {
    ".py": Language.PYTHON,
    ".pyi": Language.PYTHON,
    ".js": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".ts": Language.TYPESCRIPT,
    ".mts": Language.TYPESCRIPT,
    ".cts": Language.TYPESCRIPT,
    ".tsx": Language.TSX,
    ".go": Language.GO,
    ".rs": Language.RUST,
    ".java": Language.JAVA,
}


def language_for(path: str) -> Language | None:
    return EXTENSIONS.get(PurePosixPath(path).suffix.lower())


@cache
def parser_for(language: Language) -> LanguageParser:
    if language is Language.PYTHON:
        return PythonParser()
    if language is Language.GO:
        return GoParser()
    if language is Language.RUST:
        return RustParser()
    if language is Language.JAVA:
        return JavaParser()
    return JavaScriptParser(language)


def parse_source(path: str, source: str) -> ModuleInfo:
    """Parse ``source`` as the language implied by ``path``'s extension."""
    language = language_for(path)
    if language is None:
        raise ParseError(f"{path}: unsupported file type")
    return parser_for(language).parse(path, source)


__all__ = [
    "EXTENSIONS",
    "EXTRACTOR_VERSION",
    "LanguageParser",
    "language_for",
    "parse_source",
    "parser_for",
]
