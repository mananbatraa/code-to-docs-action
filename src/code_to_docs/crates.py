"""Follows a Rust crate from its root file to its public API.

Rust files say little about how a crate is used: ``lib.rs`` declares the modules
(``mod cache;``), most of them private, and re-exports what users should import
(``pub use cache::Cache``). A :class:`Crate` joins the files' scopes into the module
tree, resolves the ``use`` declarations and lists every item under the shortest path
that reaches it from outside.

Like :mod:`code_to_docs.packages` it holds parser facts only;
:func:`code_to_docs.render.render_crate` adds the prose.
"""

from __future__ import annotations

import logging
import tomllib
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path, PurePosixPath

from code_to_docs.models import Import, Language, ModuleInfo, Scope, Symbol, SymbolKind
from code_to_docs.packages import MIN_FILES, Member, package_directory, package_doc_path

log = logging.getLogger(__name__)

_CRATE_MANIFEST = "Cargo.toml"
_TEST_ONLY = frozenset({"#[cfg(test)]", "#[cfg(doctest)]"})


@dataclass(frozen=True, slots=True)
class CrateTarget:
    """A library target, as its ``Cargo.toml`` describes it."""

    name: str
    root: str
    """Repository-relative path of the root file, usually ``src/lib.rs``."""
    edition: str = "2021"


@dataclass(frozen=True)
class CrateModule:
    """A module reachable from outside the crate."""

    path: str
    """``kvcache::sync``."""
    file: str
    """The file with the module's contents."""
    is_inline: bool
    """Whether that is only a part of ``file``: ``mod sync { ... }``."""
    docstring: str | None


@dataclass(frozen=True)
class CrateItem:
    """An exported item under its public path."""

    path: str
    """The shortest path that reaches it: ``kvcache::Cache``."""
    member: Member
    aliases: tuple[str, ...] = ()
    """Other public paths, e.g. through a ``prelude``."""
    methods: tuple[Member, ...] = ()
    """For a type: its public methods from every ``impl`` block of the crate."""


@dataclass(frozen=True, slots=True)
class ReExport:
    """A public ``use`` of something this crate's files do not declare."""

    path: str
    statement: str


@dataclass(frozen=True)
class Crate:
    """The public API of one library crate."""

    target: CrateTarget
    modules: tuple[ModuleInfo, ...]
    """The documented files the module tree reaches, the root first, then by path."""
    public_modules: tuple[CrateModule, ...]
    """Without the crate root, sorted by path."""
    items: tuple[CrateItem, ...]
    """Sorted by path."""
    reexports: tuple[ReExport, ...]

    @property
    def name(self) -> str:
        return self.target.name

    @property
    def directory(self) -> str:
        return package_directory(self.target.root)

    @property
    def language(self) -> Language:
        return Language.RUST

    @property
    def doc_path(self) -> str:
        return package_doc_path(self.directory)

    @property
    def doc_module(self) -> ModuleInfo | None:
        """The root file, when it is documented and has a ``//!`` comment."""
        root = next((m for m in self.modules if m.path == self.target.root), None)
        return root if root is not None and root.docstring else None

    def item_for(self, path: str, symbol: Symbol) -> tuple[CrateItem, bool] | None:
        """The exported item ``symbol`` of file ``path`` belongs to, and whether the
        symbol is one of its methods rather than the item itself."""
        return self._by_symbol.get((path, symbol.qualified_name))

    @cached_property
    def _by_symbol(self) -> dict[tuple[str, str], tuple[CrateItem, bool]]:
        found: dict[tuple[str, str], tuple[CrateItem, bool]] = {}
        for item in self.items:
            for method in item.methods:
                found[method.path, method.symbol.qualified_name] = (item, True)
            found[item.member.path, item.member.symbol.qualified_name] = (item, False)
        return found


# -- Cargo.toml ------------------------------------------------------------------


def find_targets(workspace: Path, paths: Iterable[str]) -> list[CrateTarget]:
    """The library targets of the Cargo packages that contain ``paths``."""
    seen: set[str] = set()
    targets: dict[str, CrateTarget] = {}
    for path in sorted(paths):
        for parent in PurePosixPath(path).parents:
            directory = parent.as_posix()
            if directory in seen:
                break
            seen.add(directory)
            target = _read_target(workspace, directory)
            if target is not None:
                targets.setdefault(target.root, target)
    return [targets[root] for root in sorted(targets)]


def _read_target(workspace: Path, directory: str) -> CrateTarget | None:
    manifest = workspace / directory / _CRATE_MANIFEST
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        log.warning("ignoring unreadable %s: %s", manifest, exc)
        return None
    package, lib = data.get("package"), data.get("lib", {})
    if not isinstance(package, dict) or not isinstance(lib, dict):
        return None  # a virtual workspace has no package of its own
    name = lib.get("name") or package.get("name")
    path = lib.get("path", "src/lib.rs")
    if not isinstance(name, str) or not isinstance(path, str):
        return None
    root = _join(directory, path)
    # `edition.workspace = true` is a table; workspace inheritance is newer than 2015.
    edition = package.get("edition", "2015")
    return CrateTarget(
        name.replace("-", "_"), root, edition if isinstance(edition, str) else "2021"
    )


def _join(directory: str, relative: str) -> str:
    """``relative`` from ``directory``, with ``..`` resolved."""
    parts = [] if directory == "." else list(PurePosixPath(directory).parts)
    for part in PurePosixPath(relative.replace("\\", "/")).parts:
        if part == ".." and parts:
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts) or "."


# -- module tree -----------------------------------------------------------------


@dataclass(eq=False)
class _Module:
    """A module of the tree: a scope, the file it is in, and its neighbours."""

    name: str
    scope: Scope
    file: str
    parent: _Module | None
    docstring: str | None
    is_public: bool = True
    is_hidden: bool = False
    is_inline: bool = False
    children: list[_Module] = field(default_factory=list)

    def walk(self) -> Iterator[_Module]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True, slots=True)
class _Variant:
    """An enum variant, which ``use`` can name like an item."""

    symbol: Symbol


_Target = _Module | Member | _Variant


def _load(files: Mapping[str, ModuleInfo], path: str) -> _Module | None:
    """The module tree rooted at ``path``; files that were not parsed are left out."""
    visited: set[str] = set()

    def file_module(path: str, declared: Scope, parent: _Module | None, *, root: bool) -> _Module:
        visited.add(path)
        info = files[path]
        assert info.scope is not None
        module = _Module(
            declared.name,
            info.scope,
            path,
            parent,
            info.docstring or declared.docstring,
            is_public=declared.is_public,
            is_hidden=declared.is_hidden,
        )
        here = PurePosixPath(path)
        # `mod x;` of `net.rs` is `net/x.rs`; of `net/mod.rs`, a sibling.
        owns_directory = root or here.name == "mod.rs" or declared.file_path is not None
        below = here.parent if owns_directory else here.with_suffix("")
        add_children(module, info.scope, below.as_posix(), here.parent.as_posix())
        return module

    def add_children(module: _Module, scope: Scope, directory: str, path_base: str) -> None:
        for child in scope.modules:
            if not child.is_file:
                inline = _Module(
                    child.name,
                    child,
                    module.file,
                    module,
                    child.docstring,
                    is_public=child.is_public,
                    is_hidden=child.is_hidden,
                    is_inline=True,
                )
                inner = _join(directory, child.name)
                add_children(inline, child, inner, inner)
                module.children.append(inline)
                continue
            if child.file_path is not None:
                candidates = [_join(path_base, child.file_path)]
            else:
                candidates = [
                    _join(directory, f"{child.name}.rs"),
                    _join(directory, f"{child.name}/mod.rs"),
                ]
            found = next((c for c in candidates if c in files and c not in visited), None)
            if found is not None:
                module.children.append(file_module(found, child, module, root=False))

    return file_module(path, Scope(), None, root=True) if path in files else None


# -- name resolution -------------------------------------------------------------


class _Resolver:
    """Resolves paths the way rustc does, as far as the parsed files allow. A name can
    mean several things at once (a type and a function, or one item per ``#[cfg]``),
    so every answer is a list."""

    def __init__(self, root: _Module, edition: str) -> None:
        self._root = root
        self._crate_relative = edition == "2015"
        self.macros = [
            Member(symbol, module.file)
            for module in root.walk()
            for symbol in module.scope.symbols
            if symbol.is_public and symbol.name.endswith("!")
        ]
        """``#[macro_export]`` macros, which live at the crate root."""

    def follow(self, module: _Module, item: Import) -> list[_Target]:
        """What ``use`` declaration ``item`` of ``module`` names (for a glob, the modules
        and enums it takes names from). Empty for other crates and unparsed files."""
        return self._path(module, item.path, frozenset())

    def lookup(self, module: _Module, name: str) -> list[_Target]:
        """What ``name`` means inside ``module``, private names included."""
        return self._lookup(module, name, frozenset())

    def _path(
        self, module: _Module, path: tuple[str, ...], seen: frozenset[tuple[int, str]]
    ) -> list[_Target]:
        found: list[_Target]
        first, *rest = path
        if first in ("crate", "self", "super"):
            current: _Module | None = self._root if first == "crate" else module
            if first == "super":
                current = module.parent
            while rest and rest[0] == "super" and current is not None:
                current, rest = current.parent, rest[1:]
            found = [current] if current is not None else []
        elif first == "":
            return []
        else:
            found = self._lookup(self._root if self._crate_relative else module, first, seen)
        for name in rest:
            found = [t for target in found for t in self._child(target, name, seen)]
        return found

    def _child(self, target: _Target, name: str, seen: frozenset[tuple[int, str]]) -> list[_Target]:
        if isinstance(target, _Module):
            return self._lookup(target, name, seen)
        if isinstance(target, Member):
            return [v for v in _variants(target.symbol) if v.symbol.name == name]
        return []

    def _lookup(
        self, module: _Module, name: str, seen: frozenset[tuple[int, str]]
    ) -> list[_Target]:
        if (id(module), name) in seen:
            return []
        seen |= {(id(module), name)}
        found: list[_Target] = [
            Member(symbol, module.file)
            for symbol in _declared(module.scope)
            if _bare(symbol) == name
        ]
        found += [child for child in module.children if child.name == name]
        if module is self._root:
            found += [macro for macro in self.macros if _bare(macro.symbol) == name]
        for item in module.scope.imports:
            if item.name == name:
                found += self._path(module, item.path, seen)
        if not found:  # declared and imported names shadow glob imports
            for item in module.scope.imports:
                if item.is_glob:
                    for target in self._path(module, item.path, seen):
                        found += self._child(target, name, seen)
        return _unique(found)


def _declared(scope: Scope) -> list[Symbol]:
    """The items of a scope: not the methods of types declared elsewhere, and not
    macros, which are only nameable from the crate root."""
    return [
        s for s in scope.symbols if s.kind is not SymbolKind.METHOD and not s.name.endswith("!")
    ]


def _variants(symbol: Symbol) -> list[_Variant]:
    if symbol.kind is not SymbolKind.ENUM:
        return []
    return [
        _Variant(child)
        for child in symbol.children
        # `pub const X` of an impl block is an attribute too.
        if child.kind is SymbolKind.ATTRIBUTE and not child.signature.startswith("pub ")
    ]


def _unique(targets: list[_Target]) -> list[_Target]:
    return list({_identity(t): t for t in reversed(targets)}.values())[::-1]


def _identity(target: _Target) -> object:
    if isinstance(target, Member):
        return target.path, target.symbol.qualified_name, target.symbol.start_line
    return id(target if isinstance(target, _Module) else target.symbol)


def _bare(symbol: Symbol) -> str:
    return symbol.name.removeprefix("r#").removesuffix("!")


# -- public API ------------------------------------------------------------------


class _PublicApi:
    """Walks the modules breadth first from the crate root, through ``pub mod`` and
    ``pub use``, so the first path that reaches an item is a shortest one."""

    def __init__(self, target: CrateTarget, root: _Module) -> None:
        self._target = target
        self._root = root
        self._resolver = _Resolver(root, target.edition)
        self._queue = deque([(root, target.name)])
        self._paths: dict[object, list[str]] = {}
        self._members: dict[object, Member] = {}
        self._modules: dict[int, CrateModule] = {}
        self._reexports: dict[ReExport, None] = {}
        for macro in self._resolver.macros:
            self._add(target.name, macro)
        while self._queue:
            module, path = self._queue.popleft()
            if id(module) in self._modules:
                continue
            self._modules[id(module)] = CrateModule(
                path, module.file, module.is_inline, module.docstring
            )
            self._visit(module, path, frozenset(), frozenset())

    def crate(self, documented: Mapping[str, ModuleInfo]) -> Crate:
        reached = {module.file for module in self._root.walk()} & set(documented)
        root = self._target.root
        return Crate(
            self._target,
            modules=tuple(documented[p] for p in sorted(reached, key=lambda p: (p != root, p))),
            public_modules=tuple(
                sorted(list(self._modules.values())[1:], key=lambda module: module.path)
            ),
            items=self._items(),
            reexports=tuple(sorted(self._reexports, key=lambda r: (r.path, r.statement))),
        )

    def _visit(
        self, module: _Module, path: str, shadowed: frozenset[str], globbed: frozenset[int]
    ) -> None:
        """Export the public names of ``module`` under ``path``. Names in ``shadowed``
        are defined next to the glob import that led here, which takes precedence."""
        globbed |= {id(module)}
        for symbol in _declared(module.scope):
            if symbol.is_public and _bare(symbol) not in shadowed:
                self._add(path, Member(symbol, module.file))
        for child in module.children:
            if child.is_public and not child.is_hidden and child.name not in shadowed:
                self._queue.append((child, f"{path}::{child.name}"))

        exports = [i for i in module.scope.imports if i.is_public and not i.is_hidden]
        for item in exports:
            if not item.is_glob and item.name not in shadowed:
                self._export(module, item, path)
        own = {_bare(s) for s in _declared(module.scope)}
        own |= {child.name for child in module.children}
        own |= {item.name for item in module.scope.imports}
        for item in exports:
            if item.is_glob:
                targets = self._resolver.follow(module, item)
                sources = [t for t in targets if isinstance(t, _Module)]
                for source in sources:
                    if id(source) not in globbed:
                        self._visit(source, path, shadowed | own, globbed)
                if not sources:
                    self._reexports[ReExport(f"{path}::*", str(item))] = None

    def _export(self, module: _Module, item: Import, path: str) -> None:
        targets = self._resolver.follow(module, item)
        for target in targets:
            if isinstance(target, Member):
                if target.symbol.is_public:
                    self._add(path, target, item.name)
            elif isinstance(target, _Module) and not target.is_hidden:
                self._queue.append((target, f"{path}::{item.name}"))
        if not targets or any(isinstance(t, _Variant) for t in targets):
            self._reexports[ReExport(f"{path}::{item.name}", str(item))] = None

    def _add(self, path: str, member: Member, name: str | None = None) -> None:
        if member.symbol.is_hidden or _TEST_ONLY.intersection(member.symbol.decorators):
            return
        is_macro = member.symbol.name.endswith("!")
        full = f"{path}::{name or _bare(member.symbol)}{'!' if is_macro else ''}"
        paths = self._paths.setdefault(_identity(member), [])
        self._members.setdefault(_identity(member), member)
        if full not in paths:
            paths.append(full)

    def _items(self) -> tuple[CrateItem, ...]:
        methods = self._methods()
        # One entry per path: `#[cfg]` can select between items of the same name. A type
        # and a function may share a name, so the two namespaces are kept apart.
        merged: dict[tuple[str, bool], CrateItem] = {}
        for key, (path, *aliases) in self._paths.items():
            member = self._members[key]
            slot = (path, member.symbol.is_type)
            first = merged.get(slot)
            if first is None:
                merged[slot] = CrateItem(path, member, tuple(aliases), tuple(methods[key]))
            else:
                merged[slot] = replace(first, methods=(*first.methods, *methods[key]))
        return tuple(
            replace(item, methods=tuple(sorted(item.methods, key=_by_method)))
            for _, item in sorted(merged.items())
        )

    def _methods(self) -> defaultdict[object, list[Member]]:
        """The public methods of every type, by the type's identity. An ``impl`` block
        away from its type names it like any other path, so it is resolved like one."""
        types: dict[str, list[Member]] = defaultdict(list)
        methods: defaultdict[object, list[Member]] = defaultdict(list)
        modules = list(self._root.walk())
        for module in modules:
            for symbol in _declared(module.scope):
                if symbol.is_type:
                    member = Member(symbol, module.file)
                    types[_bare(symbol)].append(member)
                    methods[_identity(member)] += [
                        Member(child, module.file)
                        for child in symbol.children
                        if child.kind.is_callable and _is_documented(child)
                    ]
        for module in modules:
            for symbol in module.scope.symbols:
                if symbol.kind is not SymbolKind.METHOD or not _is_documented(symbol):
                    continue
                owner = symbol.qualified_name.removeprefix(module.scope.prefix)
                owner = owner.removesuffix(f"::{symbol.name}").removeprefix("r#")
                found: list[Member] = [
                    target
                    for target in self._resolver.lookup(module, owner)
                    if isinstance(target, Member) and target.symbol.is_type
                ]
                if not found and len(types[owner]) == 1:
                    found = types[owner]  # `impl crate::cache::Cache`: no name in scope
                for target in found:
                    methods[_identity(target)].append(Member(symbol, module.file))
        return methods


def _is_documented(symbol: Symbol) -> bool:
    return symbol.is_public and not symbol.is_hidden


def _by_method(member: Member) -> tuple[str, str, int]:
    return member.symbol.name, member.path, member.symbol.start_line


def build_crates(
    targets: Iterable[CrateTarget],
    parsed: Mapping[str, ModuleInfo],
    documented: Mapping[str, ModuleInfo],
) -> list[Crate]:
    """The crates that export something and whose module tree spans at least
    :data:`~code_to_docs.packages.MIN_FILES` files.

    ``parsed`` has every Rust file with its private items, including files without a
    page of their own (a ``lib.rs`` of nothing but ``mod`` and ``pub use``);
    ``documented`` has the files with a page, which the crate's page links to."""
    crates = []
    for target in targets:
        root = _load(parsed, target.root)
        if root is None or len({module.file for module in root.walk()}) < MIN_FILES:
            continue
        crate = _PublicApi(target, root).crate(documented)
        if crate.items:
            crates.append(crate)
    return crates
