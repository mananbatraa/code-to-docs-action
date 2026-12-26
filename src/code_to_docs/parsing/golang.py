"""Go extraction with tree-sitter-go.

Go has no classes and no export keyword, so the mapping is:

- a struct type is a ``CLASS`` whose fields are ``ATTRIBUTE`` children (an embedded
  field is named after its type, as Go does);
- an interface type is an ``INTERFACE`` whose method set is ``METHOD`` children;
- any other named type (``type Level int``, ``type ID = string``, func types) is a
  ``TYPE_ALIAS``;
- package-level ``const`` and ``var`` names are ``CONSTANT``;
- a method declaration (``func (c *Cache) Get(...)``) becomes a ``METHOD`` child of
  its receiver's type when that type is declared in the same file, and a top-level
  ``METHOD`` named ``Type.Method`` otherwise (Go spreads a type's methods over the
  files of its package).

A name is public when it is exported, i.e. starts with an upper-case letter. Doc
comments follow Go's rules: the run of ``//`` (or ``/* */``) comment lines directly
above a declaration, with no blank line in between; the package comment is the one
directly above the ``package`` clause. ``//go:`` directives are not documentation.
A field or spec with no doc comment above it uses its trailing line comment.
"""

from __future__ import annotations

import re
from dataclasses import replace

from tree_sitter import Node

from code_to_docs.models import Language, Parameter, Symbol, SymbolKind
from code_to_docs.parsing.base import (
    LanguageParser,
    SourceContext,
    clean_docstring,
    collapse_whitespace,
    line_range,
    package_name,
    truncate_value,
)

_MAX_TYPE_SIGNATURE_LINES = 40
_DIRECTIVE = re.compile(r"^//(go:\S|line |extern |export |\+build\b)")
_PARAMETER_NODES = frozenset({"parameter_declaration", "variadic_parameter_declaration"})


def is_exported(name: str) -> bool:
    """Go's export rule: the identifier starts with an upper-case letter."""
    return bool(name) and name[0].isupper()


class GoParser(LanguageParser):
    def __init__(self) -> None:
        super().__init__(Language.GO)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        symbols: list[Symbol] = []
        methods: list[tuple[str, Symbol]] = []
        package_doc: str | None = None
        for node in root.named_children:
            kind = node.type
            if kind == "package_clause":
                package_doc = _doc_before(node, ctx)
            elif kind == "function_declaration":
                symbols.append(_function(node, ctx))
            elif kind == "method_declaration":
                found = _method(node, ctx)
                if found is not None:
                    methods.append(found)
            elif kind == "type_declaration":
                symbols.extend(_types(node, ctx))
            elif kind in ("const_declaration", "var_declaration"):
                symbols.extend(_values(node, ctx))
        return _attach_methods(symbols, methods), package_doc

    def _package(self, root: Node, ctx: SourceContext) -> str | None:
        return package_name(root, ctx, "package_clause", ("package_identifier",))


# -- declarations -------------------------------------------------------------


def _function(node: Node, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    start, end = _lines(node)
    return Symbol(
        name=name,
        qualified_name=name,
        kind=SymbolKind.FUNCTION,
        signature=_head(node, ctx),
        start_line=start,
        end_line=end,
        parameters=_parameters(node.child_by_field_name("parameters"), ctx),
        returns=_result(node, ctx),
        docstring=_doc_before(node, ctx),
        is_public=is_exported(name),
    )


def _method(node: Node, ctx: SourceContext) -> tuple[str, Symbol] | None:
    """A method declaration and the name of its receiver's base type."""
    receiver = _receiver_type(node.child_by_field_name("receiver"), ctx)
    name = ctx.text(node.child_by_field_name("name"))
    if not receiver or not name:
        return None
    start, end = _lines(node)
    symbol = Symbol(
        name=name,
        qualified_name=f"{receiver}.{name}",
        kind=SymbolKind.METHOD,
        signature=_head(node, ctx),
        start_line=start,
        end_line=end,
        parameters=_parameters(node.child_by_field_name("parameters"), ctx),
        returns=_result(node, ctx),
        docstring=_doc_before(node, ctx),
        is_public=is_exported(name) and is_exported(receiver),
    )
    return receiver, symbol


def _types(node: Node, ctx: SourceContext) -> list[Symbol]:
    specs = [c for c in node.named_children if c.type in ("type_spec", "type_alias")]
    grouped = _is_grouped(node)
    group_doc = _single_spec_group_doc(node, specs, grouped, ctx)
    symbols = []
    for spec in specs:
        # A lone spec is documented by the comment above `type`; a spec inside
        # `type ( ... )` by the comment above itself.
        outer = spec if grouped else node
        symbols.append(_type_spec(spec, outer, ctx, group_doc))
    return symbols


def _type_spec(spec: Node, outer: Node, ctx: SourceContext, group_doc: str | None) -> Symbol:
    name = ctx.text(spec.child_by_field_name("name"))
    type_node = spec.child_by_field_name("type")
    kind = SymbolKind.TYPE_ALIAS
    signature = _capped("type " + _dedented(spec, ctx))
    children: tuple[Symbol, ...] = ()
    if spec.type == "type_spec" and type_node is not None:
        if type_node.type == "struct_type":
            kind = SymbolKind.CLASS
            signature = _type_header(spec, type_node, ctx)
            children = tuple(_fields(type_node, name, ctx))
        elif type_node.type == "interface_type":
            kind = SymbolKind.INTERFACE
            children = tuple(_interface_methods(type_node, name, ctx))
    start, end = _lines(outer)
    return Symbol(
        name=name,
        qualified_name=name,
        kind=kind,
        signature=signature,
        start_line=start,
        end_line=end,
        docstring=_doc_before(outer, ctx)
        or _trailing_comment(spec, ctx)
        or _trailing_comment(outer, ctx)
        or group_doc,
        is_public=is_exported(name),
        children=children,
    )


def _values(node: Node, ctx: SourceContext) -> list[Symbol]:
    keyword = "const" if node.type == "const_declaration" else "var"
    grouped = _is_grouped(node)
    symbols: list[Symbol] = []
    specs = [c for c in node.named_children if c.type in ("const_spec", "var_spec")]
    group_doc = _single_spec_group_doc(node, specs, grouped, ctx)
    previous_type: str | None = None
    for spec in specs:
        outer = spec if grouped else node
        names = [ctx.text(n) for n in _field_nodes(spec, "name")]
        type_text = ctx.text(spec.child_by_field_name("type")) or None
        value_list = spec.child_by_field_name("value")
        if keyword == "const":
            # A const spec with neither type nor values repeats the previous one's
            # (`Capacity` after `Expired Reason = iota` is a Reason too).
            if type_text is None and value_list is None:
                type_text = previous_type
            elif value_list is not None:
                previous_type = type_text
        values = [ctx.text(v) for v in value_list.named_children] if value_list else []
        start, end = _lines(spec if grouped else node)
        docstring = (
            _doc_before(outer, ctx)
            or _trailing_comment(spec, ctx)
            or _trailing_comment(outer, ctx)
            or group_doc
        )
        for index, name in enumerate(names):
            if name == "_":
                continue
            signature = f"{keyword} {name}"
            if type_text:
                signature += f" {type_text}"
            if len(values) == len(names):
                signature += f" = {truncate_value(values[index])}"
            symbols.append(
                Symbol(
                    name=name,
                    qualified_name=name,
                    kind=SymbolKind.CONSTANT,
                    signature=signature,
                    start_line=start,
                    end_line=end,
                    returns=type_text,
                    docstring=docstring,
                    is_public=is_exported(name),
                )
            )
    return symbols


def _fields(struct: Node, owner: str, ctx: SourceContext) -> list[Symbol]:
    body = next((c for c in struct.named_children if c.type == "field_declaration_list"), None)
    if body is None:
        return []
    fields: list[Symbol] = []
    for decl in body.named_children:
        if decl.type != "field_declaration":
            continue
        type_node = decl.child_by_field_name("type")
        type_text = ctx.text(type_node)
        tag = ctx.text(decl.child_by_field_name("tag"))
        names = [ctx.text(n) for n in _field_nodes(decl, "name")]
        embedded = not names
        if embedded:
            # `*pkg.Base` is promoted under the name `Base`.
            names = [_base_type_name(type_node, ctx)]
        start, end = _lines(decl)
        docstring = _doc_before(decl, ctx) or _trailing_comment(decl, ctx)
        for name in names:
            if not name or name == "_":
                continue
            signature = f"{name} {type_text}"
            if embedded:  # as written, `*` included
                signature = collapse_whitespace(ctx.text(decl).removesuffix(tag))
            if tag:
                signature += f" {tag}"
            fields.append(
                Symbol(
                    name=name,
                    qualified_name=f"{owner}.{name}",
                    kind=SymbolKind.ATTRIBUTE,
                    signature=signature,
                    start_line=start,
                    end_line=end,
                    returns=type_text,
                    docstring=docstring,
                    is_public=is_exported(name),
                )
            )
    return fields


def _interface_methods(iface: Node, owner: str, ctx: SourceContext) -> list[Symbol]:
    methods: list[Symbol] = []
    for elem in iface.named_children:
        if elem.type != "method_elem":
            continue  # embedded interfaces and type sets stay in the signature
        name = ctx.text(elem.child_by_field_name("name"))
        start, end = _lines(elem)
        methods.append(
            Symbol(
                name=name,
                qualified_name=f"{owner}.{name}",
                kind=SymbolKind.METHOD,
                signature=collapse_whitespace(ctx.text(elem)),
                start_line=start,
                end_line=end,
                parameters=_parameters(elem.child_by_field_name("parameters"), ctx),
                returns=_result(elem, ctx),
                docstring=_doc_before(elem, ctx) or _trailing_comment(elem, ctx),
                is_public=is_exported(name),
            )
        )
    return methods


def _attach_methods(symbols: list[Symbol], methods: list[tuple[str, Symbol]]) -> list[Symbol]:
    """Nest each method under its receiver type when the type is in this file
    (children in source order); the rest stay top-level."""
    by_type: dict[str, list[Symbol]] = {}
    orphans: list[Symbol] = []
    declared = {s.name for s in symbols if s.kind is not SymbolKind.CONSTANT}
    for receiver, method in methods:
        if receiver in declared:
            by_type.setdefault(receiver, []).append(method)
        else:
            orphans.append(method)
    out: list[Symbol] = []
    for symbol in symbols:
        extra = by_type.pop(symbol.name, None) if symbol.kind is not SymbolKind.CONSTANT else None
        if not extra:
            out.append(symbol)
            continue
        children = tuple(sorted((*symbol.children, *extra), key=lambda c: c.start_line))
        out.append(replace(symbol, children=children))
    # Keep the module in source order, so a chunk's excerpt runs top to bottom.
    return sorted([*out, *orphans], key=lambda s: s.start_line)


# -- helpers -------------------------------------------------------------------


def _head(node: Node, ctx: SourceContext) -> str:
    """Declaration text up to (not including) its body, on one line."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    return collapse_whitespace(ctx.span(node.start_byte, end))


def _type_header(spec: Node, type_node: Node, ctx: SourceContext) -> str:
    """``type Name[T any] struct``: the struct's fields are listed as attributes."""
    head = collapse_whitespace(ctx.span(spec.start_byte, type_node.start_byte))
    return f"type {head} struct"


def _dedented(node: Node, ctx: SourceContext) -> str:
    """``node``'s text with the indentation of its first line removed from the
    others (a spec inside ``type ( ... )`` is indented one level)."""
    line_start = ctx.data.rfind(b"\n", 0, node.start_byte) + 1
    indent = ctx.span(line_start, node.start_byte)
    first, *rest = ctx.text(node).split("\n")
    if indent.strip():
        return "\n".join([first, *rest])
    return "\n".join([first, *(line.removeprefix(indent) for line in rest)])


def _capped(text: str) -> str:
    lines = text.splitlines()
    if len(lines) > _MAX_TYPE_SIGNATURE_LINES:
        return "\n".join([*lines[:_MAX_TYPE_SIGNATURE_LINES], "\t// …"])
    return text


def _single_spec_group_doc(
    decl: Node, specs: list[Node], grouped: bool, ctx: SourceContext
) -> str | None:
    """The comment above ``const ( ... )`` documents its spec when it holds only one
    (a group's comment otherwise describes the group, not each name)."""
    return _doc_before(decl, ctx) if grouped and len(specs) == 1 else None


def _is_grouped(decl: Node) -> bool:
    """``const ( ... )``/``type ( ... )`` rather than a single spec."""
    return any(not c.is_named and c.type == "(" for c in decl.children)


def _field_nodes(node: Node, field: str) -> list[Node]:
    return [
        child
        for index, child in enumerate(node.children)
        if child.is_named and node.field_name_for_child(index) == field
    ]


def _parameters(params: Node | None, ctx: SourceContext) -> tuple[Parameter, ...]:
    """Named parameters only: Go allows unnamed ones (``func(int, string)``), which
    have nothing to describe beyond the signature."""
    if params is None:
        return ()
    out: list[Parameter] = []
    for decl in params.named_children:
        if decl.type not in _PARAMETER_NODES:
            continue
        type_text = ctx.text(decl.child_by_field_name("type")) or None
        if decl.type == "variadic_parameter_declaration" and type_text:
            type_text = f"...{type_text}"
        for name_node in _field_nodes(decl, "name"):
            name = ctx.text(name_node)
            if name and name != "_":
                out.append(Parameter(name, type_text))
    return tuple(out)


def _result(node: Node, ctx: SourceContext) -> str | None:
    result = node.child_by_field_name("result")
    return collapse_whitespace(ctx.text(result)) if result is not None else None


def _receiver_type(receiver: Node | None, ctx: SourceContext) -> str:
    if receiver is None:
        return ""
    decl = next((c for c in receiver.named_children if c.type == "parameter_declaration"), None)
    if decl is None:
        return ""
    return _base_type_name(decl.child_by_field_name("type"), ctx)


def _base_type_name(node: Node | None, ctx: SourceContext) -> str:
    """``*pkg.Cache[K, V]`` -> ``Cache``."""
    while node is not None:
        if node.type in ("type_identifier", "identifier"):
            return ctx.text(node)
        if node.type == "pointer_type":
            node = node.named_children[0] if node.named_children else None
        elif node.type == "generic_type":
            node = node.child_by_field_name("type")
        elif node.type == "qualified_type":
            node = node.child_by_field_name("name")
        elif node.type == "parenthesized_type":
            node = node.named_children[0] if node.named_children else None
        else:
            return ""
    return ""


def _doc_before(node: Node, ctx: SourceContext) -> str | None:
    """The comment group directly above ``node`` (no blank line between), minus
    directives; ``None`` when there is none."""
    group = _comment_group(node)
    if not group:
        return None
    return _comment_text([ctx.text(c) for c in group])


def _lines(node: Node) -> tuple[int, int]:
    """1-based line range of ``node`` including its doc comment, so that source
    links and chunk excerpts carry the comment with the declaration."""
    start, end = line_range(node)
    group = _comment_group(node)
    return (group[0].start_point[0] + 1 if group else start), end


def _comment_group(node: Node) -> list[Node]:
    """The comments directly above ``node``, top to bottom; a trailing comment of
    the line before is not part of it."""
    group: list[Node] = []
    expected = node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and prev.type == "comment" and prev.end_point[0] == expected - 1:
        before = prev.prev_sibling
        if (
            before is not None
            and before.type != "comment"
            and (before.end_point[0] == prev.start_point[0])
        ):
            break  # `x := 1 // note` belongs to the line it ends
        group.append(prev)
        expected = prev.start_point[0]
        prev = before
    return group[::-1]


def _trailing_comment(node: Node, ctx: SourceContext) -> str | None:
    """A ``// comment`` on the same line, right after ``node``."""
    nxt = node.next_sibling
    if nxt is not None and nxt.type == "comment" and nxt.start_point[0] == node.end_point[0]:
        return _comment_text([ctx.text(nxt)])
    return None


def _comment_text(comments: list[str]) -> str | None:
    lines: list[str] = []
    for raw in comments:
        if raw.startswith("/*"):
            body = raw[2:-2] if raw.endswith("*/") else raw[2:]
            lines.extend(body.splitlines())
            continue
        if _DIRECTIVE.match(raw):
            continue
        text = raw[2:]
        lines.append(text[1:] if text.startswith(" ") else text)
    return clean_docstring("\n".join(lines))


__all__ = ["GoParser", "is_exported"]
