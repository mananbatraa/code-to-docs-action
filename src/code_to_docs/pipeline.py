"""The end-to-end run: discover → parse → generate (cached, concurrent) → render → write."""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from code_to_docs import gha
from code_to_docs.cache import MANIFEST_FILENAME, Manifest, content_key
from code_to_docs.config import Mode, Settings
from code_to_docs.crates import Crate, build_crates, find_targets
from code_to_docs.discovery import SourceFile, discover
from code_to_docs.docgen.base import DocGenerator
from code_to_docs.docgen.schema import ModuleDoc
from code_to_docs.errors import CodeToDocsError, DocGenerationError, FatalGenerationError
from code_to_docs.models import Language, ModuleInfo
from code_to_docs.packages import (
    PACKAGE_LANGUAGES,
    Package,
    group_packages,
    package_directory,
    package_doc_path,
)
from code_to_docs.parsing import language_for, parse_source
from code_to_docs.render import (
    GENERATED_MARKER,
    INDEX_FILENAME,
    RenderOptions,
    doc_path_for,
    render_crate,
    render_index,
    render_module,
    render_package,
)

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    generated: list[str] = field(default_factory=list)
    """Modules documented by calling the generator this run."""
    reused: list[str] = field(default_factory=list)
    """Modules whose cached docs were still valid."""
    skipped: dict[str, str] = field(default_factory=dict)
    """Files not documented, with the reason (too large, unreadable, no symbols)."""
    failed: dict[str, str] = field(default_factory=dict)
    """Modules the generator failed on, with the error."""
    removed: list[str] = field(default_factory=list)
    """Doc pages deleted because their source file is gone."""
    written: list[str] = field(default_factory=list)
    """Files under the output dir whose content changed (repo-relative). In check
    mode: files that *would* change."""
    outdated: list[str] = field(default_factory=list)
    """Check mode only: modules whose cached docs no longer match the source."""

    @property
    def documented(self) -> int:
        return len(self.generated) + len(self.reused)

    @property
    def up_to_date(self) -> bool:
        return not (self.outdated or self.written or self.removed)


def run(settings: Settings, generator: DocGenerator) -> RunResult:
    """Run the pipeline. In :attr:`Mode.CHECK` nothing is generated or written: the
    result lists what a real run would regenerate, rewrite or remove."""
    return _run(settings, generator, dry_run=settings.mode is Mode.CHECK)


def _run(settings: Settings, generator: DocGenerator, *, dry_run: bool) -> RunResult:
    result = RunResult()
    out_dir = settings.output_path
    manifest_path = out_dir / MANIFEST_FILENAME
    manifest = Manifest.load(manifest_path)

    files = discover(
        settings.workspace,
        settings.source_paths,
        settings.include,
        settings.exclude,
        settings.output_dir,
    )
    log.info("found %d source file(s)", len(files))

    modules, rust_files = _parse_all(files, settings, result)

    docs: dict[str, ModuleDoc] = {}
    pending: list[tuple[ModuleInfo, str]] = []
    for module in modules:
        key = content_key(
            module.source, generator.fingerprint, include_private=settings.include_private
        )
        cached = manifest.lookup(module.path, key)
        if cached is not None:
            docs[module.path] = cached
            result.reused.append(module.path)
        else:
            pending.append((module, key))

    log.info("%d module(s) cached, %d to generate", len(result.reused), len(pending))
    if dry_run:
        result.outdated = sorted(module.path for module, _ in pending)
    else:
        for path, doc, key in _generate_all(pending, generator, settings.max_concurrency, result):
            docs[path] = doc
            manifest.put(path, key, doc)
            result.generated.append(path)

    # Keep previous docs for modules that failed (or, in check mode, are outdated)
    # rather than deleting them, so only real differences are reported.
    live = {m.path for m in modules}
    for path in [*result.failed, *result.outdated]:
        previous = manifest.entries.get(path)
        if previous is not None:
            docs[path] = previous.doc

    options = RenderOptions(source_url=_source_url(settings))
    by_path = {m.path: m for m in modules}
    write = _Writer(settings.workspace, result, dry_run=dry_run)
    documented = {path: by_path[path] for path in docs}
    crates = build_crates(find_targets(settings.workspace, rust_files), rust_files, documented)
    packages = _writable(
        [*group_packages(documented.values()), *crates], out_dir, settings.workspace
    )
    package_of = {m.path: package for package in packages for m in package.modules}
    for path, doc in sorted(docs.items()):
        page = render_module(by_path[path], doc, options, package_of.get(path))
        write(out_dir / doc_path_for(path), page)
    for package in packages:
        page = (
            render_crate(package, docs)
            if isinstance(package, Crate)
            else render_package(package, docs)
        )
        write(out_dir / package.doc_path, page)

    former_packages = _directories_without_package(modules, crates, manifest)
    for stale in sorted(set(manifest.entries) - live):
        manifest.drop(stale)
        write.remove(out_dir / doc_path_for(stale), out_dir)
    for directory in former_packages:
        page_path = out_dir / package_doc_path(directory)
        if _is_generated(page_path):
            write.remove(page_path, out_dir)

    index = render_index(((by_path[p], d) for p, d in docs.items()), packages)
    write(out_dir / INDEX_FILENAME, index)
    write(manifest_path, manifest.to_json())

    result.generated.sort()
    result.reused.sort()
    return result


def _parse_all(
    files: list[SourceFile], settings: Settings, result: RunResult
) -> tuple[list[ModuleInfo], dict[str, ModuleInfo]]:
    """The modules to document, and every Rust file by path: a crate's structure depends
    on private modules and on files that have nothing to document themselves."""
    modules: list[ModuleInfo] = []
    rust_files: dict[str, ModuleInfo] = {}
    for file in files:
        try:
            size = file.absolute.stat().st_size
            if size > settings.max_file_bytes:
                reason = f"larger than max-file-bytes ({size} > {settings.max_file_bytes})"
                result.skipped[file.path] = reason
                gha.emit_annotation("warning", f"skipped: {reason}", file=file.path)
                continue
            source = file.absolute.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            result.skipped[file.path] = f"unreadable: {exc}"
            continue
        try:
            module = parse_source(file.path, source)
        except CodeToDocsError as exc:
            result.skipped[file.path] = str(exc)
            continue
        if module.has_syntax_errors:
            gha.emit_annotation(
                "warning", "syntax errors; documenting what could be parsed", file=file.path
            )
        if module.language is Language.RUST:
            rust_files[file.path] = module
        if not settings.include_private:
            module = module.public_only()
        if module.is_empty:
            result.skipped[file.path] = "no public symbols"
            continue
        modules.append(module)
    return modules, rust_files


def _generate_all(
    pending: list[tuple[ModuleInfo, str]],
    generator: DocGenerator,
    concurrency: int,
    result: RunResult,
) -> list[tuple[str, ModuleDoc, str]]:
    done: list[tuple[str, ModuleDoc, str]] = []
    if not pending:
        return done
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="docgen") as pool:
        futures: dict[Future[ModuleDoc], tuple[ModuleInfo, str]] = {
            pool.submit(generator.generate, module): (module, key) for module, key in pending
        }
        try:
            for future in as_completed(futures):
                module, key = futures[future]
                try:
                    doc = future.result()
                except FatalGenerationError:
                    raise
                except DocGenerationError as exc:
                    result.failed[module.path] = str(exc)
                    gha.emit_annotation("error", f"doc generation failed: {exc}", file=module.path)
                    log.error("%s: %s", module.path, exc)
                    continue
                log.info("documented %s", module.path)
                done.append((module.path, doc, key))
        except FatalGenerationError:
            for future in futures:
                future.cancel()
            raise
    return done


def _source_url(settings: Settings) -> str | None:
    if not settings.repository or not settings.base_branch:
        return None
    return f"{settings.server_url}/{settings.repository}/blob/{settings.base_branch}"


def _directories_without_package(
    modules: list[ModuleInfo], crates: list[Crate], manifest: Manifest
) -> list[str]:
    """Directories that get no package or crate page now but may have one from an
    earlier run, whose files are still in the manifest. Judged on the parsed files, not
    on the documented ones, so a failed generation never deletes a page."""
    paths = {m.path for m in modules} | set(manifest.entries)
    candidates = {package_directory(p) for p in paths if language_for(p) in PACKAGE_LANGUAGES}
    # A crate's page is next to its root file, which may have had no page of its own.
    candidates |= {
        parent.as_posix()
        for p in paths
        if language_for(p) is Language.RUST
        for parent in PurePosixPath(p).parents
    }
    live = {package.directory for package in group_packages(modules)}
    return sorted(candidates - live - {crate.directory for crate in crates})


def _writable(
    packages: list[Package | Crate], out_dir: Path, workspace: Path
) -> list[Package | Crate]:
    """The packages whose page can be written, one per directory (the first wins)."""
    by_page: dict[str, Package | Crate] = {}
    for package in packages:
        by_page.setdefault(package.doc_path, package)
    return [p for page, p in by_page.items() if _may_write(out_dir / page, workspace)]


def _is_generated(page: Path) -> bool:
    try:
        return page.read_text(encoding="utf-8").startswith(GENERATED_MARKER)
    except (OSError, UnicodeDecodeError):
        return False


def _may_write(page: Path, workspace: Path) -> bool:
    """Whether a package page can go here. Unlike ``<file>.md``, ``README.md`` is a name
    people use, so a hand-written one is kept and the package goes without a page."""
    if not page.exists() or _is_generated(page):
        return True
    gha.emit_annotation(
        "warning",
        "not generated by code-to-docs, so it is kept and the package gets no page",
        file=_rel(page, workspace),
    )
    return False


class _Writer:
    """Writes a file only when its content changed, or removes one, recording it in the
    result. With ``dry_run`` it only records."""

    def __init__(self, workspace: Path, result: RunResult, *, dry_run: bool) -> None:
        self._workspace = workspace
        self._result = result
        self._dry_run = dry_run

    def __call__(self, path: Path, content: str) -> None:
        try:
            if path.read_text(encoding="utf-8") == content:
                return
        except FileNotFoundError:
            pass
        if not self._dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self._result.written.append(_rel(path, self._workspace))

    def remove(self, path: Path, out_dir: Path) -> None:
        """Delete a page, if it exists, and the directories it leaves empty."""
        if not path.exists():
            return
        if not self._dry_run:
            path.unlink()
            _prune_empty_dirs(path.parent, out_dir)
        self._result.removed.append(_rel(path, self._workspace))


def _prune_empty_dirs(directory: Path, stop: Path) -> None:
    while directory != stop and directory.is_relative_to(stop):
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def _rel(path: Path, workspace: Path) -> str:
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return path.as_posix()
