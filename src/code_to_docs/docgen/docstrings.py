"""Best-effort parsing of Google-style, reST, JSDoc/Javadoc and rustdoc docstrings.

rustdoc uses Markdown headings for its conventional sections (``# Arguments``,
``# Returns``, ``# Errors``, ``# Panics``, ``# Examples``); a heading is only read as
a section outside a code fence, and an example keeps just its code (rustdoc's hidden
``# `` lines dropped).

Used by the offline generator, which builds docs without a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_GOOGLE_SECTIONS = {
    "args": "params",
    "arguments": "params",
    "parameters": "params",
    "params": "params",
    "returns": "returns",
    "return": "returns",
    "yields": "returns",
    "raises": "raises",
    "throws": "raises",
    "example": "example",
    "examples": "example",
}
_SECTION_RE = re.compile(r"^(\w+):\s*$")
_GOOGLE_ITEM_RE = re.compile(r"^(\*{0,2}[\w.]+)\s*(?:\([^)]*\))?\s*:\s*(.*)$")
_RUSTDOC_SECTIONS = {
    "arguments": "md_params",
    "parameters": "md_params",
    "params": "md_params",
    "args": "md_params",
    "returns": "returns",
    "errors": "md_raises",
    "panics": "md_panics",
    "example": "md_example",
    "examples": "md_example",
}
_MD_SECTION_RE = re.compile(r"^#{1,3}\s+(\w+)\s*$")
_MD_ITEM_RE = re.compile(r"^[*-]\s+`?([\w.]+)`?\s*(?:[-:\u2013\u2014]\s*)?(.*)$")
_MD_BULLET_RE = re.compile(r"^[*-]\s+(.*)$")
_REST_PARAM_RE = re.compile(r"^:param\s+(?:[^:]*\s)?([\w*]+):\s*(.*)$")
_REST_RETURNS_RE = re.compile(r"^:returns?:\s*(.*)$")
_REST_RAISES_RE = re.compile(r"^:raises?\s+([\w.]+):\s*(.*)$")
_JSDOC_PARAM_RE = re.compile(
    r"^@(?:param|arg|argument)\s+(?:\{[^}]*\}\s*)?\[?([\w.$]+)[^\s\]]*\]?\s*-?\s*(.*)$"
)
_JSDOC_RETURNS_RE = re.compile(r"^@returns?\s+(?:\{[^}]*\}\s*)?-?\s*(.*)$")
_JSDOC_THROWS_RE = re.compile(r"^@(?:throws|exception)\s+(?:\{([^}]*)\}\s*)?-?\s*(.*)$")
# Javadoc names the exception class without braces: `@throws IOException if ...`.
_JAVADOC_EXCEPTION_RE = re.compile(r"^([\w$.]*(?:Exception|Error|Throwable))(?:\s+(.*))?$")


@dataclass
class ParsedDocstring:
    summary: str = ""
    description: str = ""
    params: dict[str, str] = field(default_factory=dict)
    returns: str = ""
    raises: list[str] = field(default_factory=list)
    example: str = ""


def parse_docstring(text: str | None) -> ParsedDocstring:  # noqa: PLR0915 (one-pass state machine)
    result = ParsedDocstring()
    if not text:
        return result

    prose: list[str] = []
    section: str | None = None
    current_param: str | None = None
    example_lines: list[str] = []
    item_indent: int | None = None
    in_fence = False
    md_example: list[str] = []
    new_item = True  # the next line of an Errors/Panics section starts an item

    for raw in text.splitlines():
        line = raw.strip()
        fence = line.startswith("```")

        md = None if in_fence else _MD_SECTION_RE.match(line)
        if md and md.group(1).lower() in _RUSTDOC_SECTIONS:
            section = _RUSTDOC_SECTIONS[md.group(1).lower()]
            current_param, new_item = None, True
            continue
        if md and section != "example":
            # Another rustdoc heading (`# Safety`) ends the section; its text is prose,
            # and the heading stays readable inside a symbol's entry.
            section, current_param = None, None
            prose.append(f"**{md.group(1)}**")
            continue
        if fence:
            in_fence = not in_fence

        if section == "md_example":
            md_example.append(raw)
            continue
        if section == "md_params":
            if m := _MD_ITEM_RE.match(line):
                current_param = m.group(1)
                result.params[current_param] = m.group(2).strip()
            elif line and current_param:
                result.params[current_param] = f"{result.params[current_param]} {line}".strip()
            continue
        if section in ("md_raises", "md_panics"):
            if not line:
                new_item = True
                continue
            bullet = _MD_BULLET_RE.match(line)
            if bullet or new_item or not result.raises:
                item = bullet.group(1) if bullet else line
                result.raises.append(f"Panics: {item}" if section == "md_panics" else item)
            else:
                result.raises[-1] = f"{result.raises[-1]} {line}"
            new_item = False
            continue

        if section == "example" and not line.startswith("@"):
            if _SECTION_RE.match(line) and line[:-1].lower() in _GOOGLE_SECTIONS:
                section = None
            else:
                example_lines.append(raw)
                continue

        header = _SECTION_RE.match(line)
        if header and header.group(1).lower() in _GOOGLE_SECTIONS:
            section = _GOOGLE_SECTIONS[header.group(1).lower()]
            current_param = None
            item_indent = None
            continue

        if m := _REST_PARAM_RE.match(line) or _JSDOC_PARAM_RE.match(line):
            current_param = m.group(1).lstrip("*")
            result.params[current_param] = m.group(2).strip()
            section = "params"
            continue
        if m := _REST_RETURNS_RE.match(line) or _JSDOC_RETURNS_RE.match(line):
            result.returns = m.group(1).strip()
            section, current_param = "returns", None
            continue
        if m := _REST_RAISES_RE.match(line):
            result.raises.append(f"{m.group(1)}: {m.group(2).strip()}")
            section, current_param = "raises", None
            continue
        if m := _JSDOC_THROWS_RE.match(line):
            kind, desc = m.group(1), m.group(2).strip()
            if kind is None and (java := _JAVADOC_EXCEPTION_RE.match(desc)):
                kind, desc = java.group(1), (java.group(2) or "").strip()
            result.raises.append((f"{kind}: {desc}" if desc else kind) if kind else desc)
            section, current_param = "raises", None
            continue
        if line.startswith("@example"):
            section = "example"
            rest = line.removeprefix("@example").strip()
            if rest:
                example_lines.append(rest)
            continue
        if line.startswith("@"):
            section, current_param = "tag", None
            continue

        if section == "params":
            if m := _GOOGLE_ITEM_RE.match(line):
                current_param = m.group(1).lstrip("*")
                result.params[current_param] = m.group(2).strip()
            elif line and current_param:
                result.params[current_param] = f"{result.params[current_param]} {line}".strip()
            continue
        if section == "returns":
            if line:
                result.returns = f"{result.returns} {line}".strip()
            continue
        if section == "raises":
            if line:
                indent = len(raw) - len(raw.lstrip())
                if item_indent is None:
                    item_indent = indent
                if m := _GOOGLE_ITEM_RE.match(line):
                    result.raises.append(f"{m.group(1)}: {m.group(2).strip()}")
                elif result.raises and indent > item_indent:
                    result.raises[-1] = f"{result.raises[-1]} {line}"
                else:
                    result.raises.append(line)
            continue
        if section == "tag":
            continue
        prose.append(raw.rstrip())

    paragraphs = "\n".join(prose).strip().split("\n\n", 1)
    result.summary = " ".join(paragraphs[0].split())
    result.description = paragraphs[1].strip() if len(paragraphs) > 1 else ""
    result.example = _dedent_example(example_lines) or _rustdoc_example(md_example)
    return result


def _rustdoc_example(lines: list[str]) -> str:
    """The code of a rustdoc ``# Examples`` section: the contents of its code fences
    (all of it when there is none), without the ``# `` lines rustdoc hides."""
    if not any(line.strip().startswith("```") for line in lines):
        return _dedent_example(lines)
    code: list[str] = []
    in_fence = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_fence and code and code[-1].strip():
                code.append("")  # a blank line between two examples
            in_fence = not in_fence
            continue
        if in_fence and stripped != "#" and not stripped.startswith("# "):
            code.append(line)
    return _dedent_example(code)


def _dedent_example(lines: list[str]) -> str:
    while lines and not lines[-1].strip():
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return ""
    indent = min(len(line) - len(line.lstrip()) for line in lines if line.strip())
    text = "\n".join(line[indent:] for line in lines)
    return "\n".join(line.removeprefix(">>> ").removeprefix("... ") for line in text.splitlines())
