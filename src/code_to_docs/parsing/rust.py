"""Rust extraction with tree-sitter-rust.

The mapping follows what rustdoc shows for a crate:

- a ``struct`` (or ``union``) is a ``CLASS``; the named fields of a braced struct are
  ``ATTRIBUTE`` children (a tuple or unit struct shows its fields in the signature);
- an ``enum`` is an ``ENUM`` whose variants are ``ATTRIBUTE`` children;
- a ``trait`` is an ``INTERFACE`` whose methods are ``METHOD`` children and whose
  associated types and constants are ``ATTRIBUTE`` children;
- ``type`` aliases are ``TYPE_ALIAS``; ``const`` and ``static`` items are ``CONSTANT``;
- free ``fn`` items are ``FUNCTION``; ``macro_rules!`` macros are ``FUNCTION`` named
  ``name!``;
- the methods and associated constants of an inherent ``impl Type { ... }`` block
  nest under ``Type`` when it is declared in the same module of the file, and are
  top-level ``Type::method`` otherwise. Methods of a trait impl
  (``impl Display for Type``) are documented on the trait, so they are skipped;
- the items of an inline ``mod name { ... }`` are qualified as ``name::Item``; a
  ``#[cfg(test)]`` module is skipped.

Visibility: an item is public when it is declared plain ``pub`` (``pub(crate)`` and
``pub(super)`` are not part of the crate's public API) and every module around it is
public too; trait items and enum variants share their parent's visibility. A
``macro_rules!`` macro is public when it is ``#[macro_export]``.

Docs are the outer doc comments (``///`` and ``/** */``) above an item, which may be
separated from it by attributes and ordinary comments; the module docstring is the
inner doc comments (``//!`` and ``/*! */``) at the top of the file. Attributes other
than lint levels and ``#[doc]`` are kept as the symbol's decorators.

Besides the symbols, a file yields its :class:`~code_to_docs.models.Scope`: which
modules it declares (inline or in other files) and what its ``use`` declarations name.
:mod:`code_to_docs.crates` joins the scopes of a crate's files.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, replace

from tree_sitter import Node

from code_to_docs.models import Import, Language, Parameter, Scope, Symbol, SymbolKind
from code_to_docs.parsing.base import (
    LanguageParser,
    SourceContext,
    collapse_whitespace,
    line_range,
    truncate_value,
)

SEPARATOR = "::"
_MAX_TYPE_SIGNATURE_LINES = 40
_COMMENTS = frozenset({"line_comment", "block_comment"})
_HIDDEN = "doc(hidden)"
_SKIPPED_ATTRIBUTES = frozenset({"doc", "allow", "warn", "deny", "forbid", "expect"})


def is_public(node: Node) -> bool:
    """Plain ``pub``: restricted visibility (``pub(crate)``, ``pub(in path)``) is
    not part of a crate's public API."""
    modifier = next((c for c in node.named_children if c.type == "visibility_modifier"), None)
    return modifier is not None and modifier.named_child_count == 0 and modifier.text == b"pub"


@dataclass(frozen=True, slots=True)
class _Scope:
    """Where a declaration list sits: its path prefix and whether it is reachable
    from outside the crate."""

    prefix: str = ""
    public: bool = True

    def qualify(self, name: str) -> str:
        return f"{self.prefix}{name}"


@dataclass(frozen=True, slots=True)
class _Leading:
    """What sits above an item: its doc comment, attributes and first line."""

    docstring: str | None
    decorators: tuple[str, ...]
    start_line: int
    attribute_names: frozenset[str]

    @property
    def is_hidden(self) -> bool:
        return _HIDDEN in self.attribute_names


class RustParser(LanguageParser):
    def __init__(self) -> None:
        super().__init__(Language.RUST)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        return _scope_symbols(root, _Scope(), ctx), _inner_doc(root, ctx)

    def _scope(self, root: Node, ctx: SourceContext) -> Scope:
        return _declared_scope(root, _Scope(), ctx)


# -- scopes --------------------------------------------------------------------


def _scope_symbols(
    body: Node, scope: _Scope, ctx: SourceContext, *, inline_modules: bool = True
) -> list[Symbol]:
    symbols: list[Symbol] = []
    methods: list[tuple[str, Symbol]] = []
    for node in body.named_children:
        kind = node.type
        if kind == "function_item":
            symbols.append(_function(node, scope, ctx))
        elif kind in ("struct_item", "union_item"):
            symbols.append(_struct(node, scope, ctx))
        elif kind == "enum_item":
            symbols.append(_enum(node, scope, ctx))
        elif kind == "trait_item":
            symbols.append(_trait(node, scope, ctx))
        elif kind == "type_item":
            symbols.append(_type_alias(node, scope, ctx))
        elif kind in ("const_item", "static_item"):
            symbols.append(_value(node, scope, ctx, kind=SymbolKind.CONSTANT, public=None))
        elif kind == "macro_definition":
            symbols.append(_macro(node, scope, ctx))
        elif kind == "impl_item":
            methods.extend(_impl_members(node, scope, ctx))
        elif kind == "mod_item" and inline_modules:
            symbols.extend(_module(node, scope, ctx))
    return _attach_members(symbols, methods)


def _module(node: Node, scope: _Scope, ctx: SourceContext) -> list[Symbol]:
    body = node.child_by_field_name("body")
    if body is None:
        return []  # `mod name;` lives in another file, documented on its own
    if _is_test(_leading(node, ctx)):
        return []
    name = ctx.text(node.child_by_field_name("name"))
    inner = _Scope(f"{scope.prefix}{name}{SEPARATOR}", scope.public and is_public(node))
    return _scope_symbols(body, inner, ctx)


def _is_test(leading: _Leading) -> bool:
    return any(a in ("cfg(test)", "test") for a in leading.attribute_names)


def _declared_scope(body: Node, scope: _Scope, ctx: SourceContext) -> Scope:
    """The module structure below ``body``. Every ``_Scope`` here is public, so the
    symbols keep the visibility they are declared with."""
    imports: list[Import] = []
    modules: list[Scope] = []
    for node in body.named_children:
        if node.type not in ("use_declaration", "extern_crate_declaration", "mod_item"):
            continue
        leading = _leading(node, ctx)
        hidden = leading.is_hidden
        if node.type == "extern_crate_declaration":
            name = _name(node.child_by_field_name("name"), ctx)
            alias = _name(node.child_by_field_name("alias"), ctx) or name
            imports.append(Import(("", name), alias, is_public(node), hidden))
        elif node.type == "use_declaration":
            imports += [
                Import(path, name, is_public(node), hidden)
                for path, name in _use_tree(node.child_by_field_name("argument"), (), ctx)
            ]
        elif not _is_test(leading):
            modules.append(_declared_module(node, leading, scope, ctx))
    return Scope(
        prefix=scope.prefix,
        symbols=tuple(_scope_symbols(body, scope, ctx, inline_modules=False)),
        imports=tuple(imports),
        modules=tuple(modules),
    )


def _declared_module(node: Node, leading: _Leading, scope: _Scope, ctx: SourceContext) -> Scope:
    name = ctx.text(node.child_by_field_name("name"))
    body = node.child_by_field_name("body")
    if body is None:
        inner, docstring = Scope(), leading.docstring
        paths = (re.fullmatch(r'path = "(.+)"', a) for a in leading.attribute_names)
        file_path = next((m[1] for m in paths if m), None)
    else:
        inner = _declared_scope(body, _Scope(f"{scope.prefix}{name}{SEPARATOR}"), ctx)
        docstring, file_path = leading.docstring or _inner_doc(body, ctx), None
    return replace(
        inner,
        name=_name(node.child_by_field_name("name"), ctx),
        is_public=is_public(node),
        is_hidden=leading.is_hidden,
        is_file=body is None,
        file_path=file_path,
        docstring=docstring,
    )


def _use_tree(
    node: Node | None, base: tuple[str, ...], ctx: SourceContext
) -> list[tuple[tuple[str, ...], str]]:
    """The (path, name) pairs of a use tree: ``a::{b, c as d}`` is ``a::b`` named ``b``
    and ``a::c`` named ``d``. ``as _`` names nothing, so it is left out."""
    if node is None:
        return []
    if node.type == "use_list":
        return [pair for child in node.named_children for pair in _use_tree(child, base, ctx)]
    if node.type == "scoped_use_list":
        path = base + _use_path(node.child_by_field_name("path"), ctx)
        if node.child_by_field_name("path") is None:
            path = ("",)  # `use ::{a, b}`
        return _use_tree(node.child_by_field_name("list"), path, ctx)
    if node.type == "use_as_clause":
        name = _name(node.child_by_field_name("alias"), ctx)
        path = base + _use_path(node.child_by_field_name("path"), ctx)
        return [(_without_self(path), name)] if name != "_" else []
    if node.type == "use_wildcard":
        inner = next(iter(node.named_children), None)
        return [(base + _use_path(inner, ctx), "*")]
    if node.type in _COMMENTS:
        return []
    path = _without_self(base + _use_path(node, ctx))
    return [(path, path[-1])]


def _without_self(path: tuple[str, ...]) -> tuple[str, ...]:
    """``a::{self}`` names ``a``."""
    return path[:-1] if len(path) > 1 and path[-1] == "self" else path


def _use_path(node: Node | None, ctx: SourceContext) -> tuple[str, ...]:
    if node is None:
        return ()
    return tuple(part.strip().removeprefix("r#") for part in ctx.text(node).split(SEPARATOR))


def _name(node: Node | None, ctx: SourceContext) -> str:
    return ctx.text(node).removeprefix("r#")


# -- items ---------------------------------------------------------------------


def _function(
    node: Node, scope: _Scope, ctx: SourceContext, *, owner: str = "", public: bool | None = None
) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    leading = _leading(node, ctx)
    modifiers = next((c for c in node.named_children if c.type == "function_modifiers"), None)
    return Symbol(
        name=name,
        qualified_name=scope.qualify(f"{owner}{SEPARATOR}{name}" if owner else name),
        kind=SymbolKind.METHOD if owner else SymbolKind.FUNCTION,
        signature=_head(node, ctx),
        start_line=leading.start_line,
        end_line=line_range(node)[1],
        parameters=_parameters(node.child_by_field_name("parameters"), ctx),
        returns=_return_type(node, ctx),
        docstring=leading.docstring,
        decorators=leading.decorators,
        is_hidden=leading.is_hidden,
        is_async=modifiers is not None and any(c.type == "async" for c in modifiers.children),
        is_public=_visible(node, scope, public),
    )


def _struct(node: Node, scope: _Scope, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    body = node.child_by_field_name("body")
    public = _visible(node, scope, None)
    children: tuple[Symbol, ...] = ()
    if body is not None and body.type == "field_declaration_list":
        signature = _head(node, ctx)
        children = tuple(_fields(body, scope.qualify(name), scope, ctx))
    else:  # tuple or unit struct: the whole declaration is short and says it all
        signature = _capped(_dedented(node, ctx)).removesuffix(";")
    return _item(
        node,
        ctx,
        scope,
        name=name,
        kind=SymbolKind.CLASS,
        signature=signature,
        public=public,
        children=children,
    )


def _enum(node: Node, scope: _Scope, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    public = _visible(node, scope, None)
    owner = scope.qualify(name)
    variants: list[Symbol] = []
    body = node.child_by_field_name("body")
    for variant in body.named_children if body is not None else []:
        if variant.type != "enum_variant":
            continue
        variant_name = ctx.text(variant.child_by_field_name("name"))
        leading = _leading(variant, ctx)
        variants.append(
            Symbol(
                name=variant_name,
                qualified_name=f"{owner}{SEPARATOR}{variant_name}",
                kind=SymbolKind.ATTRIBUTE,
                signature=truncate_value(ctx.text(variant), 120),
                start_line=leading.start_line,
                end_line=line_range(variant)[1],
                docstring=leading.docstring,
                decorators=leading.decorators,
                is_hidden=leading.is_hidden,
                is_public=public,
            )
        )
    return _item(
        node,
        ctx,
        scope,
        name=name,
        kind=SymbolKind.ENUM,
        signature=_head(node, ctx),
        public=public,
        children=variants,
    )


def _trait(node: Node, scope: _Scope, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    public = _visible(node, scope, None)
    members: list[Symbol] = []
    body = node.child_by_field_name("body")
    for member in body.named_children if body is not None else []:
        if member.type in ("function_item", "function_signature_item"):
            members.append(_function(member, scope, ctx, owner=name, public=public))
        elif member.type in ("associated_type", "const_item"):
            members.append(
                _value(member, scope, ctx, kind=SymbolKind.ATTRIBUTE, public=public, owner=name)
            )
    return _item(
        node,
        ctx,
        scope,
        name=name,
        kind=SymbolKind.INTERFACE,
        signature=_head(node, ctx),
        public=public,
        children=members,
    )


def _type_alias(node: Node, scope: _Scope, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    signature = _capped(_dedented(node, ctx).removesuffix(";"))
    public = _visible(node, scope, None)
    return _item(
        node,
        ctx,
        scope,
        name=name,
        kind=SymbolKind.TYPE_ALIAS,
        signature=signature,
        public=public,
    )


def _value(
    node: Node,
    scope: _Scope,
    ctx: SourceContext,
    *,
    kind: SymbolKind,
    public: bool | None,
    owner: str = "",
) -> Symbol:
    """A ``const``/``static`` item, or an associated ``type``/``const`` of a trait or
    impl (``owner`` set)."""
    name = ctx.text(node.child_by_field_name("name"))
    type_node = node.child_by_field_name("type")
    value = node.child_by_field_name("value")
    head_end = value.start_byte if value is not None else node.end_byte
    signature = collapse_whitespace(ctx.span(node.start_byte, head_end)).removesuffix(";")
    signature = signature.removesuffix("=").rstrip()
    if value is not None:
        signature += f" = {truncate_value(ctx.text(value))}"
    leading = _leading(node, ctx)
    return Symbol(
        name=name,
        qualified_name=scope.qualify(f"{owner}{SEPARATOR}{name}" if owner else name),
        kind=kind,
        signature=signature,
        start_line=leading.start_line,
        end_line=line_range(node)[1],
        returns=ctx.text(type_node) or None,
        docstring=leading.docstring,
        decorators=leading.decorators,
        is_hidden=leading.is_hidden,
        is_public=_visible(node, scope, public),
    )


def _macro(node: Node, scope: _Scope, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    leading = _leading(node, ctx)
    # An exported macro lives at the crate root, whatever module defines it.
    exported = "macro_export" in leading.attribute_names
    return Symbol(
        name=f"{name}!",
        qualified_name=f"{name}!" if exported else scope.qualify(f"{name}!"),
        kind=SymbolKind.FUNCTION,
        signature=f"macro_rules! {name}",
        start_line=leading.start_line,
        end_line=line_range(node)[1],
        docstring=leading.docstring,
        decorators=leading.decorators,
        is_hidden=leading.is_hidden,
        is_public=exported,
    )


def _item(
    node: Node,
    ctx: SourceContext,
    scope: _Scope,
    *,
    name: str,
    kind: SymbolKind,
    signature: str,
    public: bool,
    children: tuple[Symbol, ...] | list[Symbol] = (),
) -> Symbol:
    leading = _leading(node, ctx)
    return Symbol(
        name=name,
        qualified_name=scope.qualify(name),
        kind=kind,
        signature=signature,
        start_line=leading.start_line,
        end_line=line_range(node)[1],
        docstring=leading.docstring,
        decorators=leading.decorators,
        is_hidden=leading.is_hidden,
        is_public=public,
        children=tuple(children),
    )


def _fields(body: Node, owner: str, scope: _Scope, ctx: SourceContext) -> list[Symbol]:
    fields: list[Symbol] = []
    for decl in body.named_children:
        if decl.type != "field_declaration":
            continue
        name = ctx.text(decl.child_by_field_name("name"))
        type_text = ctx.text(decl.child_by_field_name("type"))
        leading = _leading(decl, ctx)
        fields.append(
            Symbol(
                name=name,
                qualified_name=f"{owner}.{name}",
                kind=SymbolKind.ATTRIBUTE,
                signature=collapse_whitespace(ctx.text(decl)),
                start_line=leading.start_line,
                end_line=line_range(decl)[1],
                returns=type_text or None,
                docstring=leading.docstring or _trailing_comment(decl, ctx),
                decorators=leading.decorators,
                is_hidden=leading.is_hidden,
                is_public=scope.public and is_public(decl),
            )
        )
    return fields


def _impl_members(node: Node, scope: _Scope, ctx: SourceContext) -> list[tuple[str, Symbol]]:
    """The methods and associated constants of an inherent impl, with the name of
    the type they belong to. A trait impl adds nothing new to document."""
    if node.child_by_field_name("trait") is not None:
        return []
    owner = _base_type_name(node.child_by_field_name("type"), ctx)
    body = node.child_by_field_name("body")
    if not owner or body is None:
        return []
    members: list[tuple[str, Symbol]] = []
    for member in body.named_children:
        if member.type == "function_item":
            members.append((owner, _function(member, scope, ctx, owner=owner)))
        elif member.type == "const_item":
            constant = _value(
                member, scope, ctx, kind=SymbolKind.ATTRIBUTE, public=None, owner=owner
            )
            members.append((owner, constant))
    return members


def _attach_members(symbols: list[Symbol], members: list[tuple[str, Symbol]]) -> list[Symbol]:
    """Nest each impl member under its type when the type is declared in this scope
    (children in source order, so a chunk's excerpt runs top to bottom); members of
    a type declared elsewhere stay top-level as ``Type::member``."""
    owners = {
        s.name: s
        for s in symbols
        if s.kind in (SymbolKind.CLASS, SymbolKind.ENUM, SymbolKind.TYPE_ALIAS)
    }
    by_type: dict[str, list[Symbol]] = {}
    orphans: list[Symbol] = []
    for owner, member in members:
        if owner in owners:
            # A member of a private type is not reachable, whatever its own `pub`.
            reachable = member if owners[owner].is_public else replace(member, is_public=False)
            by_type.setdefault(owner, []).append(reachable)
        elif member.kind is SymbolKind.METHOD:
            orphans.append(member)  # an associated const alone has nowhere to go
    out: list[Symbol] = []
    for symbol in symbols:
        extra = by_type.pop(symbol.name, None) if symbol.name in owners else None
        if not extra:
            out.append(symbol)
            continue
        children = tuple(sorted((*symbol.children, *extra), key=lambda c: c.start_line))
        out.append(replace(symbol, children=children))
    return sorted([*out, *orphans], key=lambda s: s.start_line)


# -- helpers -------------------------------------------------------------------


def _visible(node: Node, scope: _Scope, inherited: bool | None) -> bool:
    if inherited is not None:
        return inherited
    return scope.public and is_public(node)


def _head(node: Node, ctx: SourceContext) -> str:
    """Declaration text up to (not including) its body, on one line."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    return collapse_whitespace(ctx.span(node.start_byte, end)).removesuffix(";").rstrip(",")


def _dedented(node: Node, ctx: SourceContext) -> str:
    """``node``'s text with its first line's indentation removed from the others
    (an item inside ``mod name { ... }`` is indented)."""
    line_start = ctx.data.rfind(b"\n", 0, node.start_byte) + 1
    indent = ctx.span(line_start, node.start_byte)
    first, *rest = ctx.text(node).split("\n")
    if indent.strip():
        return "\n".join([first, *rest])
    return "\n".join([first, *(line.removeprefix(indent) for line in rest)])


def _capped(text: str) -> str:
    lines = text.splitlines()
    if len(lines) > _MAX_TYPE_SIGNATURE_LINES:
        return "\n".join([*lines[:_MAX_TYPE_SIGNATURE_LINES], "    // …"])
    return text


def _parameters(params: Node | None, ctx: SourceContext) -> tuple[Parameter, ...]:
    """Typed parameters; ``self`` is the receiver, not an argument to describe."""
    if params is None:
        return ()
    out: list[Parameter] = []
    for param in params.named_children:
        if param.type != "parameter":
            continue
        pattern = param.child_by_field_name("pattern")
        name = collapse_whitespace(ctx.text(pattern)).removeprefix("mut ")
        if name and name != "_":
            out.append(Parameter(name, ctx.text(param.child_by_field_name("type")) or None))
    return tuple(out)


def _return_type(node: Node, ctx: SourceContext) -> str | None:
    result = node.child_by_field_name("return_type")
    return collapse_whitespace(ctx.text(result)) if result is not None else None


def _base_type_name(node: Node | None, ctx: SourceContext) -> str:
    """``&'a mut crate::cache::Cache<K, V>`` -> ``Cache``."""
    while node is not None:
        if node.type in ("type_identifier", "primitive_type"):
            return ctx.text(node)
        if node.type in ("generic_type", "reference_type", "pointer_type"):
            node = node.child_by_field_name("type")
        elif node.type == "scoped_type_identifier":
            node = node.child_by_field_name("name")
        else:
            return ""
    return ""


def _is_doc(node: Node, marker: str) -> bool:
    return node.type in _COMMENTS and node.child_by_field_name(marker) is not None


def _leading(node: Node, ctx: SourceContext) -> _Leading:
    """Walk back over the attributes and comments directly above ``node``: outer
    doc comments are its documentation and attributes its decorators, in source
    order; ordinary comments are skipped. The line range starts at the first doc
    comment or attribute. As in rustc, a ``///`` comment documents the next item
    even when it shares a line with the previous one."""
    docs: list[Node] = []
    attributes: list[Node] = []
    start = node.start_point[0]
    prev = node.prev_named_sibling
    while prev is not None and (prev.type == "attribute_item" or prev.type in _COMMENTS):
        if _is_doc(prev, "inner"):
            break
        if prev.type == "attribute_item":
            attributes.append(prev)
            start = prev.start_point[0]
        elif _is_doc(prev, "outer"):
            docs.append(prev)
            start = prev.start_point[0]
        prev = prev.prev_named_sibling
    decorators: list[str] = []
    names: set[str] = set()
    for item in reversed(attributes):
        attribute = next((c for c in item.named_children if c.type == "attribute"), None)
        text = collapse_whitespace(ctx.text(attribute))
        names.add(text)
        names.add(text.split("(", 1)[0].split("=", 1)[0].strip())
        if text.split("(", 1)[0].split("=", 1)[0].strip() not in _SKIPPED_ATTRIBUTES:
            decorators.append(f"#[{text}]")
    return _Leading(
        docstring=_doc_text([ctx.text(d) for d in reversed(docs)]),
        decorators=tuple(decorators),
        start_line=start + 1,
        attribute_names=frozenset(names),
    )


def _trailing_comment(node: Node, ctx: SourceContext) -> str | None:
    """A plain ``// comment`` after a field on its line (``items: Vec<T>, // note``)."""
    nxt = node.next_sibling
    while nxt is not None and not nxt.is_named and nxt.start_point[0] == node.end_point[0]:
        nxt = nxt.next_sibling  # the field's `,`
    if (
        nxt is not None
        and nxt.type == "line_comment"
        and nxt.start_point[0] == node.end_point[0]
        and not _is_doc(nxt, "outer")
        and not _is_doc(nxt, "inner")
    ):
        return _doc_text([ctx.text(nxt)])
    return None


def _inner_doc(root: Node, ctx: SourceContext) -> str | None:
    """The crate/module docs: ``//!`` and ``/*! */`` comments before the first item."""
    docs: list[str] = []
    for node in root.named_children:
        if _is_doc(node, "inner"):
            docs.append(ctx.text(node))
        elif node.type not in _COMMENTS and node.type != "attribute_item":
            break
    return _doc_text(docs)


def _doc_text(comments: list[str]) -> str | None:
    lines: list[str] = []
    for raw in comments:
        if raw.startswith("/*"):
            body = raw[3:] if raw[2:3] in ("*", "!") else raw[2:]
            body = body.removesuffix("*/")
            block: list[str] = []
            for line in body.splitlines():
                stripped = line.lstrip()
                if stripped.startswith("*"):  # ` * text` decoration of block comments
                    stripped = stripped[1:]
                    block.append(stripped[1:] if stripped.startswith(" ") else stripped)
                else:
                    block.append(line)
            # A block comment is dedented on its own (`/*! text */` has no prefix).
            lines.extend(textwrap.dedent("\n".join(block)).strip("\n").splitlines())
            continue
        text = raw.rstrip("\n")
        text = text[3:] if text[2:3] in ("/", "!") else text[2:]
        lines.append(text[1:] if text.startswith(" ") else text)
    # rustdoc removes the indentation common to every line, the first included, so
    # an indented continuation line keeps its relative indent.
    cleaned = textwrap.dedent("\n".join(line.rstrip() for line in lines)).strip("\n")
    return cleaned.rstrip() or None


__all__ = ["SEPARATOR", "RustParser", "is_public"]
