from __future__ import annotations

from code_to_docs.models import Language, Parameter, SymbolKind
from code_to_docs.parsing import parse_source
from tests.conftest import FIXTURES


def parse(src: str, path: str = "mod.py"):  # type: ignore[no-untyped-def]
    return parse_source(path, src)


def names(module) -> list[str]:  # type: ignore[no-untyped-def]
    return [s.qualified_name for s in module.walk()]


def test_fixture_module_structure() -> None:
    path = FIXTURES / "sample_project/src/geometry/shapes.py"
    module = parse(path.read_text(), "src/geometry/shapes.py")
    assert module.language is Language.PYTHON
    assert module.docstring == "Basic 2D shapes.\n\nShapes know their own area and can be scaled."
    assert names(module) == [
        "Circle",
        "Circle.radius",
        "Circle.area",
        "Circle.scale",
        "Circle._cache_key",
        "Rectangle",
        "Rectangle.__init__",
        "Rectangle.width",
        "Rectangle.height",
        "Rectangle.area",
        "total_area",
        "helper_not_exported",
    ]
    public = names(module.public_only())
    assert "Circle._cache_key" not in public
    assert "helper_not_exported" not in public  # not in __all__
    assert "Rectangle.__init__" in public


def test_function_signature_and_parameters() -> None:
    module = parse(
        "async def fetch(url: str, /, retries: int = 3, *args, timeout: float, **kw) -> bytes:\n"
        "    '''Fetch a URL.'''\n"
    )
    (fn,) = module.symbols
    assert fn.kind is SymbolKind.FUNCTION
    assert fn.is_async
    assert fn.signature == (
        "async def fetch(url: str, /, retries: int = 3, *args, timeout: float, **kw) -> bytes"
    )
    assert fn.parameters == (
        Parameter("url", "str"),
        Parameter("retries", "int", "3"),
        Parameter("*args"),
        Parameter("timeout", "float"),
        Parameter("**kw"),
    )
    assert fn.returns == "bytes"
    assert fn.docstring == "Fetch a URL."
    assert (fn.start_line, fn.end_line) == (1, 2)


def test_untyped_default_parameter() -> None:
    (fn,) = parse("def f(a, b=[1, 2]):\n    pass\n").symbols
    assert fn.parameters == (Parameter("a"), Parameter("b", None, "[1, 2]"))
    assert fn.returns is None


def test_multiline_signature_is_collapsed() -> None:
    (fn,) = parse("def f(\n    a: int,\n    b: str,\n) -> None:\n    pass\n").symbols
    assert fn.signature == "def f( a: int, b: str, ) -> None"


def test_methods_drop_receiver_but_staticmethod_keeps_first_param() -> None:
    src = (
        "class A:\n"
        "    def m(self, x): ...\n"
        "    @classmethod\n"
        "    def c(cls, y): ...\n"
        "    @staticmethod\n"
        "    def s(self_like, z): ...\n"
    )
    cls = parse(src).symbols[0]
    m, c, s = cls.children
    assert [p.name for p in m.parameters] == ["x"]
    assert [p.name for p in c.parameters] == ["y"]
    assert c.decorators == ("classmethod",)
    assert [p.name for p in s.parameters] == ["self_like", "z"]
    assert all(child.kind is SymbolKind.METHOD for child in cls.children)


def test_decorated_definition_line_range_includes_decorators() -> None:
    (fn,) = parse("\n@app.route('/x', methods=['GET'])\ndef view():\n    return 1\n").symbols
    assert fn.decorators == ("app.route('/x', methods=['GET'])",)
    assert (fn.start_line, fn.end_line) == (2, 4)


def test_class_signature_bases_and_nested_class() -> None:
    src = (
        "class Outer(Base, metaclass=Meta):\n"
        "    '''Outer doc.'''\n"
        "    class Inner:\n"
        "        def go(self): ...\n"
    )
    outer = parse(src).symbols[0]
    assert outer.signature == "class Outer(Base, metaclass=Meta)"
    assert outer.docstring == "Outer doc."
    assert names(parse(src)) == ["Outer", "Outer.Inner", "Outer.Inner.go"]


def test_docstring_variants() -> None:
    src = (
        "def a():\n    r'''Raw \\d doc.'''\n"
        "def b():\n    'single'\n"
        "def c():\n    x = 1\n    'not a docstring'\n"
        'def d():\n    # comment first\n    """After comment."""\n'
    )
    docs = [s.docstring for s in parse(src).symbols]
    assert docs == ["Raw \\d doc.", "single", None, "After comment."]


def test_docstring_is_dedented() -> None:
    src = 'def f():\n    """Title.\n\n        Indented more.\n    Back.\n    """\n'
    assert parse(src).symbols[0].docstring == "Title.\n\n    Indented more.\nBack."


def test_module_without_dunder_all_uses_underscore_rule() -> None:
    module = parse("def public(): ...\ndef _private(): ...\nclass _Hidden: ...\n")
    assert names(module.public_only()) == ["public"]


def test_dunder_all_tuple() -> None:
    module = parse("__all__ = ('b',)\ndef a(): ...\ndef b(): ...\n")
    assert names(module.public_only()) == ["b"]


def test_non_literal_dunder_all_is_ignored() -> None:
    module = parse("__all__ = make_all()\ndef a(): ...\n")
    assert names(module.public_only()) == ["a"]


def test_syntax_errors_are_tolerated() -> None:
    module = parse("def good(x: int) -> int:\n    return x\n\ndef broken(:\n    pass\n")
    assert module.has_syntax_errors
    assert "good" in names(module)


def test_empty_module() -> None:
    module = parse("")
    assert module.is_empty
    assert module.line_count == 0


def test_type_parameters_on_class() -> None:
    (cls,) = parse("class Box[T](Generic):\n    pass\n").symbols
    assert cls.signature == "class Box[T](Generic)"


def test_conditional_definitions_are_not_documented() -> None:
    module = parse("if True:\n    def hidden(): ...\n")
    assert module.symbols == ()
