"""Best-effort parsing of Google-style, reST and JSDoc docstrings.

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
_REST_PARAM_RE = re.compile(r"^:param\s+(?:[^:]*\s)?([\w*]+):\s*(.*)$")
_REST_RETURNS_RE = re.compile(r"^:returns?:\s*(.*)$")
_REST_RAISES_RE = re.compile(r"^:raises?\s+([\w.]+):\s*(.*)$")
_JSDOC_PARAM_RE = re.compile(
    r"^@(?:param|arg|argument)\s+(?:\{[^}]*\}\s*)?\[?([\w.$]+)[^\s\]]*\]?\s*-?\s*(.*)$"
)
_JSDOC_RETURNS_RE = re.compile(r"^@returns?\s+(?:\{[^}]*\}\s*)?-?\s*(.*)$")
_JSDOC_THROWS_RE = re.compile(r"^@(?:throws|exception)\s+(?:\{([^}]*)\}\s*)?-?\s*(.*)$")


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

    for raw in text.splitlines():
        line = raw.strip()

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
            result.raises.append(f"{kind}: {desc}" if kind else desc)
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
    result.example = _dedent_example(example_lines)
    return result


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
