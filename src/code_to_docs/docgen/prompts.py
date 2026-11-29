"""Prompt text. Bump ``PROMPT_VERSION`` whenever the wording changes in a way that
should regenerate existing docs."""

from __future__ import annotations

import json
from collections.abc import Iterable

from code_to_docs.docgen.chunking import Chunk, module_preamble
from code_to_docs.docgen.schema import SymbolDoc
from code_to_docs.models import ModuleInfo, Symbol

PROMPT_VERSION = 2

SYSTEM_PROMPT = """\
You write API reference documentation for source code. Your output is rendered \
into Markdown pages that developers read to learn how to use a module without \
opening its source.

The signatures, parameter types and defaults are taken from the parser and shown \
next to your text, so do not repeat them; explain behaviour instead. Base every \
statement on the code you are given. When the code does not make something clear \
(for example, what an external call does), describe what is visible rather than \
guessing. Existing docstrings and comments are good evidence of intent, but the \
code wins when they disagree.

Write for a developer who is about to call this code: lead with what it does and \
when to use it, then the details that would surprise them (side effects, \
mutation, I/O, error cases, performance). Be concise. Use Markdown inline code \
for identifiers. Do not use headings. Examples must use the real names and \
signatures, and should be short; leave the example empty for trivial members \
such as simple getters.

Inventory items of kind `constant` (module-level values) and `attribute` (class \
fields, enum members, properties) only need a `summary` saying what the value \
means and, when useful, a `description` of valid values or units; leave their \
`parameters`, `returns`, `raises` and `example` empty."""


def build_user_prompt(module: ModuleInfo) -> str:
    """Prompt for a module documented in a single request."""
    return (
        f"Document the module `{module.path}` ({module.language.display_name}).\n\n"
        "Return exactly one entry in `symbols` for each item of this inventory, using "
        "its `qualified_name` verbatim:\n"
        f"{_inventory(module.walk())}\n\n"
        f'<source path="{module.path}">\n{module.source}\n</source>'
    )


def build_chunk_prompt(module: ModuleInfo, chunk: Chunk) -> str:
    """Prompt for one chunk of a module too large for a single request. Only the
    chunk's own source is sent, after the module preamble (imports, docstring)."""
    return (
        f"Document lines {chunk.first_line}-{chunk.last_line} of the module "
        f"`{module.path}` ({module.language.display_name}). The module is too large for "
        "one request, so you are given its preamble and the source of the symbols in "
        "this part only; the other parts are documented separately.\n\n"
        f"{_sliced_note(chunk)}"
        "Return exactly one entry in `symbols` for each item of this inventory, using "
        "its `qualified_name` verbatim:\n"
        f"{_inventory(chunk.walk())}\n\n"
        f'<preamble path="{module.path}">\n{module_preamble(module)}\n</preamble>\n\n'
        f'<source path="{module.path}" lines="{chunk.first_line}-{chunk.last_line}">\n'
        f"{chunk.source_excerpt(module)}\n</source>"
    )


def build_overview_prompt(module: ModuleInfo, symbols: Iterable[SymbolDoc]) -> str:
    """Prompt for the module summary and overview of a chunked module, written from
    the per-symbol summaries instead of the (too large) source."""
    kinds = {s.qualified_name: s for s in module.walk()}
    listing = [
        {
            "qualified_name": doc.qualified_name,
            "kind": kinds[doc.qualified_name].kind.value,
            "signature": kinds[doc.qualified_name].signature,
            "summary": doc.summary,
        }
        for doc in symbols
        if doc.qualified_name in kinds
    ]
    return (
        f"The module `{module.path}` ({module.language.display_name}) was documented in "
        "parts because it is large. Write its module-level `summary` and `overview` "
        "from its preamble and the documented symbols below. The overview should say "
        "how the pieces fit together and where a reader should start.\n\n"
        f'<preamble path="{module.path}">\n{module_preamble(module)}\n</preamble>\n\n'
        f"<symbols>\n{json.dumps(listing, indent=2)}\n</symbols>"
    )


def _sliced_note(chunk: Chunk) -> str:
    """Explain class slices, so the model knows the header is context and that the
    class has other members documented elsewhere. Empty for chunks of whole symbols,
    which keeps their prompts (and cached docs) unchanged."""
    names = [cls.qualified_name for cls in chunk.sliced_classes]
    if not names:
        return ""
    listed = ", ".join(f"`{name}`" for name in names)
    return (
        f"The class {listed} is too large for one request, so this part holds only "
        "some of its members, after the class header. Document the members in the "
        "inventory as part of that class; its other members are documented "
        "separately. Document the class itself only if it is in the inventory.\n\n"
    )


def _inventory(symbols: Iterable[Symbol]) -> str:
    items = [
        {"qualified_name": s.qualified_name, "kind": s.kind.value, "signature": s.signature}
        for s in symbols
    ]
    return f"<inventory>\n{json.dumps(items, indent=2)}\n</inventory>"
