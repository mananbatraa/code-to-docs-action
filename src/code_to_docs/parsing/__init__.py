"""Parser registry: maps file extensions to language parsers."""

from __future__ import annotations

from functools import cache
from pathlib import PurePosixPath

from code_to_docs.errors import ParseError
from code_to_docs.models import Language, ModuleInfo
from code_to_docs.parsing.base import LanguageParser
from code_to_docs.parsing.javascript import JavaScriptParser
from code_to_docs.parsing.python import PythonParser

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
}


def language_for(path: str) -> Language | None:
    return EXTENSIONS.get(PurePosixPath(path).suffix.lower())


@cache
def parser_for(language: Language) -> LanguageParser:
    if language is Language.PYTHON:
        return PythonParser()
    return JavaScriptParser(language)


def parse_source(path: str, source: str) -> ModuleInfo:
    """Parse ``source`` as the language implied by ``path``'s extension."""
    language = language_for(path)
    if language is None:
        raise ParseError(f"{path}: unsupported file type")
    return parser_for(language).parse(path, source)


__all__ = ["EXTENSIONS", "LanguageParser", "language_for", "parse_source", "parser_for"]
