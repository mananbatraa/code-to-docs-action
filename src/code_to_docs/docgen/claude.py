"""Doc generation with the Claude API, using structured outputs."""

from __future__ import annotations

import logging
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from code_to_docs.config import Settings
from code_to_docs.docgen.chunking import Chunk, plan_chunks
from code_to_docs.docgen.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_chunk_prompt,
    build_overview_prompt,
    build_user_prompt,
)
from code_to_docs.docgen.schema import (
    ModuleDoc,
    ModuleOverview,
    SymbolBatch,
    SymbolDoc,
    output_schema,
)
from code_to_docs.errors import DocGenerationError, FatalGenerationError
from code_to_docs.models import ModuleInfo

log = logging.getLogger(__name__)

# If a safety classifier declines a request, the API re-runs it on a fallback model
# inside the same call instead of returning a refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

DEFAULT_MAX_SYMBOLS_PER_REQUEST = 40
DEFAULT_MAX_CHARS_PER_REQUEST = 80_000

_Doc = TypeVar("_Doc", bound=BaseModel)


class _OutOfTokensError(DocGenerationError):
    """The response stopped at ``max_tokens``; the request may succeed if split."""


class ClaudeDocGenerator:
    """One Messages API request per module, or several for a large one.

    Each response is constrained by ``output_config.format`` to a JSON schema
    (:class:`ModuleDoc` for a whole module), then validated again with pydantic.

    A module over ``max_symbols_per_request`` symbols or ``max_chars_per_request``
    characters of source is documented in chunks of whole top-level symbols
    (:mod:`code_to_docs.docgen.chunking`), followed by one small request that writes
    the module summary and overview from the chunk results. A request that still
    stops at ``max_tokens`` is split in half and retried, down to a single symbol.

    The SDK client is thread-safe, so one instance serves every worker thread.
    """

    def __init__(
        self,
        client: anthropic.Anthropic,
        *,
        model: str,
        effort: str = "medium",
        max_tokens: int = 16_000,
        max_symbols_per_request: int = DEFAULT_MAX_SYMBOLS_PER_REQUEST,
        max_chars_per_request: int = DEFAULT_MAX_CHARS_PER_REQUEST,
        use_fallbacks: bool = True,
    ) -> None:
        self._client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.max_symbols_per_request = max_symbols_per_request
        self.max_chars_per_request = max_chars_per_request
        self.use_fallbacks = use_fallbacks

    @classmethod
    def from_settings(cls, settings: Settings) -> ClaudeDocGenerator:
        client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key,
            max_retries=settings.max_retries,
            timeout=settings.request_timeout,
        )
        return cls(
            client,
            model=settings.model,
            effort=settings.effort,
            max_tokens=settings.max_tokens,
            max_symbols_per_request=settings.max_symbols_per_request,
            max_chars_per_request=settings.max_chars_per_request,
        )

    @property
    def fingerprint(self) -> str:
        return claude_fingerprint(self.model, self.effort)

    def request_params(self, module: ModuleInfo) -> dict[str, Any]:
        """The request that documents ``module`` in one go."""
        return self._params(build_user_prompt(module), ModuleDoc)

    def generate(self, module: ModuleInfo) -> ModuleDoc:
        chunks = plan_chunks(
            module,
            max_symbols=self.max_symbols_per_request,
            max_chars=self.max_chars_per_request,
        )
        if len(chunks) == 1:
            try:
                return self._request(module.path, self.request_params(module), ModuleDoc)
            except _OutOfTokensError:
                halves = chunks[0].split()
                if halves is None:
                    raise
                log.info("%s: response hit max-tokens; documenting in parts", module.path)
                chunks = list(halves)

        log.info("%s: documenting in %d part(s)", module.path, len(chunks))
        symbols: list[SymbolDoc] = []
        for chunk in chunks:
            symbols += self._document_chunk(module, chunk)
        overview = self._request(
            module.path,
            self._params(build_overview_prompt(module, symbols), ModuleOverview),
            ModuleOverview,
        )
        return ModuleDoc(summary=overview.summary, overview=overview.overview, symbols=symbols)

    def _document_chunk(self, module: ModuleInfo, chunk: Chunk) -> list[SymbolDoc]:
        params = self._params(build_chunk_prompt(module, chunk), SymbolBatch)
        try:
            return self._request(module.path, params, SymbolBatch).symbols
        except _OutOfTokensError:
            halves = chunk.split()
            if halves is None:
                raise
            log.info(
                "%s: lines %d-%d hit max-tokens; splitting",
                module.path,
                chunk.first_line,
                chunk.last_line,
            )
            return self._document_chunk(module, halves[0]) + self._document_chunk(module, halves[1])

    def _params(self, prompt: str, response_model: type[BaseModel]) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": output_schema(response_model)},
            },
        }
        if self.use_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _request(self, path: str, params: dict[str, Any], response_model: type[_Doc]) -> _Doc:
        try:
            response = self._client.beta.messages.create(**params)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise FatalGenerationError(
                f"Claude API rejected the credentials ({exc.status_code}); "
                "check the anthropic-api-key input"
            ) from exc
        except anthropic.NotFoundError as exc:
            raise FatalGenerationError(
                f"model '{self.model}' was not found or is not available to this key"
            ) from exc
        except anthropic.RateLimitError as exc:
            raise DocGenerationError(
                "rate limited by the Claude API after retries; lower max-concurrency"
            ) from exc
        except anthropic.APIStatusError as exc:
            raise DocGenerationError(
                f"Claude API error {exc.status_code}: {_error_message(exc)}"
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise DocGenerationError(f"could not reach the Claude API: {exc}") from exc

        stop = response.stop_reason
        if stop == "refusal":
            raise DocGenerationError("the model declined to document this file")
        if stop == "max_tokens":
            raise _OutOfTokensError(
                f"response hit max-tokens ({self.max_tokens}) even for a single symbol; "
                "raise max-tokens"
            )

        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            doc = response_model.model_validate_json(text)
        except ValidationError as exc:
            raise DocGenerationError(f"model output did not match the schema: {exc}") from exc

        usage = response.usage
        log.debug("%s: %s input / %s output tokens", path, usage.input_tokens, usage.output_tokens)
        return doc


def claude_fingerprint(model: str, effort: str) -> str:
    """Cache fingerprint of a Claude configuration; also used by check mode, which
    needs to recognise cached docs without being able to call the API."""
    return f"claude:{model}:{effort}:prompt-v{PROMPT_VERSION}"


def _error_message(exc: anthropic.APIStatusError) -> str:
    body = exc.body
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return str(error["message"])
    return str(exc.message)
