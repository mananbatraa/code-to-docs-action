"""ClaudeDocGenerator against the real Anthropic SDK with a mocked HTTP transport,
so the request that would go over the wire is what gets asserted."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from code_to_docs.config import Settings
from code_to_docs.docgen.claude import FALLBACK_BETA, ClaudeDocGenerator
from code_to_docs.docgen.prompts import SYSTEM_PROMPT
from code_to_docs.docgen.schema import ModuleDoc, output_schema
from code_to_docs.errors import DocGenerationError, FatalGenerationError
from code_to_docs.models import ModuleInfo
from code_to_docs.parsing import parse_source
from tests.conftest import FakeGenerator

MODULE: ModuleInfo = parse_source("pkg/m.py", "def add(a: int, b: int) -> int:\n    return a + b\n")
GOOD_DOC = FakeGenerator().generate(MODULE)


def message(text: str, stop_reason: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 34},
    }


Handler = Callable[[httpx2.Request], httpx2.Response]


def make_generator(handler: Handler, **kw: Any) -> tuple[ClaudeDocGenerator, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = anthropic.Anthropic(
        api_key="sk-ant-test",
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(record)),
    )
    return ClaudeDocGenerator(client, model="claude-opus-5-5", **kw), seen


def ok(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, json=message(GOOD_DOC.model_dump_json()))


def test_success_and_wire_request() -> None:
    gen, seen = make_generator(ok, effort="high", max_tokens=8000)
    doc = gen.generate(MODULE)
    assert doc == GOOD_DOC

    (request,) = seen
    assert request.url.path == "/v1/messages"
    assert FALLBACK_BETA in request.headers["anthropic-beta"]
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 8000
    assert body["system"] == SYSTEM_PROMPT
    assert body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": output_schema()}
    assert "thinking" not in body  # always adaptive on this model; effort is the control
    prompt = body["messages"][0]["content"]
    assert '"qualified_name": "add"' in prompt
    assert "def add(a: int, b: int) -> int:" in prompt
    assert '<source path="pkg/m.py">' in prompt


def test_fallbacks_can_be_disabled() -> None:
    gen, seen = make_generator(ok, use_fallbacks=False)
    gen.generate(MODULE)
    body = json.loads(seen[0].content)
    assert "fallbacks" not in body
    assert FALLBACK_BETA not in seen[0].headers.get("anthropic-beta", "")


def test_fingerprint_changes_with_model_and_effort() -> None:
    a, _ = make_generator(ok, effort="low")
    b, _ = make_generator(ok, effort="high")
    assert a.fingerprint != b.fingerprint
    assert "claude-opus-5-5" in a.fingerprint


@pytest.mark.parametrize(
    ("stop_reason", "match"),
    [("refusal", "declined"), ("max_tokens", "max-tokens")],
)
def test_bad_stop_reasons(stop_reason: str, match: str) -> None:
    gen, _ = make_generator(lambda r: httpx2.Response(200, json=message("{}", stop_reason)))
    with pytest.raises(DocGenerationError, match=match):
        gen.generate(MODULE)


def test_output_not_matching_schema() -> None:
    gen, _ = make_generator(lambda r: httpx2.Response(200, json=message('{"summary": 1}')))
    with pytest.raises(DocGenerationError, match="did not match the schema"):
        gen.generate(MODULE)


def api_error(status: int, message_text: str = "boom") -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": "x", "message": message_text}}
        )

    return handler


@pytest.mark.parametrize("status", [401, 403, 404])
def test_fatal_errors(status: int) -> None:
    gen, _ = make_generator(api_error(status))
    with pytest.raises(FatalGenerationError):
        gen.generate(MODULE)


def test_rate_limit_is_per_module_failure() -> None:
    gen, _ = make_generator(api_error(429))
    with pytest.raises(DocGenerationError, match="rate limited") as info:
        gen.generate(MODULE)
    assert not isinstance(info.value, FatalGenerationError)


def test_bad_request_message_is_surfaced() -> None:
    gen, _ = make_generator(api_error(400, "prompt is too long"))
    with pytest.raises(DocGenerationError, match="400: prompt is too long"):
        gen.generate(MODULE)


def test_server_error() -> None:
    gen, _ = make_generator(api_error(500))
    with pytest.raises(DocGenerationError, match="500"):
        gen.generate(MODULE)


def test_connection_error() -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    gen, _ = make_generator(fail)
    with pytest.raises(DocGenerationError, match="could not reach"):
        gen.generate(MODULE)


def test_from_settings() -> None:
    settings = Settings(
        anthropic_api_key="sk-ant-x",
        model="claude-opus-5-5",
        effort="low",
        max_tokens=4096,
        max_retries=7,
    )
    gen = ClaudeDocGenerator.from_settings(settings)
    assert gen.model == "claude-opus-5-5"
    assert gen.effort == "low"
    assert gen.max_tokens == 4096


def _walk_objects(schema: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            found.append(schema)
        for value in schema.values():
            found += _walk_objects(value)
    elif isinstance(schema, list):
        for value in schema:
            found += _walk_objects(value)
    return found


def test_schema_is_strict() -> None:
    """Structured outputs need closed objects with every property required."""
    objects = _walk_objects(output_schema())
    assert len(objects) == 3  # ModuleDoc, SymbolDoc, ParameterDoc
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert sorted(obj["required"]) == sorted(obj["properties"])


def test_schema_roundtrip() -> None:
    assert ModuleDoc.model_validate_json(GOOD_DOC.model_dump_json()) == GOOD_DOC
