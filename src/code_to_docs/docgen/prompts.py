"""Prompt text. Bump ``PROMPT_VERSION`` whenever the wording changes in a way that
should regenerate existing docs."""

from __future__ import annotations

import json

from code_to_docs.models import ModuleInfo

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
    inventory = [
        {"qualified_name": s.qualified_name, "kind": s.kind.value, "signature": s.signature}
        for s in module.walk()
    ]
    return (
        f"Document the module `{module.path}` ({module.language.display_name}).\n\n"
        "Return exactly one entry in `symbols` for each item of this inventory, using "
        "its `qualified_name` verbatim:\n"
        f"<inventory>\n{json.dumps(inventory, indent=2)}\n</inventory>\n\n"
        f'<source path="{module.path}">\n{module.source}\n</source>'
    )
