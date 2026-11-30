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
    truncate_value,
)

_STRING_RE = re.compile(r"^[rRbBuU]*(\"\"\"|'''|\"|')(.*)\1$", re.DOTALL)
_RECEIVERS = frozenset({"self", "cls", "mcs", "metacls"})
_CONSTANT_NAME = re.compile(r"^_*[A-Z][A-Z0-9_]*$")
_TYPE_ALIAS_ANNOTATIONS = frozenset(
    {"TypeAlias", "typing.TypeAlias", "typing_extensions.TypeAlias"}
)
# Assignments that declare typing machinery rather than a documentable value.
_TYPING_FACTORIES = frozenset({"TypeVar", "ParamSpec", "TypeVarTuple"})


class PythonParser(LanguageParser):
    def __init__(self) -> None:
        super().__init__(Language.PYTHON)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        exported = _dunder_all(root, ctx)
        symbols: list[Symbol] = []
        for node in root.named_children:
            symbol = self._definition(node, ctx, parent=None) or _module_value(node, ctx, exported)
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
        init: Node | None = None
        if body is not None:
            for child in body.named_children:
                member = self._definition(child, ctx, parent=qualified) or _class_attribute(
                    child, ctx, parent=qualified
                )
                if member is not None:
                    children.append(member)
                    if member.name == "__init__" and member.kind is SymbolKind.METHOD:
                        init = _function_node(child)
        if init is not None:
            declared = {c.name for c in children}
            children += _instance_attributes(init, ctx, qualified, declared)
            # Source order, so an attribute follows the ``__init__`` that sets it.
            children.sort(key=lambda c: c.start_line)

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


def _module_value(node: Node, ctx: SourceContext, exported: frozenset[str] | None) -> Symbol | None:
    """A module-level constant or type alias.

    Plain lower-case assignments (``log = logging.getLogger()``) are implementation
    detail, so a value is documented only when it looks like part of the API: an
    UPPER_CASE name, a type annotation, an explicit ``TypeAlias``/``type`` alias, or
    a listing in ``__all__``.
    """
    if node.type == "type_alias_statement":
        names = [c for c in node.named_children if c.type == "type"]
        name = collapse_whitespace(ctx.text(names[0])) if names else ""
        start, end = line_range(node)
        return Symbol(
            name=name,
            qualified_name=name,
            kind=SymbolKind.TYPE_ALIAS,
            signature=collapse_whitespace(ctx.text(node)),
            start_line=start,
            end_line=end,
            docstring=_value_docstring(node, ctx),
            is_public=_is_public_name(name),
        )
    parts = _assignment_parts(node, ctx)
    if parts is None:
        return None
    name, annotation, value = parts
    is_alias = annotation in _TYPE_ALIAS_ANNOTATIONS
    listed = exported is not None and name in exported
    if not (is_alias or listed or annotation or _CONSTANT_NAME.match(name)):
        return None
    kind = SymbolKind.TYPE_ALIAS if is_alias else SymbolKind.CONSTANT
    return _value_symbol(
        node, ctx, name=name, qualified=name, kind=kind, annotation=annotation, value=value
    )


def _class_attribute(node: Node, ctx: SourceContext, parent: str) -> Symbol | None:
    """A field declared in a class body: dataclass/pydantic fields, enum members,
    class constants. Instance attributes set in ``__init__`` are found by
    :func:`_instance_attributes`."""
    parts = _assignment_parts(node, ctx)
    if parts is None:
        return None
    name, annotation, value = parts
    return _value_symbol(
        node,
        ctx,
        name=name,
        qualified=f"{parent}.{name}",
        kind=SymbolKind.ATTRIBUTE,
        annotation=annotation,
        value=value,
    )


# Statements whose blocks still run as part of ``__init__``; nested functions,
# classes and lambdas are not descended into.
_INIT_BLOCKS = frozenset(
    {
        "if_statement",
        "elif_clause",
        "else_clause",
        "try_statement",
        "except_clause",
        "finally_clause",
        "with_statement",
        "for_statement",
        "while_statement",
        "match_statement",
        "case_clause",
        "block",
    }
)


def _function_node(node: Node) -> Node | None:
    """The ``function_definition`` of ``node``, looking through decorators."""
    if node.type == "decorated_definition":
        return node.child_by_field_name("definition")
    return node if node.type == "function_definition" else None


def _instance_attributes(
    init: Node, ctx: SourceContext, parent: str, declared: set[str]
) -> list[Symbol]:
    """Attributes ``__init__`` assigns on its receiver (``self.x = ...``).

    The first assignment of each name wins, names already declared in the class
    body are left to that declaration, and only plain ``receiver.name`` targets
    count (not ``self.a.b`` or ``other.x``).
    """
    params = init.child_by_field_name("parameters")
    receiver = next(
        (ctx.text(p) for p in (params.named_children if params else []) if p.type == "identifier"),
        None,
    )
    body = init.child_by_field_name("body")
    if receiver is None or body is None:
        return []

    found: list[Symbol] = []
    seen = set(declared)

    def visit(block: Node) -> None:
        for stmt in block.named_children:
            if stmt.type in _INIT_BLOCKS:
                visit(stmt)
                continue
            symbol = _instance_attribute(stmt, ctx, parent, receiver)
            if symbol is not None and symbol.name not in seen:
                seen.add(symbol.name)
                found.append(symbol)

    visit(body)
    return found


def _instance_attribute(
    node: Node, ctx: SourceContext, parent: str, receiver: str
) -> Symbol | None:
    if node.type != "expression_statement" or node.named_child_count != 1:
        return None
    assign = node.named_children[0]
    if assign.type != "assignment":
        return None
    left = assign.child_by_field_name("left")
    if left is None or left.type != "attribute":
        return None
    obj = left.child_by_field_name("object")
    attr = left.child_by_field_name("attribute")
    if obj is None or attr is None or obj.type != "identifier" or ctx.text(obj) != receiver:
        return None
    name = ctx.text(attr)
    if name.startswith("__") and name.endswith("__"):
        return None
    right = assign.child_by_field_name("right")
    if right is not None and right.type in ("assignment", "augmented_assignment"):
        return None  # chained `self.a = self.b = 1`
    # `self.retries = retries` restates a parameter; only show informative values.
    value = None if right is None or right.type == "identifier" else ctx.text(right)
    return _value_symbol(
        node,
        ctx,
        name=name,
        qualified=f"{parent}.{name}",
        kind=SymbolKind.ATTRIBUTE,
        annotation=_opt(ctx, assign.child_by_field_name("type")),
        value=value,
    )


def _assignment_parts(node: Node, ctx: SourceContext) -> tuple[str, str | None, str | None] | None:
    """``(name, annotation, value)`` of a single-target assignment statement."""
    if node.type != "expression_statement" or node.named_child_count != 1:
        return None
    assign = node.named_children[0]
    if assign.type != "assignment":
        return None
    left = assign.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return None  # tuple unpacking, attribute or subscript targets
    name = ctx.text(left)
    if name.startswith("__") and name.endswith("__"):
        return None  # __all__, __slots__, __version__ ...
    right = assign.child_by_field_name("right")
    if right is not None and right.type in ("assignment", "augmented_assignment"):
        return None  # chained `a = b = 1`
    if right is not None and right.type == "call":
        callee = ctx.text(right.child_by_field_name("function")).rsplit(".", 1)[-1]
        if callee in _TYPING_FACTORIES:
            return None
    return name, _opt(ctx, assign.child_by_field_name("type")), _opt(ctx, right)


def _value_symbol(
    node: Node,
    ctx: SourceContext,
    *,
    name: str,
    qualified: str,
    kind: SymbolKind,
    annotation: str | None,
    value: str | None,
) -> Symbol:
    signature = name
    if annotation:
        signature += f": {annotation}"
    if value is not None:
        signature += f" = {truncate_value(value)}"
    start, end = line_range(node)
    return Symbol(
        name=name,
        qualified_name=qualified,
        kind=kind,
        signature=signature,
        start_line=start,
        end_line=end,
        returns=annotation,
        docstring=_value_docstring(node, ctx),
        is_public=_is_public_name(name),
    )


def _value_docstring(node: Node, ctx: SourceContext) -> str | None:
    """Docs for an assignment: a string literal right after it (PEP 257 "attribute
    docstring"), or ``#:`` comment lines right above it (Sphinx autodoc style)."""
    nxt = node.next_named_sibling
    if (
        nxt is not None
        and nxt.type == "expression_statement"
        and nxt.named_child_count == 1
        and nxt.named_children[0].type == "string"
        and nxt.start_point[0] - node.end_point[0] <= 1
    ):
        return _string_value(ctx.text(nxt.named_children[0]))
    lines: list[str] = []
    prev = node.prev_named_sibling
    row = node.start_point[0]
    while prev is not None and prev.type == "comment" and prev.end_point[0] == row - 1:
        text = ctx.text(prev)
        if not text.startswith("#:"):
            break
        lines.append(text.removeprefix("#:").strip())
        row = prev.start_point[0]
        prev = prev.prev_named_sibling
    return clean_docstring("\n".join(reversed(lines))) if lines else None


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
