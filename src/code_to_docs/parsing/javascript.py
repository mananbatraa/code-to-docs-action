"""JavaScript / TypeScript / TSX extraction with tree-sitter.

The three grammars share node names for everything documented here, so one parser
class handles all of them. TypeScript-only nodes (interfaces, type aliases, enums,
optional parameters) simply never appear in JavaScript trees.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from tree_sitter import Node

from code_to_docs.models import Language, Parameter, Symbol, SymbolKind
from code_to_docs.parsing.base import (
    LanguageParser,
    SourceContext,
    clean_docstring,
    collapse_whitespace,
    line_range,
)

_FUNCTION_DECLS = frozenset({"function_declaration", "generator_function_declaration"})
_CLASS_DECLS = frozenset({"class_declaration", "abstract_class_declaration"})
_FUNCTION_VALUES = frozenset(
    {"arrow_function", "function_expression", "function", "generator_function"}
)
_CLASS_VALUES = frozenset({"class"})
_METHOD_NODES = frozenset({"method_definition", "method_signature", "abstract_method_signature"})
_TYPE_DECLS: dict[str, SymbolKind] = {
    "interface_declaration": SymbolKind.INTERFACE,
    "type_alias_declaration": SymbolKind.TYPE_ALIAS,
    "enum_declaration": SymbolKind.ENUM,
}
_MAX_TYPE_SIGNATURE_LINES = 40
_FILE_TAG = re.compile(r"@(file|fileoverview|overview|module)\b")


@dataclass(frozen=True, slots=True)
class _Found:
    symbol: Symbol
    exported: bool


class JavaScriptParser(LanguageParser):
    def __init__(self, language: Language = Language.JAVASCRIPT) -> None:
        if language is Language.PYTHON:
            raise ValueError("JavaScriptParser handles JavaScript/TypeScript only")
        super().__init__(language)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        found: list[_Found] = []
        clause_exports: set[str] = set()
        has_exports = False

        for node in root.named_children:
            if node.type == "export_statement":
                has_exports = True
                clause_exports.update(_export_clause_names(node, ctx))
                found.extend(_Found(sym, exported=True) for sym in self._exported(node, ctx))
            else:
                found.extend(
                    _Found(sym, exported=False)
                    for sym in self._declaration(node, outer=node, ctx=ctx)
                )

        symbols: list[Symbol] = []
        for item in found:
            # Scripts without any export statement document every top-level
            # declaration; modules document only what they export.
            public = item.exported or item.symbol.name in clause_exports or not has_exports
            sym = item.symbol
            symbols.append(sym if sym.is_public == public else replace(sym, is_public=public))
        return symbols, _module_doc(root, ctx)

    # -- top level -----------------------------------------------------------

    def _exported(self, node: Node, ctx: SourceContext) -> list[Symbol]:
        declaration = node.child_by_field_name("declaration")
        if declaration is not None:
            return self._declaration(declaration, outer=node, ctx=ctx)
        value = node.child_by_field_name("value")
        if value is not None and value.type in _FUNCTION_VALUES | _CLASS_VALUES:
            name = ctx.text(value.child_by_field_name("name")) or "default"
            return [self._from_value(name, value, outer=node, ctx=ctx, prefix="export default ")]
        return []

    def _declaration(self, node: Node, outer: Node, ctx: SourceContext) -> list[Symbol]:
        kind = node.type
        if kind in _FUNCTION_DECLS or kind == "function_signature":
            return [self._function(node, outer, ctx)]
        if kind in _CLASS_DECLS:
            return [self._class(node, outer, ctx)]
        if kind in _TYPE_DECLS:
            return [self._type_decl(node, outer, ctx, _TYPE_DECLS[kind])]
        if kind in ("lexical_declaration", "variable_declaration"):
            symbols = []
            for declarator in node.named_children:
                if declarator.type != "variable_declarator":
                    continue
                value = declarator.child_by_field_name("value")
                if value is None or value.type not in _FUNCTION_VALUES | _CLASS_VALUES:
                    continue
                name = ctx.text(declarator.child_by_field_name("name"))
                symbols.append(self._from_value(name, value, outer=outer, ctx=ctx))
            return symbols
        if kind == "ambient_declaration":  # `declare function f(): void;`
            inner = node.named_children[0] if node.named_children else None
            return self._declaration(inner, outer, ctx) if inner is not None else []
        return []

    def _from_value(
        self, name: str, value: Node, outer: Node, ctx: SourceContext, prefix: str = ""
    ) -> Symbol:
        if value.type in _CLASS_VALUES:
            return self._class(value, outer, ctx, name=name)
        params = value.child_by_field_name("parameters")
        if params is None:  # `x => x` has a bare identifier parameter
            params = value.child_by_field_name("parameter")
        returns = _type_text(ctx, value.child_by_field_name("return_type"))
        is_async = _has_token(value, "async")
        params_text = _params_text(ctx, params)
        if prefix and value.type != "arrow_function":
            # `export default function (a) {}`: show the declaration as written.
            signature = prefix + _head(value, ctx)
        else:
            signature = f"{prefix}{'async ' if is_async else ''}{name}{params_text}"
            if returns:
                signature += f": {returns}"
        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=name,
            kind=SymbolKind.FUNCTION,
            signature=signature,
            start_line=start,
            end_line=end,
            parameters=tuple(_parameters(params, ctx)),
            returns=returns,
            docstring=_jsdoc_before(outer, ctx),
            is_async=is_async,
        )

    def _function(self, node: Node, outer: Node, ctx: SourceContext) -> Symbol:
        name = ctx.text(node.child_by_field_name("name"))
        params = node.child_by_field_name("parameters")
        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=name,
            kind=SymbolKind.FUNCTION,
            signature=_head(node, ctx),
            start_line=start,
            end_line=end,
            parameters=tuple(_parameters(params, ctx)),
            returns=_type_text(ctx, node.child_by_field_name("return_type")),
            docstring=_jsdoc_before(outer, ctx),
            is_async=_has_token(node, "async"),
        )

    def _class(self, node: Node, outer: Node, ctx: SourceContext, name: str = "") -> Symbol:
        name = ctx.text(node.child_by_field_name("name")) or name
        body = node.child_by_field_name("body")
        children: list[Symbol] = []
        if body is not None:
            for member in body.named_children:
                if member.type in _METHOD_NODES:
                    children.append(self._method(member, ctx, parent=name))
        signature = _head(node, ctx)
        if node.type in _CLASS_VALUES and not signature.startswith("class " + name):
            signature = f"class {name}" + signature.removeprefix("class")
        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=name,
            kind=SymbolKind.CLASS,
            signature=signature,
            start_line=start,
            end_line=end,
            docstring=_jsdoc_before(outer, ctx),
            decorators=_decorators(outer, ctx) + _decorators(node, ctx)
            if outer is not node
            else _decorators(node, ctx),
            children=tuple(children),
        )

    def _method(self, node: Node, ctx: SourceContext, parent: str) -> Symbol:
        name_node = node.child_by_field_name("name")
        name = ctx.text(name_node)
        accessibility = next(
            (ctx.text(c) for c in node.named_children if c.type == "accessibility_modifier"),
            "public",
        )
        is_public = accessibility == "public" and not name.startswith("#")
        start, end = line_range(node)
        return Symbol(
            name=name,
            qualified_name=f"{parent}.{name}",
            kind=SymbolKind.METHOD,
            signature=_head(node, ctx),
            start_line=start,
            end_line=end,
            parameters=tuple(_parameters(node.child_by_field_name("parameters"), ctx)),
            returns=_type_text(ctx, node.child_by_field_name("return_type")),
            docstring=_jsdoc_before(node, ctx),
            decorators=_decorators(node, ctx),
            is_async=_has_token(node, "async"),
            is_public=is_public,
        )

    def _type_decl(self, node: Node, outer: Node, ctx: SourceContext, kind: SymbolKind) -> Symbol:
        name = ctx.text(node.child_by_field_name("name"))
        text = ctx.text(node)
        lines = text.splitlines()
        if len(lines) > _MAX_TYPE_SIGNATURE_LINES:
            text = "\n".join([*lines[:_MAX_TYPE_SIGNATURE_LINES], "  // …"])
        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=name,
            kind=kind,
            signature=text,
            start_line=start,
            end_line=end,
            docstring=_jsdoc_before(outer, ctx),
        )


# -- helpers ---------------------------------------------------------------


def _head(node: Node, ctx: SourceContext) -> str:
    """Declaration text up to (not including) its body, on one line."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    start = node.start_byte
    # Decorators are part of the node in the TS grammar; keep them out of the signature.
    for child in node.children:
        if child.type == "decorator":
            start = max(start, child.end_byte)
    text = collapse_whitespace(ctx.span(start, end))
    return text.rstrip(";").rstrip()


def _decorators(node: Node, ctx: SourceContext) -> tuple[str, ...]:
    return tuple(
        ctx.text(c).removeprefix("@").strip() for c in node.children if c.type == "decorator"
    )


def _has_token(node: Node, token: str) -> bool:
    return any(child.type == token for child in node.children)


def _type_text(ctx: SourceContext, node: Node | None) -> str | None:
    """Text of a ``type_annotation`` without its leading colon."""
    text = collapse_whitespace(ctx.text(node))
    text = text.removeprefix(":").strip()
    return text or None


def _params_text(ctx: SourceContext, node: Node | None) -> str:
    if node is None:
        return "()"
    text = collapse_whitespace(ctx.text(node))
    return text if node.type == "formal_parameters" else f"({text})"


def _parameters(node: Node | None, ctx: SourceContext) -> list[Parameter]:
    if node is None:
        return []
    if node.type == "identifier":
        return [Parameter(name=ctx.text(node))]
    params: list[Parameter] = []
    for child in node.named_children:
        kind = child.type
        if kind in ("required_parameter", "optional_parameter"):
            name = collapse_whitespace(ctx.text(child.child_by_field_name("pattern")))
            if kind == "optional_parameter":
                name += "?"
            params.append(
                Parameter(
                    name=name,
                    annotation=_type_text(ctx, child.child_by_field_name("type")),
                    default=collapse_whitespace(ctx.text(child.child_by_field_name("value")))
                    or None,
                )
            )
        elif kind == "assignment_pattern":
            params.append(
                Parameter(
                    name=collapse_whitespace(ctx.text(child.child_by_field_name("left"))),
                    default=collapse_whitespace(ctx.text(child.child_by_field_name("right"))),
                )
            )
        elif kind in ("identifier", "rest_pattern", "object_pattern", "array_pattern"):
            params.append(Parameter(name=collapse_whitespace(ctx.text(child))))
    return params


def _export_clause_names(node: Node, ctx: SourceContext) -> set[str]:
    """Local names exported by ``export { a, b as c }`` (without ``from``)."""
    if node.child_by_field_name("source") is not None:
        return set()
    names: set[str] = set()
    for child in node.named_children:
        if child.type != "export_clause":
            continue
        for spec in child.named_children:
            if spec.type == "export_specifier":
                names.add(ctx.text(spec.child_by_field_name("name")))
    return names


def _is_jsdoc(ctx: SourceContext, node: Node | None) -> bool:
    return node is not None and node.type == "comment" and ctx.text(node).startswith("/**")


def _jsdoc_text(raw: str) -> str | None:
    body = raw.removeprefix("/**").removesuffix("*/")
    lines = [re.sub(r"^\s*\* ?", "", line) for line in body.splitlines()]
    return clean_docstring("\n".join(lines))


def _jsdoc_before(node: Node, ctx: SourceContext) -> str | None:
    """The ``/** ... */`` comment directly above ``node``, if any."""
    prev = node.prev_sibling
    if not _is_jsdoc(ctx, prev) or prev is None:
        return None
    if node.start_point[0] - prev.end_point[0] > 1:
        return None  # separated by a blank line: not attached
    return _jsdoc_text(ctx.text(prev))


def _module_doc(root: Node, ctx: SourceContext) -> str | None:
    """A leading JSDoc block that documents the file rather than the next declaration."""
    first = root.named_children[0] if root.named_children else None
    if first is None or not _is_jsdoc(ctx, first):
        return None
    raw = ctx.text(first)
    nxt = first.next_named_sibling
    detached = nxt is None or nxt.start_point[0] - first.end_point[0] > 1
    if _FILE_TAG.search(raw) or detached:
        text = _jsdoc_text(raw)
        if text is None:
            return None
        text = re.sub(r"^@(?:file|fileoverview|overview|module)\b\s*", "", text, flags=re.M)
        return text.strip() or None
    return None
