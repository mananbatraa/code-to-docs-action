"""Manifest of generated docs, committed next to them.

It stores, per source file, a content key and the model's structured output. On the
next run a file whose key is unchanged reuses the stored output instead of calling
the model, which keeps runs on large repositories cheap and makes unchanged pages
render identically (no noisy diffs).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from code_to_docs.docgen.schema import ModuleDoc
from code_to_docs.parsing import EXTRACTOR_VERSION

log = logging.getLogger(__name__)

MANIFEST_FILENAME = ".code-to-docs.json"
MANIFEST_VERSION = 1


def content_key(
    source: str,
    fingerprint: str,
    *,
    include_private: bool,
    extractor_version: int = EXTRACTOR_VERSION,
) -> str:
    """Cache key of one module's docs: changes when the source, the generator
    configuration, the visibility setting or the parsers' output format changes."""
    digest = hashlib.sha256()
    parts = (
        fingerprint,
        "private" if include_private else "public",
        f"extractor-v{extractor_version}",
        source,
    )
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


@dataclass
class ManifestEntry:
    key: str
    doc: ModuleDoc


@dataclass
class Manifest:
    entries: dict[str, ManifestEntry] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Manifest:
        """Load a manifest; a missing or unreadable one is treated as empty."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("ignoring unreadable manifest %s: %s", path, exc)
            return cls()
        if not isinstance(raw, dict) or raw.get("version") != MANIFEST_VERSION:
            log.info("manifest %s has another format version; regenerating everything", path)
            return cls()
        entries: dict[str, ManifestEntry] = {}
        modules = raw.get("modules")
        if isinstance(modules, dict):
            for source_path, item in modules.items():
                entry = _entry(item)
                if entry is not None:
                    entries[source_path] = entry
        return cls(entries)

    def lookup(self, source_path: str, key: str) -> ModuleDoc | None:
        entry = self.entries.get(source_path)
        return entry.doc if entry is not None and entry.key == key else None

    def put(self, source_path: str, key: str, doc: ModuleDoc) -> None:
        self.entries[source_path] = ManifestEntry(key=key, doc=doc)

    def drop(self, source_path: str) -> None:
        self.entries.pop(source_path, None)

    def to_json(self) -> str:
        data: dict[str, Any] = {
            "version": MANIFEST_VERSION,
            "modules": {
                path: {"key": entry.key, "doc": entry.doc.model_dump(mode="json")}
                for path, entry in sorted(self.entries.items())
            },
        }
        return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def _entry(item: object) -> ManifestEntry | None:
    if not isinstance(item, dict) or not isinstance(item.get("key"), str):
        return None
    try:
        return ManifestEntry(key=item["key"], doc=ModuleDoc.model_validate(item.get("doc")))
    except ValidationError:
        return None
