"""Turning extracted symbols into prose: the Claude-backed generator and an
offline generator that only uses existing docstrings."""

from code_to_docs.docgen.base import DocGenerator
from code_to_docs.docgen.claude import ClaudeDocGenerator
from code_to_docs.docgen.offline import DocstringDocGenerator
from code_to_docs.docgen.schema import ModuleDoc, ParameterDoc, SymbolDoc

__all__ = [
    "ClaudeDocGenerator",
    "DocGenerator",
    "DocstringDocGenerator",
    "ModuleDoc",
    "ParameterDoc",
    "SymbolDoc",
]
