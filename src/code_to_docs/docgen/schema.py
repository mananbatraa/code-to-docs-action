"""The structured output contract between the model and the renderer.

The model returns prose only. Names, signatures, parameter types and defaults come
from the parser, so a model mistake can make a description wrong but can never
invent an API that does not exist: the renderer drops entries whose
``qualified_name`` does not match an extracted symbol.

Every field is required (empty string / empty list when not applicable) because
structured outputs need ``additionalProperties: false`` and a full ``required`` list.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ParameterDoc(_Strict):
    name: str = Field(description="Parameter name exactly as in the signature, without * or ?.")
    description: str = Field(description="What the parameter controls, one or two sentences.")


class SymbolDoc(_Strict):
    qualified_name: str = Field(
        description="Exact qualified name from the symbol inventory, e.g. 'Cart.add_item'."
    )
    summary: str = Field(description="One sentence: what it does / what it represents.")
    description: str = Field(
        description="Markdown details: behaviour, edge cases, side effects. No headings. "
        "Empty string if the summary says it all."
    )
    parameters: list[ParameterDoc] = Field(
        description="One entry per documented parameter, in signature order."
    )
    returns: str = Field(description="What is returned. Empty string if nothing.")
    raises: list[str] = Field(
        description="Errors raised or thrown on purpose, e.g. 'ValueError: if qty < 1'."
    )
    example: str = Field(
        description="A short usage example as plain code without fences, or empty string."
    )


class ModuleDoc(_Strict):
    summary: str = Field(description="One sentence describing the module's purpose.")
    overview: str = Field(
        description="Markdown paragraph(s): how the pieces fit together and when to use them. "
        "No headings."
    )
    symbols: list[SymbolDoc] = Field(description="One entry per symbol in the inventory.")

    def by_name(self) -> dict[str, SymbolDoc]:
        return {s.qualified_name: s for s in self.symbols}


class SymbolBatch(_Strict):
    """Response to one chunk of a large module: symbol entries only."""

    symbols: list[SymbolDoc] = Field(description="One entry per symbol in the inventory.")


class ModuleOverview(_Strict):
    """Response to the final request for a chunked module: the module-level prose,
    written from the symbol summaries of every chunk."""

    summary: str = Field(description="One sentence describing the module's purpose.")
    overview: str = Field(
        description="Markdown paragraph(s): how the pieces fit together and when to use them. "
        "No headings."
    )


def output_schema(model: type[BaseModel] = ModuleDoc) -> dict[str, Any]:
    """JSON schema for ``output_config.format`` (descriptions guide the model)."""
    return model.model_json_schema()
