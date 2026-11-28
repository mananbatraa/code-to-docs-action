from __future__ import annotations

from code_to_docs.docgen import DocstringDocGenerator
from code_to_docs.parsing import parse_source
from tests.conftest import FIXTURES


def test_offline_generator_uses_docstrings() -> None:
    src = (FIXTURES / "sample_project/src/geometry/shapes.py").read_text()
    module = parse_source("shapes.py", src).public_only()
    doc = DocstringDocGenerator().generate(module)
    assert doc.summary == "Basic 2D shapes."
    assert doc.overview == "Shapes know their own area and can be scaled."
    docs = doc.by_name()
    assert set(docs) == {s.qualified_name for s in module.walk()}
    scale = docs["Circle.scale"]
    assert scale.summary == "Return a scaled copy."
    assert [(p.name, p.description) for p in scale.parameters] == [
        ("factor", "Multiplier applied to the radius.")
    ]
    assert scale.raises == ["ValueError: If factor is not positive."]
    assert docs["total_area"].example == "total_area(Circle(1), Rectangle(2, 3))"
    assert docs["Rectangle.area"].summary == ""


def test_offline_generator_matches_ts_optional_params() -> None:
    src = "/** F.\n * @param a - the a\n */\nexport function f(a?: string) {}\n"
    doc = DocstringDocGenerator().generate(parse_source("x.ts", src))
    assert doc.symbols[0].parameters[0].name == "a"


def test_fingerprint_is_stable() -> None:
    assert DocstringDocGenerator().fingerprint == DocstringDocGenerator().fingerprint
