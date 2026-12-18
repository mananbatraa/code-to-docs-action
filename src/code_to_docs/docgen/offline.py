"""Generator that never calls a model: it restructures existing docstrings.

Useful for trying the action without an API key, for forks where secrets are not
available, and as a deterministic baseline in tests.
"""

from __future__ import annotations

from code_to_docs.docgen.docstrings import parse_docstring
from code_to_docs.docgen.schema import ModuleDoc, ParameterDoc, SymbolDoc
from code_to_docs.models import ModuleInfo, Symbol

_VERSION = 3
"""v2: rustdoc sections (``# Errors``, ``# Examples`` ...) in docstrings; v3: Javadoc
``@throws IOException ...`` without braces."""


class DocstringDocGenerator:
    @property
    def fingerprint(self) -> str:
        return f"offline:v{_VERSION}"

    def generate(self, module: ModuleInfo) -> ModuleDoc:
        module_doc = parse_docstring(module.docstring)
        return ModuleDoc(
            summary=module_doc.summary,
            overview=module_doc.description,
            symbols=[_symbol_doc(s) for s in module.walk()],
        )


def _symbol_doc(symbol: Symbol) -> SymbolDoc:
    parsed = parse_docstring(symbol.docstring)
    params = []
    for param in symbol.parameters:
        key = param.name.lstrip("*.").rstrip("?")
        if key in parsed.params:
            params.append(ParameterDoc(name=key, description=parsed.params[key]))
    return SymbolDoc(
        qualified_name=symbol.qualified_name,
        summary=parsed.summary,
        description=parsed.description,
        parameters=params,
        returns=parsed.returns,
        raises=parsed.raises,
        example=parsed.example,
    )
