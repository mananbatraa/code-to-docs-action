"""ClaudeDocGenerator against the real Anthropic SDK with a mocked HTTP transport,
so the request that would go over the wire is what gets asserted."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from code_to_docs import pipeline
from code_to_docs.config import Settings
from code_to_docs.docgen.claude import FALLBACK_BETA, ClaudeDocGenerator
from code_to_docs.docgen.prompts import SYSTEM_PROMPT
from code_to_docs.docgen.schema import ModuleDoc, ModuleOverview, SymbolBatch, output_schema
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


# --- chunking large modules -------------------------------------------------

BIG_SOURCE = "".join(f"def f{i}(x: int) -> int:\n    return x + {i}\n\n" for i in range(10))
BIG: ModuleInfo = parse_source("pkg/big.py", '"""Big."""\nimport os\n\n' + BIG_SOURCE)


def _inventory(prompt: str) -> list[str]:
    raw = prompt.split("<inventory>\n", 1)[1].split("\n</inventory>", 1)[0]
    return [item["qualified_name"] for item in json.loads(raw)]


def _symbol(name: str) -> dict[str, Any]:
    return {
        "qualified_name": name,
        "summary": f"Does {name}.",
        "description": "",
        "parameters": [],
        "returns": "",
        "raises": [],
        "example": "",
    }


def smart(*, max_inventory: int | None = None) -> Handler:
    """Answers whichever request it gets: whole module, chunk or overview. With
    ``max_inventory``, requests with more items stop at max_tokens."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        prompt = body["messages"][0]["content"]
        props = body["output_config"]["format"]["schema"]["properties"]
        if "symbols" not in props:
            out: dict[str, Any] = {"summary": "Big module.", "overview": "Start with f0."}
            return httpx2.Response(200, json=message(json.dumps(out)))
        names = _inventory(prompt)
        if max_inventory is not None and len(names) > max_inventory:
            return httpx2.Response(200, json=message('{"symbols": [', "max_tokens"))
        out = {"symbols": [_symbol(n) for n in names]}
        if "summary" in props:
            out |= {"summary": "Whole.", "overview": "Whole overview."}
        return httpx2.Response(200, json=message(json.dumps(out)))

    return handler


def _bodies(seen: list[httpx2.Request]) -> list[dict[str, Any]]:
    return [json.loads(r.content) for r in seen]


def test_small_module_uses_one_request() -> None:
    gen, seen = make_generator(smart())
    doc = gen.generate(BIG)
    assert len(seen) == 1
    assert doc.summary == "Whole."
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]


def test_large_module_is_documented_in_chunks_then_overview() -> None:
    gen, seen = make_generator(smart(), max_symbols_per_request=4)
    doc = gen.generate(BIG)

    bodies = _bodies(seen)
    assert len(bodies) == 4  # 3 chunks (4 + 4 + 2) + overview
    chunk_prompts = [b["messages"][0]["content"] for b in bodies[:3]]
    assert [_inventory(p) for p in chunk_prompts] == [
        ["f0", "f1", "f2", "f3"],
        ["f4", "f5", "f6", "f7"],
        ["f8", "f9"],
    ]
    for body in bodies[:3]:
        assert body["output_config"]["format"]["schema"] == output_schema(SymbolBatch)
    first = chunk_prompts[0]
    assert '<preamble path="pkg/big.py">\n"""Big."""\nimport os\n</preamble>' in first
    assert "def f0(x: int)" in first
    assert "def f4(x: int)" not in first  # only this chunk's source is sent
    assert 'lines="4-' in first

    overview = bodies[3]
    assert overview["output_config"]["format"]["schema"] == output_schema(ModuleOverview)
    listing = overview["messages"][0]["content"]
    assert '"summary": "Does f9."' in listing
    assert '"signature": "def f9(x: int) -> int"' in listing

    assert doc.summary == "Big module."
    assert doc.overview == "Start with f0."
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]


def test_char_budget_triggers_chunking() -> None:
    gen, seen = make_generator(smart(), max_chars_per_request=100)
    doc = gen.generate(BIG)
    assert len(seen) > 2
    assert len(doc.symbols) == 10


def test_max_tokens_splits_the_request_and_retries() -> None:
    gen, seen = make_generator(smart(max_inventory=3))
    doc = gen.generate(BIG)
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]
    sizes = [len(_inventory(b["messages"][0]["content"])) for b in _bodies(seen)[:-1]]
    # The whole module (10) runs out, then each half (5) does too and is halved again.
    assert sizes == [10, 5, 3, 2, 5, 3, 2]
    assert doc.summary == "Big module."


def test_max_tokens_on_a_single_symbol_fails() -> None:
    gen, _ = make_generator(smart(max_inventory=0))
    with pytest.raises(DocGenerationError, match="single symbol"):
        gen.generate(BIG)
    with pytest.raises(DocGenerationError, match="max-tokens"):
        gen.generate(MODULE)


def test_chunk_failure_fails_the_module() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx2.Response(500, json={"type": "error", "error": {"message": "x"}})
        return smart()(request)

    gen, _ = make_generator(handler, max_symbols_per_request=4)
    with pytest.raises(DocGenerationError, match="500"):
        gen.generate(BIG)


def test_fatal_error_in_a_chunk_is_fatal() -> None:
    gen, _ = make_generator(api_error(401), max_symbols_per_request=4)
    with pytest.raises(FatalGenerationError):
        gen.generate(BIG)


def test_chunk_settings_flow_from_settings() -> None:
    settings = Settings(
        anthropic_api_key="sk-ant-x", max_symbols_per_request=7, max_chars_per_request=5000
    )
    gen = ClaudeDocGenerator.from_settings(settings)
    assert gen.max_symbols_per_request == 7
    assert gen.max_chars_per_request == 5000


def test_chunk_schemas_are_strict() -> None:
    for model in (SymbolBatch, ModuleOverview):
        for obj in _walk_objects(output_schema(model)):
            assert obj["additionalProperties"] is False
            assert sorted(obj["required"]) == sorted(obj["properties"])


def test_chunked_module_through_the_pipeline(tmp_path: Path) -> None:
    """A large file goes through discovery, chunked generation, the cache and the
    renderer like any other: one page with every symbol and the overview."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "big.py").write_text(BIG.source, encoding="utf-8")
    gen, seen = make_generator(smart(), max_symbols_per_request=3)
    settings = Settings(workspace=tmp_path, anthropic_api_key="sk-ant-test")

    result = pipeline.run(settings, gen)
    assert result.generated == ["pkg/big.py"]
    assert len(seen) == 5  # 4 chunks + overview
    page = (tmp_path / "docs/api/pkg/big.py.md").read_text(encoding="utf-8")
    assert "Start with f0." in page
    for i in range(10):
        assert f"Does f{i}." in page

    again = pipeline.run(settings, gen)
    assert again.reused == ["pkg/big.py"]
    assert len(seen) == 5  # cached: no new requests


# --- one class too large for a request -----------------------------------------

CLASS_SOURCE = (
    '"""Client."""\nimport json\n\n\nclass Client:\n    """HTTP client."""\n\n'
    + "".join(f"    def m{i}(self) -> int:\n        return {i}\n\n" for i in range(8))
    + "\ndef helper() -> None:\n    pass\n"
)
CLASS_MODULE: ModuleInfo = parse_source("pkg/client.py", CLASS_SOURCE)
CLASS_NAMES = ["Client", *(f"Client.m{i}" for i in range(8)), "helper"]


def test_huge_class_is_documented_in_slices() -> None:
    gen, seen = make_generator(smart(), max_symbols_per_request=4)
    doc = gen.generate(CLASS_MODULE)

    assert [s.qualified_name for s in doc.symbols] == CLASS_NAMES
    prompts = [b["messages"][0]["content"] for b in _bodies(seen)[:-1]]
    assert [_inventory(p) for p in prompts] == [
        ["Client", "Client.m0", "Client.m1", "Client.m2"],
        ["Client.m3", "Client.m4", "Client.m5", "Client.m6"],
        ["Client.m7", "helper"],
    ]
    for prompt in prompts:
        # Every slice sees the class header, and is told the class is split.
        assert '"""HTTP client."""' in prompt
        assert "The class `Client` is too large for one request" in prompt
    assert "def m3" not in prompts[0] and "def m3" in prompts[1]
    assert "context only" not in prompts[0]
    assert "context only, documented in another part" in prompts[1]
    assert doc.summary == "Big module."


def test_whole_symbol_chunks_get_no_slice_note() -> None:
    gen, seen = make_generator(smart(), max_symbols_per_request=4)
    gen.generate(BIG)
    for body in _bodies(seen)[:-1]:
        assert "so this part holds only" not in body["messages"][0]["content"]


def test_max_tokens_halves_a_lone_class_down_to_members() -> None:
    """A module that is one class: the whole-module request runs out of tokens, and
    halving cuts between the class's methods instead of giving up."""
    source = "class Client:\n" + "".join(
        f"    def m{i}(self) -> int:\n        return {i}\n\n" for i in range(6)
    )
    module = parse_source("pkg/one.py", source)
    gen, seen = make_generator(smart(max_inventory=2))
    doc = gen.generate(module)

    assert [s.qualified_name for s in doc.symbols] == [
        "Client",
        *(f"Client.m{i}" for i in range(6)),
    ]
    answered = [
        _inventory(b["messages"][0]["content"])
        for b in _bodies(seen)
        if "symbols" in b["output_config"]["format"]["schema"]["properties"]
    ]
    assert max(len(i) for i in answered) == 7  # the first, whole-module attempt
    documented = [n for i in answered if len(i) <= 2 for n in i]
    assert sorted(documented) == sorted(s.qualified_name for s in module.walk())


# --- concurrent chunks -------------------------------------------------------


class InFlight:
    """Counts requests in flight inside a mock transport handler."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def __enter__(self) -> None:
        with self._lock:
            self.active += 1
            self.peak = max(self.peak, self.active)

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self.active -= 1


def test_chunks_of_one_module_run_concurrently() -> None:
    """Five chunks, three slots: the first three requests can only all get past the
    barrier if they are in flight at the same time; the peak never exceeds three."""
    barrier = threading.Barrier(3, timeout=5)
    flight = InFlight()
    lock = threading.Lock()
    count = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal count
        with flight:
            with lock:
                count += 1
                mine = count
            if mine <= 3:
                barrier.wait()
            else:
                time.sleep(0.01)
            return smart()(request)

    gen, seen = make_generator(handler, max_symbols_per_request=2, max_concurrency=3)
    doc = gen.generate(BIG)
    assert len(seen) == 6  # 5 chunks + overview
    assert flight.peak == 3
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]


def test_concurrent_chunks_keep_source_order() -> None:
    """The first chunk answers last; symbols still come back in source order and the
    overview is requested only after every chunk is done."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        is_chunk = "symbols" in body["output_config"]["format"]["schema"]["properties"]
        if is_chunk and "f0" in _inventory(body["messages"][0]["content"]):
            time.sleep(0.1)
        return smart()(request)

    gen, seen = make_generator(handler, max_symbols_per_request=3, max_concurrency=4)
    doc = gen.generate(BIG)
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]
    last = json.loads(seen[-1].content)
    assert last["output_config"]["format"]["schema"] == output_schema(ModuleOverview)


def test_concurrent_halves_after_max_tokens() -> None:
    gen, seen = make_generator(smart(max_inventory=3), max_concurrency=4)
    doc = gen.generate(BIG)
    assert [s.qualified_name for s in doc.symbols] == [f"f{i}" for i in range(10)]
    sizes = sorted(len(_inventory(b["messages"][0]["content"])) for b in _bodies(seen)[:-1])
    assert sizes == sorted([10, 5, 3, 2, 5, 3, 2])


def test_concurrent_chunk_failure_fails_the_module() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if "f4" in _inventory(body["messages"][0]["content"]):
            return httpx2.Response(500, json={"type": "error", "error": {"message": "x"}})
        return smart()(request)

    gen, seen = make_generator(handler, max_symbols_per_request=2, max_concurrency=2)
    with pytest.raises(DocGenerationError, match="500"):
        gen.generate(BIG)
    # No overview request is made for a failed module.
    for body in _bodies(seen):
        assert "symbols" in body["output_config"]["format"]["schema"]["properties"]


def test_fatal_error_wins_over_a_concurrent_chunk_error() -> None:
    """Chunk 1 fails with a 500 (slowly, so chunk 2 is already running) and chunk 2
    with a 401: the run must still stop, so the fatal error is the one raised."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        names = _inventory(json.loads(request.content)["messages"][0]["content"])
        if "f0" in names:
            time.sleep(0.1)
            return httpx2.Response(500, json={"type": "error", "error": {"message": "x"}})
        if "f2" in names:
            return api_error(401)(request)
        return smart()(request)

    gen, _ = make_generator(handler, max_symbols_per_request=2, max_concurrency=2)
    with pytest.raises(FatalGenerationError):
        gen.generate(BIG)


def test_max_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_concurrency"):
        make_generator(ok, max_concurrency=0)


def test_max_concurrency_flows_from_settings() -> None:
    settings = Settings(anthropic_api_key="sk-ant-x", max_concurrency=6)
    assert ClaudeDocGenerator.from_settings(settings).max_concurrency == 6


def test_modules_and_chunks_share_one_request_budget(tmp_path: Path) -> None:
    """Three large modules, each in several chunks, with max-concurrency 2: module
    workers and chunk workers together never have more than two requests open."""
    (tmp_path / "pkg").mkdir()
    for name in ("a", "b", "c"):
        (tmp_path / "pkg" / f"{name}.py").write_text(BIG.source, encoding="utf-8")
    flight = InFlight()

    def handler(request: httpx2.Request) -> httpx2.Response:
        with flight:
            time.sleep(0.02)
            return smart()(request)

    gen, seen = make_generator(handler, max_symbols_per_request=3, max_concurrency=2)
    settings = Settings(workspace=tmp_path, anthropic_api_key="sk-ant-test", max_concurrency=2)
    result = pipeline.run(settings, gen)

    assert result.generated == ["pkg/a.py", "pkg/b.py", "pkg/c.py"]
    assert len(seen) == 15  # 3 x (4 chunks + overview)
    assert flight.peak == 2
