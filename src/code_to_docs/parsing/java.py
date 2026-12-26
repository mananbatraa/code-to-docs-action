"""Java extraction with tree-sitter-java.

The mapping follows what Javadoc shows for a package:

- a ``class`` or ``record`` is a ``CLASS``; an ``interface`` or ``@interface``
  (annotation type) is an ``INTERFACE``; an ``enum`` is an ``ENUM``;
- fields, interface constants, enum constants, record components and annotation
  elements are ``ATTRIBUTE`` children of their type (``int a, b;`` is two fields);
- methods and constructors are ``METHOD`` children; nested types are children too,
  qualified ``Outer.Inner``.

Java overloads methods, so a method or constructor is qualified with the erased
types of its parameters, as Javadoc anchors are: ``Cache.get(Object)``,
``Cache.Cache(int, Duration)``, ``Cache.putAll(Map, String...)``. A field is
``Cache.size``, an enum constant ``Mode.FAST``.

Visibility is Javadoc's default: a top-level type is part of the API when it is
``public``; a member when it is ``public`` or ``protected`` (protected members are
reachable by subclasses), or, in an interface or annotation type, when it is not
``private``; enum constants and record components share their type's visibility.
Every enclosing type must be part of the API too.

Docs are the doc comment closest above a declaration: a classic ``/** ... */``
Javadoc comment, whose HTML and inline tags (``{@code}``, ``{@link}``, ``<p>``,
``<pre>``) are turned into Markdown, or a run of Markdown ``///`` comments (Java 23,
JEP 467), kept as written. A record component's doc is its ``@param`` line in the
record's Javadoc. The module docstring is the package doc of ``package-info.java``
(the doc comment above ``package``). Annotations become the symbol's decorators,
except ``@Override`` and ``@SuppressWarnings``, which Javadoc does not show.
"""

from __future__ import annotations

import html
import re
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, replace

from tree_sitter import Node

from code_to_docs.models import Language, Parameter, Symbol, SymbolKind
from code_to_docs.parsing.base import (
    LanguageParser,
    SourceContext,
    collapse_whitespace,
    line_range,
    package_name,
    truncate_value,
)

_COMMENTS = frozenset({"line_comment", "block_comment"})
_ANNOTATIONS = frozenset({"annotation", "marker_annotation"})
_SKIPPED_ANNOTATIONS = frozenset({"Override", "SuppressWarnings"})
_TYPES = {
    "class_declaration": SymbolKind.CLASS,
    "record_declaration": SymbolKind.CLASS,
    "interface_declaration": SymbolKind.INTERFACE,
    "annotation_type_declaration": SymbolKind.INTERFACE,
    "enum_declaration": SymbolKind.ENUM,
}
_INTERFACE_LIKE = frozenset({"interface_declaration", "annotation_type_declaration"})


@dataclass(frozen=True, slots=True)
class _Owner:
    """The type whose body is being read: its qualified name, whether it is part of
    the API, and whether its members are public by default (interfaces)."""

    name: str
    public: bool
    implicit_public: bool

    def visible(self, node: Node) -> bool:
        modifiers = _modifier_keywords(node)
        if not self.public or "private" in modifiers:
            return False
        return self.implicit_public or bool(modifiers & {"public", "protected"})


@dataclass(frozen=True, slots=True)
class _Doc:
    text: str | None
    start_line: int


class JavaParser(LanguageParser):
    def __init__(self) -> None:
        super().__init__(Language.JAVA)

    def _extract(self, root: Node, ctx: SourceContext) -> tuple[list[Symbol], str | None]:
        symbols = [
            _type(node, ctx, outer=None) for node in root.named_children if node.type in _TYPES
        ]
        return symbols, _package_doc(root, ctx)

    def _package(self, root: Node, ctx: SourceContext) -> str | None:
        names = ("scoped_identifier", "identifier")
        return package_name(root, ctx, "package_declaration", names)


# -- declarations ----------------------------------------------------------------


def _type(node: Node, ctx: SourceContext, outer: _Owner | None) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    qualified = f"{outer.name}.{name}" if outer else name
    public = outer.visible(node) if outer else "public" in _modifier_keywords(node)
    doc = _doc(node, ctx)
    owner = _Owner(qualified, public, implicit_public=node.type in _INTERFACE_LIKE)
    children: list[Symbol] = []
    if node.type == "record_declaration":
        children += _record_components(node, owner, doc.text, ctx)
    body = node.child_by_field_name("body")
    if body is not None:
        children += _members(body, owner, ctx)
    return Symbol(
        name=name,
        qualified_name=qualified,
        kind=_TYPES[node.type],
        signature=_head(node, ctx),
        start_line=doc.start_line,
        end_line=line_range(node)[1],
        docstring=doc.text,
        decorators=_annotations(node, ctx),
        is_public=public,
        children=tuple(children),
    )


def _members(body: Node, owner: _Owner, ctx: SourceContext) -> list[Symbol]:
    members: list[Symbol] = []
    for node in body.named_children:
        kind = node.type
        if kind in _TYPES:
            members.append(_type(node, ctx, owner))
        elif kind in ("method_declaration", "constructor_declaration"):
            members.append(_method(node, owner, ctx))
        elif kind == "compact_constructor_declaration":
            members.append(_compact_constructor(node, body, owner, ctx))
        elif kind in ("field_declaration", "constant_declaration"):
            members += _fields(node, owner, ctx)
        elif kind == "enum_constant":
            members.append(_enum_constant(node, owner, ctx))
        elif kind == "enum_body_declarations":
            members += _members(node, owner, ctx)
        elif kind == "annotation_type_element_declaration":
            members.append(_annotation_element(node, owner, ctx))
    return members


def _method(
    node: Node,
    owner: _Owner,
    ctx: SourceContext,
    *,
    params: tuple[Parameter, ...] | None = None,
) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    if params is None:
        params = _parameters(node.child_by_field_name("parameters"), ctx)
    erased = ", ".join(erase(p.annotation or "") for p in params)
    doc = _doc(node, ctx)
    type_node = node.child_by_field_name("type")
    return Symbol(
        name=name,
        qualified_name=f"{owner.name}.{name}({erased})",
        kind=SymbolKind.METHOD,
        signature=_head(node, ctx),
        start_line=doc.start_line,
        end_line=line_range(node)[1],
        parameters=params,
        returns=collapse_whitespace(ctx.text(type_node)) if type_node is not None else None,
        docstring=doc.text,
        decorators=_annotations(node, ctx),
        is_public=owner.visible(node),
    )


def _fields(node: Node, owner: _Owner, ctx: SourceContext) -> list[Symbol]:
    """One symbol per declarator: ``public int a, b = 2;`` documents ``a`` and ``b``."""
    doc = _doc(node, ctx)
    modifiers = _keywords_text(node, ctx)
    type_text = collapse_whitespace(ctx.text(node.child_by_field_name("type")))
    public = owner.visible(node)
    fields: list[Symbol] = []
    for declarator in node.children_by_field_name("declarator"):
        name = ctx.text(declarator.child_by_field_name("name"))
        dims = ctx.text(declarator.child_by_field_name("dimensions"))
        value = declarator.child_by_field_name("value")
        signature = " ".join(p for p in (modifiers, type_text, f"{name}{dims}") if p)
        if value is not None:
            signature += f" = {truncate_value(ctx.text(value))}"
        fields.append(
            Symbol(
                name=name,
                qualified_name=f"{owner.name}.{name}",
                kind=SymbolKind.ATTRIBUTE,
                signature=signature,
                start_line=doc.start_line,
                end_line=line_range(node)[1],
                returns=f"{type_text}{dims}" or None,
                docstring=doc.text,
                decorators=_annotations(node, ctx),
                is_public=public,
            )
        )
    return fields


def _enum_constant(node: Node, owner: _Owner, ctx: SourceContext) -> Symbol:
    name = ctx.text(node.child_by_field_name("name"))
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    signature = truncate_value(_strip_annotations(node, ctx, node.start_byte, end), 120)
    doc = _doc(node, ctx)
    return Symbol(
        name=name,
        qualified_name=f"{owner.name}.{name}",
        kind=SymbolKind.ATTRIBUTE,
        signature=signature,
        start_line=doc.start_line,
        end_line=line_range(node)[1],
        docstring=doc.text,
        decorators=_annotations(node, ctx),
        is_public=owner.public,
    )


def _annotation_element(node: Node, owner: _Owner, ctx: SourceContext) -> Symbol:
    """``String value() default "";`` of an ``@interface``."""
    name = ctx.text(node.child_by_field_name("name"))
    doc = _doc(node, ctx)
    signature = _strip_annotations(node, ctx, node.start_byte, node.end_byte).removesuffix(";")
    return Symbol(
        name=name,
        qualified_name=f"{owner.name}.{name}",
        kind=SymbolKind.ATTRIBUTE,
        signature=truncate_value(signature.rstrip(), 120),
        start_line=doc.start_line,
        end_line=line_range(node)[1],
        returns=collapse_whitespace(ctx.text(node.child_by_field_name("type"))) or None,
        docstring=doc.text,
        decorators=_annotations(node, ctx),
        is_public=owner.visible(node),
    )


def _record_components(
    node: Node, owner: _Owner, record_doc: str | None, ctx: SourceContext
) -> list[Symbol]:
    """A record's components are its public accessors; each one's doc is the
    ``@param`` line for it in the record's Javadoc."""
    params = _param_docs(record_doc)
    components: list[Symbol] = []
    header = node.child_by_field_name("parameters")
    for param in header.named_children if header is not None else []:
        if param.type not in ("formal_parameter", "spread_parameter"):
            continue
        parsed = _parameter(param, ctx)
        components.append(
            Symbol(
                name=parsed.name,
                qualified_name=f"{owner.name}.{parsed.name}",
                kind=SymbolKind.ATTRIBUTE,
                signature=f"{parsed.annotation} {parsed.name}",
                start_line=line_range(param)[0],
                end_line=line_range(param)[1],
                returns=parsed.annotation,
                docstring=params.get(parsed.name),
                decorators=_annotations(param, ctx),
                is_public=owner.public,
            )
        )
    return components


def _compact_constructor(node: Node, body: Node, owner: _Owner, ctx: SourceContext) -> Symbol:
    """``public Point { ... }`` is the canonical constructor: it takes the record's
    components, and Javadoc shows it with them."""
    record = body.parent
    header = record.child_by_field_name("parameters") if record is not None else None
    constructor = _method(node, owner, ctx, params=_parameters(header, ctx))
    return replace(constructor, signature=f"{constructor.signature}{ctx.text(header)}")


# -- parameters and types --------------------------------------------------------


def _parameters(params: Node | None, ctx: SourceContext) -> tuple[Parameter, ...]:
    if params is None:
        return ()
    return tuple(
        _parameter(p, ctx)
        for p in params.named_children
        if p.type in ("formal_parameter", "spread_parameter")
    )


def _parameter(param: Node, ctx: SourceContext) -> Parameter:
    if param.type == "spread_parameter":  # `String... names`
        declarator = next(c for c in param.named_children if c.type == "variable_declarator")
        type_node = next(
            c for c in param.named_children if c.type not in ("modifiers", "variable_declarator")
        )
        name = ctx.text(declarator.child_by_field_name("name"))
        return Parameter(name, f"{_type_text(type_node, ctx)}...")
    name = ctx.text(param.child_by_field_name("name"))
    type_text = _type_text(param.child_by_field_name("type"), ctx)
    dims = ctx.text(param.child_by_field_name("dimensions"))  # C-style `int xs[]`
    return Parameter(name, f"{type_text}{dims}" or None)


def _type_text(node: Node | None, ctx: SourceContext) -> str:
    if node is None:
        return ""
    return collapse_whitespace(_strip_annotations(node, ctx, node.start_byte, node.end_byte))


_TYPE_ARGUMENTS = re.compile(r"<[^<>]*>")
_TYPE_SUFFIX = re.compile(r"(?:\[\])*(?:\.\.\.)?$")


def erase(type_text: str) -> str:
    """The erased type Javadoc shows in a member's name: ``Map<K, List<V>>[]`` ->
    ``Map[]``, ``java.util.Map.Entry<K, V>`` -> ``Map.Entry``; arrays and varargs
    are kept."""
    text = re.sub(r"@[\w.]+(\([^)]*\))?\s*", "", type_text)
    while _TYPE_ARGUMENTS.search(text):
        text = _TYPE_ARGUMENTS.sub("", text)
    text = text.replace(" ", "")
    match = _TYPE_SUFFIX.search(text)
    suffix = match.group(0) if match else ""
    return _drop_package(text[: len(text) - len(suffix)]) + suffix


# -- signatures and annotations --------------------------------------------------


def _modifiers(node: Node) -> Node | None:
    return next((c for c in node.named_children if c.type == "modifiers"), None)


def _modifier_keywords(node: Node) -> frozenset[str]:
    modifiers = _modifiers(node)
    if modifiers is None:
        return frozenset()
    return frozenset(
        c.type for c in modifiers.children if c.type not in _ANNOTATIONS and not c.is_named
    )


def _keywords_text(node: Node, ctx: SourceContext) -> str:
    """The modifiers without annotations, in source order: ``public static final``."""
    modifiers = _modifiers(node)
    if modifiers is None:
        return ""
    return " ".join(ctx.text(c) for c in modifiers.children if c.type not in _ANNOTATIONS)


def _head(node: Node, ctx: SourceContext) -> str:
    """Declaration up to its body on one line, annotations moved to the decorators:
    ``public final class Cache<K, V> implements Iterable<K>``."""
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    modifiers = _modifiers(node)
    start = modifiers.end_byte if modifiers is not None else node.start_byte
    rest = _strip_annotations(node, ctx, start, end)
    head = " ".join(p for p in (_keywords_text(node, ctx), rest) if p)
    return collapse_whitespace(head).removesuffix(";").rstrip()


def _strip_annotations(node: Node, ctx: SourceContext, start: int, end: int) -> str:
    """Source text between two offsets of ``node`` with the annotations on its own
    modifiers removed (parameter annotations such as ``@Nullable`` stay)."""
    cut: list[tuple[int, int]] = []
    modifiers = _modifiers(node)
    if modifiers is not None:
        cut = [(c.start_byte, c.end_byte) for c in modifiers.children if c.type in _ANNOTATIONS]
    pieces: list[str] = []
    cursor = start
    for a, b in cut:
        if a >= start and b <= end:
            pieces.append(ctx.span(cursor, a))
            cursor = b
    pieces.append(ctx.span(cursor, end))
    return collapse_whitespace("".join(pieces))


def _annotations(node: Node, ctx: SourceContext) -> tuple[str, ...]:
    modifiers = _modifiers(node)
    if modifiers is None:
        return ()
    out: list[str] = []
    for child in modifiers.named_children:
        if child.type not in _ANNOTATIONS:
            continue
        name = ctx.text(child.child_by_field_name("name"))
        if name.rsplit(".", 1)[-1] in _SKIPPED_ANNOTATIONS:
            continue
        out.append(collapse_whitespace(ctx.text(child)).removeprefix("@"))
    return tuple(out)


# -- doc comments ----------------------------------------------------------------


def _is_javadoc(node: Node, ctx: SourceContext) -> bool:
    text = ctx.text(node)
    return node.type == "block_comment" and text.startswith("/**") and text != "/**/"


def _is_markdown_doc(node: Node, ctx: SourceContext) -> bool:
    return node.type == "line_comment" and ctx.text(node).startswith("///")


def _doc(node: Node, ctx: SourceContext) -> _Doc:
    """The doc comment closest above ``node``; ordinary comments in between are
    skipped, as javac does."""
    prev = node.prev_named_sibling
    while prev is not None and prev.type in _COMMENTS:
        if _is_javadoc(prev, ctx):
            return _Doc(javadoc_to_markdown(ctx.text(prev)), prev.start_point[0] + 1)
        if _is_markdown_doc(prev, ctx):
            run = [prev]
            above = prev.prev_named_sibling
            while (
                above is not None
                and _is_markdown_doc(above, ctx)
                and above.end_point[0] == run[-1].start_point[0] - 1
            ):
                run.append(above)
                above = above.prev_named_sibling
            lines = [ctx.text(c).rstrip("\n")[3:] for c in reversed(run)]
            text = textwrap.dedent("\n".join(lines)).strip()
            return _Doc(text or None, run[-1].start_point[0] + 1)
        prev = prev.prev_named_sibling
    return _Doc(None, node.start_point[0] + 1)


def _package_doc(root: Node, ctx: SourceContext) -> str | None:
    """``package-info.java``'s package doc: the doc comment above ``package``."""
    package = next((c for c in root.named_children if c.type == "package_declaration"), None)
    if package is None:
        return None
    return _doc(package, ctx).text


_PARAM_LINE = re.compile(r"^@param\s+(\w+)\s+(.*)$")


def _param_docs(doc: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    current: str | None = None
    for line in (doc or "").splitlines():
        stripped = line.strip()
        if m := _PARAM_LINE.match(stripped):
            current = m.group(1)
            out[current] = m.group(2).strip()
        elif stripped.startswith("@"):
            current = None
        elif current and stripped:
            out[current] = f"{out[current]} {stripped}"
    return out


# -- Javadoc to Markdown ---------------------------------------------------------

_PRE = re.compile(r"<pre>(.*?)</pre>", re.DOTALL | re.IGNORECASE)
_HTML = (
    (re.compile(r"\s*<p\s*/?>\s*", re.IGNORECASE), "\n\n"),
    (re.compile(r"</p>", re.IGNORECASE), ""),
    (re.compile(r"<br\s*/?>[ \t]*\n?", re.IGNORECASE), "\n"),
    (re.compile(r"</?(?:b|strong)>", re.IGNORECASE), "**"),
    (re.compile(r"</?(?:i|em)>", re.IGNORECASE), "*"),
    (re.compile(r"</?(?:code|tt)>", re.IGNORECASE), "`"),
    (re.compile(r"\s*<li>\s*", re.IGNORECASE), "\n- "),
    (re.compile(r"\s*</li>", re.IGNORECASE), ""),
    (re.compile(r"\s*</?(?:ul|ol)>\s*", re.IGNORECASE), "\n\n"),
)
_PLACEHOLDER = "\x00{}\x00"
_RESTORE = re.compile("\x00(\\d+)\x00")


def javadoc_to_markdown(comment: str) -> str | None:
    """Turn a ``/** ... */`` comment into the Markdown its Javadoc page shows:
    ``{@code x}`` and ``<code>`` become backticks, ``{@link Foo#bar}`` becomes
    ```Foo.bar```, ``<pre>{@code ...}</pre>`` a fenced block, ``<p>`` a paragraph
    break, ``<b>``/``<i>`` emphasis and ``<li>`` a bullet. Block tags (``@param``,
    ``@return``, ``@throws``) are kept for the docstring parser."""
    body = comment.removeprefix("/**").removesuffix("*/")
    lines: list[str] = []
    for line in body.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("*"):
            stripped = stripped[1:]
            lines.append(stripped[1:] if stripped.startswith(" ") else stripped)
        else:
            lines.append(line)
    text = textwrap.dedent("\n".join(lines)).strip()

    kept: list[str] = []  # text that HTML processing must not touch

    def keep(fragment: str) -> str:
        kept.append(fragment)
        return _PLACEHOLDER.format(len(kept) - 1)

    def pre(match: re.Match[str]) -> str:
        code = match.group(1)
        inner = code.strip()
        if inner.startswith("{@code"):
            inner = inner.removeprefix("{@code").removesuffix("}")
            code = inner
        else:
            code = html.unescape(code)
        code = textwrap.dedent(code.strip("\n")).strip("\n")
        return "\n\n" + keep(f"```java\n{code.rstrip()}\n```") + "\n\n"

    text = _PRE.sub(pre, text)
    text = _inline_tags(text, keep)
    for pattern, replacement in _HTML:
        text = pattern.sub(replacement, text)
    text = re.sub(r"<[a-zA-Z/][^<>]*>", _drop_known_tag, text)
    text = html.unescape(text)
    while _RESTORE.search(text):
        text = _RESTORE.sub(lambda m: kept[int(m.group(1))], text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text or None


_DROPPED_TAGS = re.compile(
    r"</?(?:a|span|div|blockquote|table|thead|tbody|tr|td|th|h[1-6]|dl|dt|dd|sup|sub)\b[^<>]*>",
    re.IGNORECASE,
)


def _drop_known_tag(match: re.Match[str]) -> str:
    """Remove layout HTML; anything else (``List<String>`` in prose) is text."""
    return "" if _DROPPED_TAGS.fullmatch(match.group(0)) else match.group(0)


def _inline_tags(text: str, keep: Callable[[str], str]) -> str:
    """Replace ``{@tag content}`` (braces balanced) with its Markdown."""
    out: list[str] = []
    i = 0
    while (start := text.find("{@", i)) != -1:
        depth, j = 0, start
        while j < len(text):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= len(text):
            break  # unbalanced: leave the rest as written
        out.append(text[i:start])
        tag, _, content = text[start + 2 : j].partition(" ")
        tag = tag.strip()
        content = content.strip() if tag not in ("code", "literal") else content.lstrip(" ")
        out.append(keep(_tag_markdown(tag, content)))
        i = j + 1
    out.append(text[i:])
    return "".join(out)


def _tag_markdown(tag: str, content: str) -> str:
    if tag == "code":
        return f"`{content}`"
    if tag == "literal":
        return content
    if tag in ("link", "linkplain", "value"):
        ref, label = _split_reference(content)
        if label:
            return label
        return f"`{ref}`" if ref else ""
    if tag in ("index", "summary"):
        return content.strip('"')
    if tag == "systemProperty":
        return f"`{content}`"
    return ""  # {@inheritDoc}, {@docRoot}: nothing to show on their own


def _split_reference(content: str) -> tuple[str, str]:
    """``Foo#bar(int, String) the label`` -> (``Foo.bar(int, String)``, ``the label``)."""
    depth = 0
    for i, char in enumerate(content):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char.isspace() and depth == 0:
            return _reference(content[:i]), content[i:].strip()
    return _reference(content), ""


def _reference(ref: str) -> str:
    """How Javadoc shows a reference: ``#get(Object)`` -> ``get(Object)``,
    ``java.util.Map.Entry#getKey()`` -> ``Map.Entry.getKey()`` (package dropped)."""
    target, _, member = ref.strip().partition("#")
    return ".".join(p for p in (_drop_package(target), member) if p)


def _drop_package(name: str) -> str:
    """``java.util.Map.Entry`` -> ``Map.Entry``: package segments are lower case."""
    parts = name.split(".")
    while len(parts) > 1 and parts[0][:1].islower():
        parts.pop(0)
    return ".".join(parts)


__all__ = ["JavaParser", "erase", "javadoc_to_markdown"]
