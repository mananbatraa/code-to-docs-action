"""Python extraction with tree-sitter-python.

tree-sitter is used rather than the stdlib :mod:`ast` so that every language goes
through the same error-tolerant machinery: a file with a syntax error still yields
the symbols tree-sitter could recover, instead of failing outright.
"""

from __future__ import annotations

import ast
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
)

_STRING_RE = re.compile(r"^[rRbBuU]*(\"\"\"|'''|\"|')(.*)\1$", re.DOTALL)
_RECEIVERS = frozenset({"self", "cls", "mcs", "metacls"})


class PythonParser(LanguageParser):
    def __init__(self) -> None:
        super().__init__(Language.PYTHON)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        exported = _dunder_all(root, ctx)
        symbols: list[Symbol] = []
        for node in root.named_children:
            symbol = self._definition(node, ctx, parent=None)
            if symbol is None:
                continue
            if exported is not None:
                symbol = _with_public(symbol, symbol.name in exported)
            symbols.append(symbol)
        return symbols, _block_docstring(root, ctx)

    def _definition(self, node: Node, ctx: SourceContext, parent: str | None) -> Symbol | None:
        decorators: tuple[str, ...] = ()
        outer = node
        if node.type == "decorated_definition":
            decorators = tuple(
                ctx.text(d).removeprefix("@").strip()
                for d in node.named_children
                if d.type == "decorator"
            )
            definition = node.child_by_field_name("definition")
            if definition is None:
                return None
            node = definition
        if node.type == "function_definition":
            return self._function(node, outer, ctx, parent, decorators)
        if node.type == "class_definition":
            return self._class(node, outer, ctx, parent, decorators)
        return None

    def _function(
        self,
        node: Node,
        outer: Node,
        ctx: SourceContext,
        parent: str | None,
        decorators: tuple[str, ...],
    ) -> Symbol:
        name = ctx.text(node.child_by_field_name("name"))
        params_node = node.child_by_field_name("parameters")
        return_node = node.child_by_field_name("return_type")
        is_async = any(child.type == "async" for child in node.children)
        params_text = collapse_whitespace(ctx.text(params_node)) or "()"
        returns = collapse_whitespace(ctx.text(return_node)) or None

        signature = f"{'async ' if is_async else ''}def {name}{params_text}"
        if returns:
            signature += f" -> {returns}"

        parameters = _parameters(params_node, ctx)
        is_bound = parent is not None and "staticmethod" not in decorators
        if is_bound and parameters and parameters[0].name in _RECEIVERS:
            parameters = parameters[1:]

        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=f"{parent}.{name}" if parent else name,
            kind=SymbolKind.METHOD if parent else SymbolKind.FUNCTION,
            signature=signature,
            start_line=start,
            end_line=end,
            parameters=tuple(parameters),
            returns=returns,
            docstring=_block_docstring(node.child_by_field_name("body"), ctx),
            decorators=decorators,
            is_async=is_async,
            is_public=_is_public_name(name),
        )

    def _class(
        self,
        node: Node,
        outer: Node,
        ctx: SourceContext,
        parent: str | None,
        decorators: tuple[str, ...],
    ) -> Symbol:
        name = ctx.text(node.child_by_field_name("name"))
        qualified = f"{parent}.{name}" if parent else name
        bases = collapse_whitespace(ctx.text(node.child_by_field_name("superclasses")))
        type_params = collapse_whitespace(ctx.text(node.child_by_field_name("type_parameters")))
        body = node.child_by_field_name("body")

        children: list[Symbol] = []
        if body is not None:
            for child in body.named_children:
                member = self._definition(child, ctx, parent=qualified)
                if member is not None:
                    children.append(member)

        start, end = line_range(outer)
        return Symbol(
            name=name,
            qualified_name=qualified,
            kind=SymbolKind.CLASS,
            signature=f"class {name}{type_params}{bases}",
            start_line=start,
            end_line=end,
            docstring=_block_docstring(body, ctx),
            decorators=decorators,
            is_public=_is_public_name(name),
            children=tuple(children),
        )


def _parameters(node: Node | None, ctx: SourceContext) -> list[Parameter]:
    if node is None:
        return []
    params: list[Parameter] = []
    for child in node.named_children:
        kind = child.type
        if kind in ("identifier", "list_splat_pattern", "dictionary_splat_pattern"):
            params.append(Parameter(name=ctx.text(child)))
        elif kind == "typed_parameter":
            target = child.named_children[0] if child.named_children else None
            params.append(
                Parameter(
                    name=ctx.text(target),
                    annotation=_opt(ctx, child.child_by_field_name("type")),
                )
            )
        elif kind in ("default_parameter", "typed_default_parameter"):
            params.append(
                Parameter(
                    name=ctx.text(child.child_by_field_name("name")),
                    annotation=_opt(ctx, child.child_by_field_name("type")),
                    default=_opt(ctx, child.child_by_field_name("value")),
                )
            )
        # keyword_separator (*) and positional_separator (/) are syntax, not parameters.
    return params


def _opt(ctx: SourceContext, node: Node | None) -> str | None:
    return collapse_whitespace(ctx.text(node)) or None


def _block_docstring(block: Node | None, ctx: SourceContext) -> str | None:
    """Docstring of a module or ``block`` body: its first statement, if a string."""
    if block is None:
        return None
    for child in block.named_children:
        if child.type == "comment":
            continue
        if child.type != "expression_statement" or child.named_child_count != 1:
            return None
        literal = child.named_children[0]
        if literal.type != "string":
            return None
        return _string_value(ctx.text(literal))
    return None


def _string_value(text: str) -> str | None:
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        match = _STRING_RE.match(text)
        value = match.group(2) if match else None
    if not isinstance(value, str):
        return None
    return clean_docstring(value)


def _dunder_all(root: Node, ctx: SourceContext) -> frozenset[str] | None:
    """Names listed in a literal module-level ``__all__``, if there is one."""
    for stmt in root.named_children:
        if stmt.type != "expression_statement" or not stmt.named_children:
            continue
        assign = stmt.named_children[0]
        if assign.type != "assignment":
            continue
        if ctx.text(assign.child_by_field_name("left")) != "__all__":
            continue
        right = assign.child_by_field_name("right")
        if right is None or right.type not in ("list", "tuple"):
            return None
        names = {
            value
            for item in right.named_children
            if item.type == "string" and (value := _string_value(ctx.text(item)))
        }
        return frozenset(names)
    return None


def _is_public_name(name: str) -> bool:
    if name.startswith("__") and name.endswith("__"):
        return True
    return not name.startswith("_")


def _with_public(symbol: Symbol, public: bool) -> Symbol:
    return symbol if symbol.is_public == public else replace(symbol, is_public=public)
