"""Groups documented files into packages, for languages where a package is a directory.

In Go and Java the unit a reader imports is the package, not the file, and Go spreads
a type's methods over the package's files. A :class:`Package` puts them back together:
it knows which file declares each type and which methods, from any file, belong to it.
It holds parser facts only; :func:`code_to_docs.render.render_package` adds the prose.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import PurePosixPath

from code_to_docs.models import Language, ModuleInfo, Symbol, SymbolKind

PACKAGE_LANGUAGES = frozenset({Language.GO, Language.JAVA})
"""Languages whose packages are directories. A Rust crate is a module tree instead
(see :mod:`code_to_docs.crates`); Python packages and JS modules are addressed by file,
so their file pages are already the right unit."""

MIN_FILES = 2
"""A package of one file would only repeat that file's page."""

PACKAGE_FILENAME = "README.md"
"""GitHub shows this file when the docs directory of the package is opened."""

ROOT_PACKAGE_FILENAME = "PACKAGE.md"
"""Used for a package in the repository root, where ``README.md`` is the index."""


@dataclass(frozen=True, slots=True)
class Member:
    """A symbol together with the file that declares it."""

    symbol: Symbol
    path: str


@dataclass(frozen=True, slots=True)
class PackageType:
    """A type of the package with its methods from every file, sorted by name."""

    declaration: Member
    methods: tuple[Member, ...]


@dataclass(frozen=True)
class Package:
    """The documented files of one directory that belong to one package."""

    directory: str
    """Repository-relative POSIX directory, ``.`` for the repository root."""
    language: Language
    modules: tuple[ModuleInfo, ...]
    """Two or more, sorted by path."""

    @property
    def name(self) -> str:
        """The name in the files' ``package`` clause, or the directory's name."""
        return self.modules[0].package or PurePosixPath(self.directory).name or "(root)"

    @property
    def doc_path(self) -> str:
        return package_doc_path(self.directory)

    @property
    def doc_module(self) -> ModuleInfo | None:
        """The first file with a package comment."""
        return next((m for m in self.modules if m.docstring), None)

    @cached_property
    def types(self) -> tuple[PackageType, ...]:
        """Every type, nested ones included, sorted by name. When build-constrained
        files (``file_linux.go``, ``file_windows.go``) each declare a type, the first
        file's declaration stands for all of them and the methods are merged."""
        methods: dict[str, list[Member]] = defaultdict(list)
        for module in self.modules:
            for symbol in module.walk():
                if symbol.is_type:
                    methods[symbol.qualified_name] += [
                        Member(child, module.path)
                        for child in symbol.children
                        if child.kind.is_callable
                    ]
        for module in self.modules:
            for symbol in module.symbols:
                owner = _receiver(symbol)
                if owner in self.declarations:
                    methods[owner].append(Member(symbol, module.path))
        return tuple(
            PackageType(member, tuple(sorted(methods[name], key=_by_name)))
            for name, member in sorted(self.declarations.items())
        )

    @cached_property
    def declarations(self) -> dict[str, Member]:
        """The types by qualified name, each with the first file declaring it."""
        found: dict[str, Member] = {}
        for module in self.modules:
            for symbol in module.walk():
                if symbol.is_type:
                    found.setdefault(symbol.qualified_name, Member(symbol, module.path))
        return found

    @cached_property
    def functions(self) -> tuple[Member, ...]:
        """Functions, plus methods whose type is not documented, sorted by name."""
        return self._top_level(
            lambda s: s.kind.is_callable and _receiver(s) not in self.declarations
        )

    @cached_property
    def constants(self) -> tuple[Member, ...]:
        return self._top_level(lambda s: s.kind is SymbolKind.CONSTANT)

    def owner_of(self, symbol: Symbol) -> Member | None:
        """The type a top-level method belongs to, if this package documents it."""
        owner = _receiver(symbol)
        return self.declarations.get(owner) if owner else None

    def _top_level(self, wanted: Callable[[Symbol], bool]) -> tuple[Member, ...]:
        members = [Member(s, m.path) for m in self.modules for s in m.symbols if wanted(s)]
        return tuple(sorted(members, key=_by_name))


def package_doc_path(directory: str) -> str:
    """Docs path of a package page, relative to the output directory."""
    return ROOT_PACKAGE_FILENAME if directory == "." else f"{directory}/{PACKAGE_FILENAME}"


def package_directory(source_path: str) -> str:
    """The directory whose package ``source_path`` belongs to."""
    return PurePosixPath(source_path).parent.as_posix()


def group_packages(modules: Iterable[ModuleInfo]) -> list[Package]:
    """The packages with at least :data:`MIN_FILES` files, sorted by directory.

    A directory has one page. If its files disagree on the package (a build-ignored
    ``package main`` generator next to a Go library), the package with the most files
    is the directory's, and the others keep only their file pages."""
    directories: dict[str, list[ModuleInfo]] = defaultdict(list)
    for module in sorted(modules, key=lambda m: m.path):
        if module.language in PACKAGE_LANGUAGES:
            directories[package_directory(module.path)].append(module)

    packages = []
    for directory, files in sorted(directories.items()):
        (key, count), *_ = Counter((m.language, m.package) for m in files).most_common(1)
        if count >= MIN_FILES:
            members = tuple(m for m in files if (m.language, m.package) == key)
            packages.append(Package(directory, key[0], members))
    return packages


def _receiver(symbol: Symbol) -> str | None:
    """``Cache`` for a top-level Go method ``Cache.Get``; ``None`` for anything else."""
    if symbol.kind is not SymbolKind.METHOD:
        return None
    return symbol.qualified_name.removesuffix(f".{symbol.name}")


def _by_name(member: Member) -> tuple[str, str, int]:
    return member.symbol.qualified_name, member.path, member.symbol.start_line
