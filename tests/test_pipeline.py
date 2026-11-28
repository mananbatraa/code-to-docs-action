from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from code_to_docs.cache import MANIFEST_FILENAME
from code_to_docs.config import Settings
from code_to_docs.errors import DocGenerationError, FatalGenerationError
from code_to_docs.pipeline import run
from tests.conftest import FakeGenerator

SettingsFactory = Callable[..., Settings]

EXPECTED_MODULES = ["src/geometry/shapes.py", "web/cart.ts", "web/util.js"]


def test_first_run_documents_public_modules(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    result = run(make_settings(), fake_generator)
    assert result.generated == EXPECTED_MODULES
    assert result.reused == []
    assert sorted(fake_generator.calls) == EXPECTED_MODULES
    assert result.skipped == {
        "src/geometry/__init__.py": "no public symbols",
        "src/geometry/_internal.py": "no public symbols",
    }
    out = sample_project / "docs/api"
    assert sorted(result.written) == sorted(
        [f"docs/api/{p}.md" for p in EXPECTED_MODULES]
        + ["docs/api/README.md", f"docs/api/{MANIFEST_FILENAME}"]
    )
    shapes = (out / "src/geometry/shapes.py.md").read_text()
    assert "Does scale." in shapes
    assert "_cache_key" not in shapes
    index = (out / "README.md").read_text()
    assert "[`web/cart.ts`](web/cart.ts.md)" in index
    manifest = json.loads((out / MANIFEST_FILENAME).read_text())
    assert sorted(manifest["modules"]) == EXPECTED_MODULES


def test_second_run_is_fully_cached_and_writes_nothing(
    make_settings: SettingsFactory, fake_generator: FakeGenerator
) -> None:
    run(make_settings(), fake_generator)
    fake_generator.calls.clear()
    result = run(make_settings(), fake_generator)
    assert fake_generator.calls == []
    assert result.reused == EXPECTED_MODULES
    assert result.written == []


def test_only_changed_files_are_regenerated(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(), fake_generator)
    fake_generator.calls.clear()
    cart = sample_project / "web/cart.ts"
    cart.write_text(cart.read_text() + "\nexport function extra(): void {}\n")
    result = run(make_settings(), fake_generator)
    assert fake_generator.calls == ["web/cart.ts"]
    assert result.generated == ["web/cart.ts"]
    assert "extra" in (sample_project / "docs/api/web/cart.ts.md").read_text()


def test_generator_fingerprint_change_invalidates_cache(
    make_settings: SettingsFactory, fake_generator: FakeGenerator
) -> None:
    run(make_settings(), fake_generator)
    other = FakeGenerator(fingerprint="fake:v2")
    result = run(make_settings(), other)
    assert result.generated == EXPECTED_MODULES


def test_deleted_source_removes_its_docs(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(), fake_generator)
    (sample_project / "src/geometry/shapes.py").unlink()
    result = run(make_settings(), fake_generator)
    assert result.removed == ["docs/api/src/geometry/shapes.py.md"]
    assert not (sample_project / "docs/api/src").exists()  # empty dirs pruned
    manifest = json.loads((sample_project / f"docs/api/{MANIFEST_FILENAME}").read_text())
    assert "src/geometry/shapes.py" not in manifest["modules"]
    assert "shapes.py" not in (sample_project / "docs/api/README.md").read_text()


def test_failed_module_keeps_previous_prose(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    """Signatures stay current; the last good prose is reused until a retry succeeds."""
    run(make_settings(), fake_generator)
    page = sample_project / "docs/api/web/cart.ts.md"
    cart = sample_project / "web/cart.ts"
    cart.write_text(cart.read_text() + "\nexport function extra(): void {}\n")
    fake_generator.fail["web/cart.ts"] = DocGenerationError("model said no")
    result = run(make_settings(), fake_generator)
    assert result.failed == {"web/cart.ts": "model said no"}
    text = page.read_text()
    assert "Does total." in text
    assert "function extra(): void" in text
    # Next run retries it, since the manifest still holds the old key.
    del fake_generator.fail["web/cart.ts"]
    result = run(make_settings(), fake_generator)
    assert result.generated == ["web/cart.ts"]


def test_failed_new_module_is_simply_missing(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    fake_generator.fail["web/util.js"] = DocGenerationError("nope")
    result = run(make_settings(), fake_generator)
    assert "web/util.js" in result.failed
    assert not (sample_project / "docs/api/web/util.js.md").exists()
    assert result.generated == ["src/geometry/shapes.py", "web/cart.ts"]


def test_fatal_error_stops_the_run(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    fake_generator.fail["src/geometry/shapes.py"] = FatalGenerationError("bad key")
    with pytest.raises(FatalGenerationError):
        run(make_settings(max_concurrency=1), fake_generator)
    assert not (sample_project / "docs/api/README.md").exists()


def test_large_files_are_skipped(
    make_settings: SettingsFactory, fake_generator: FakeGenerator
) -> None:
    result = run(make_settings(max_file_bytes=400), fake_generator)
    assert "larger than max-file-bytes" in result.skipped["src/geometry/shapes.py"]
    assert "src/geometry/shapes.py" not in fake_generator.calls


def test_unreadable_file_is_skipped(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    (sample_project / "web/bad.js").write_bytes(b"\xff\xfe\x00 not utf8")
    result = run(make_settings(), fake_generator)
    assert result.skipped["web/bad.js"].startswith("unreadable")


def test_include_private(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    result = run(make_settings(include_private=True), fake_generator)
    assert "src/geometry/_internal.py" in result.generated
    assert "_cache_key" in (sample_project / "docs/api/src/geometry/shapes.py.md").read_text()


def test_source_links_when_repository_known(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(repository="o/r", base_branch="main"), fake_generator)
    page = (sample_project / "docs/api/web/cart.ts.md").read_text()
    assert "https://github.com/o/r/blob/main/web/cart.ts#L" in page


def test_custom_output_dir(
    make_settings: SettingsFactory, fake_generator: FakeGenerator, sample_project: Path
) -> None:
    run(make_settings(output_dir="reference"), fake_generator)
    assert (sample_project / "reference/README.md").exists()


def test_empty_repository(tmp_path: Path, fake_generator: FakeGenerator) -> None:
    result = run(Settings(workspace=tmp_path, offline=True), fake_generator)
    assert result.documented == 0
    assert "_No documented modules yet._" in (tmp_path / "docs/api/README.md").read_text()
