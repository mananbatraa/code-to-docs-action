from __future__ import annotations

import json
from pathlib import Path

from code_to_docs.cache import MANIFEST_VERSION, Manifest, content_key
from code_to_docs.docgen.schema import ModuleDoc

DOC = ModuleDoc(summary="s", overview="o", symbols=[])


def test_content_key_depends_on_every_input() -> None:
    base = content_key("src", "fp", include_private=False)
    assert base == content_key("src", "fp", include_private=False)
    assert base != content_key("src2", "fp", include_private=False)
    assert base != content_key("src", "fp2", include_private=False)
    assert base != content_key("src", "fp", include_private=True)
    assert base != content_key("src", "fp", include_private=False, extractor_version=1)
    # Field boundaries matter: ("ab", "c") must not collide with ("a", "bc").
    assert content_key("c", "ab", include_private=False) != content_key(
        "bc", "a", include_private=False
    )


def test_roundtrip(tmp_path: Path) -> None:
    manifest = Manifest()
    manifest.put("b.py", "k2", DOC)
    manifest.put("a.py", "k1", DOC)
    path = tmp_path / "m.json"
    path.write_text(manifest.to_json())
    loaded = Manifest.load(path)
    assert loaded.lookup("a.py", "k1") == DOC
    assert loaded.lookup("a.py", "other") is None
    assert loaded.lookup("missing.py", "k1") is None
    assert list(json.loads(path.read_text())["modules"]) == ["a.py", "b.py"]


def test_drop() -> None:
    manifest = Manifest()
    manifest.put("a.py", "k", DOC)
    manifest.drop("a.py")
    manifest.drop("never-there.py")
    assert manifest.entries == {}


def test_missing_corrupt_or_foreign_manifests_are_empty(tmp_path: Path) -> None:
    assert Manifest.load(tmp_path / "none.json").entries == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert Manifest.load(bad).entries == {}
    bad.write_text(json.dumps({"version": MANIFEST_VERSION + 1, "modules": {}}))
    assert Manifest.load(bad).entries == {}
    bad.write_text(json.dumps([1, 2]))
    assert Manifest.load(bad).entries == {}


def test_invalid_entries_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(
        json.dumps(
            {
                "version": MANIFEST_VERSION,
                "modules": {
                    "ok.py": {"key": "k", "doc": DOC.model_dump()},
                    "nokey.py": {"doc": DOC.model_dump()},
                    "baddoc.py": {"key": "k", "doc": {"summary": 1}},
                    "notdict.py": "x",
                },
            }
        )
    )
    assert list(Manifest.load(path).entries) == ["ok.py"]
