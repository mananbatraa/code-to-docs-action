"""The generator interface the pipeline depends on."""

from __future__ import annotations

from typing import Protocol

from code_to_docs.docgen.schema import ModuleDoc
from code_to_docs.models import ModuleInfo


class DocGenerator(Protocol):
    """Produces prose for one module. Implementations must be thread-safe."""

    @property
    def fingerprint(self) -> str:
        """Identifies the generator configuration. Cached docs are reused only when
        both the source and this fingerprint are unchanged."""
        ...

    def generate(self, module: ModuleInfo) -> ModuleDoc: ...


class CheckOnlyGenerator:
    """Stands in for a real generator in check mode: it has the fingerprint, so
    cached docs are recognised, but it never generates."""

    def __init__(self, fingerprint: str) -> None:
        self._fingerprint = fingerprint

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def generate(self, module: ModuleInfo) -> ModuleDoc:
        raise RuntimeError(f"check mode does not generate docs ({module.path})")
