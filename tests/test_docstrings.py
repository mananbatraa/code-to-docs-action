from __future__ import annotations

from code_to_docs.docgen.docstrings import parse_docstring


def test_empty() -> None:
    parsed = parse_docstring(None)
    assert parsed.summary == "" and parsed.params == {}


def test_google_style() -> None:
    parsed = parse_docstring(
        "Return a scaled copy.\n\n"
        "Longer explanation\nover two lines.\n\n"
        "Args:\n"
        "    factor (float): Multiplier applied\n        to the radius.\n"
        "    **opts: Extra options.\n\n"
        "Returns:\n    A new circle.\n\n"
        "Raises:\n    ValueError: If factor is not positive.\n\n"
        "Example:\n    >>> c.scale(2)\n    Circle(radius=2)\n"
    )
    assert parsed.summary == "Return a scaled copy."
    assert parsed.description == "Longer explanation\nover two lines."
    assert parsed.params == {
        "factor": "Multiplier applied to the radius.",
        "opts": "Extra options.",
    }
    assert parsed.returns == "A new circle."
    assert parsed.raises == ["ValueError: If factor is not positive."]
    assert parsed.example == "c.scale(2)\nCircle(radius=2)"


def test_rest_style() -> None:
    parsed = parse_docstring(
        "Do it.\n\n:param int x: the x\n:param y: the y\n"
        ":returns: result\n:raises KeyError: missing\n"
    )
    assert parsed.params == {"x": "the x", "y": "the y"}
    assert parsed.returns == "result"
    assert parsed.raises == ["KeyError: missing"]


def test_jsdoc_style() -> None:
    parsed = parse_docstring(
        "Compute the total.\n"
        "@param items - Items in the cart.\n"
        "@param {number} [discount=0] fraction off\n"
        "@returns {number} The total.\n"
        "@throws {RangeError} When discount is invalid.\n"
        "@deprecated use other\n"
        "@example\n"
        "total([], 0.5)\n"
    )
    assert parsed.summary == "Compute the total."
    assert parsed.params == {"items": "Items in the cart.", "discount": "fraction off"}
    assert parsed.returns == "The total."
    assert parsed.raises == ["RangeError: When discount is invalid."]
    assert parsed.example == "total([], 0.5)"


def test_summary_joins_wrapped_first_paragraph() -> None:
    assert parse_docstring("One\ntwo.\n\nRest.").summary == "One two."


def test_throws_without_type_and_raises_continuation() -> None:
    parsed = parse_docstring("@throws when bad\nRaises:\n    Something odd\n        continues\n")
    assert parsed.raises == ["when bad", "Something odd continues"]
