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
