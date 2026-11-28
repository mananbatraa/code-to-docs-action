from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from code_to_docs.config import Settings
from code_to_docs.docgen.schema import ModuleDoc, ParameterDoc, SymbolDoc
from code_to_docs.errors import DocGenerationError
from code_to_docs.models import ModuleInfo

FIXTURES = Path(__file__).parent / "fixtures"


class FakeGenerator:
    """Deterministic stand-in for the model: documents every symbol it is given."""

    def __init__(self, fingerprint: str = "fake:v1") -> None:
        self._fingerprint = fingerprint
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}
        self._lock = threading.Lock()

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def generate(self, module: ModuleInfo) -> ModuleDoc:
        with self._lock:
            self.calls.append(module.path)
        if module.path in self.fail:
            raise self.fail[module.path]
        return ModuleDoc(
            summary=f"Summary of {module.path}.",
            overview="Overview text.",
            symbols=[
                SymbolDoc(
                    qualified_name=s.qualified_name,
                    summary=f"Does {s.name}.",
                    description="",
                    parameters=[
                        ParameterDoc(
                            name=p.name.lstrip("*.").rstrip("?"), description=f"The {p.name}."
                        )
                        for p in s.parameters
                    ],
                    returns="",
                    raises=[],
                    example="",
                )
                for s in module.walk()
            ],
        )


@pytest.fixture
def sample_project(tmp_path: Path) -> Path:
    dest = tmp_path / "repo"
    shutil.copytree(FIXTURES / "sample_project", dest)
    return dest


@pytest.fixture
def fake_generator() -> FakeGenerator:
    return FakeGenerator()


@pytest.fixture
def make_settings(sample_project: Path) -> Callable[..., Settings]:
    def factory(**overrides: object) -> Settings:
        base = Settings(workspace=sample_project, offline=True)
        import dataclasses

        return dataclasses.replace(base, **overrides)  # type: ignore[arg-type]

    return factory


__all__ = ["FIXTURES", "DocGenerationError", "FakeGenerator"]
