"""Doc generation with the Claude API, using structured outputs."""

from __future__ import annotations

import logging
from typing import Any

import anthropic
from pydantic import ValidationError

from code_to_docs.config import Settings
from code_to_docs.docgen.prompts import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt
from code_to_docs.docgen.schema import ModuleDoc, output_schema
from code_to_docs.errors import DocGenerationError, FatalGenerationError
from code_to_docs.models import ModuleInfo

log = logging.getLogger(__name__)

# If a safety classifier declines a request, the API re-runs it on a fallback model
# inside the same call instead of returning a refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeDocGenerator:
    """One Messages API request per module.

    The response is constrained by ``output_config.format`` to the
    :class:`ModuleDoc` JSON schema, then validated again with pydantic.
    The SDK client is thread-safe, so one instance serves every worker thread.
    """

    def __init__(
        self,
        client: anthropic.Anthropic,
        *,
        model: str,
        effort: str = "medium",
        max_tokens: int = 16_000,
        use_fallbacks: bool = True,
    ) -> None:
        self._client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.use_fallbacks = use_fallbacks
        self._schema = output_schema()

    @classmethod
    def from_settings(cls, settings: Settings) -> ClaudeDocGenerator:
        client = anthropic.Anthropic(
            api_key=settings.anthropic_api_key,
            max_retries=settings.max_retries,
            timeout=settings.request_timeout,
        )
        return cls(
            client, model=settings.model, effort=settings.effort, max_tokens=settings.max_tokens
        )

    @property
    def fingerprint(self) -> str:
        return claude_fingerprint(self.model, self.effort)

    def request_params(self, module: ModuleInfo) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": build_user_prompt(module)}],
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": self._schema},
            },
        }
        if self.use_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def generate(self, module: ModuleInfo) -> ModuleDoc:
        try:
            response = self._client.beta.messages.create(**self.request_params(module))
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
            raise DocGenerationError(
                f"response hit max-tokens ({self.max_tokens}); raise max-tokens or split the file"
            )

        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            doc = ModuleDoc.model_validate_json(text)
        except ValidationError as exc:
            raise DocGenerationError(f"model output did not match the schema: {exc}") from exc

        usage = response.usage
        log.debug(
            "%s: %s input / %s output tokens",
            module.path,
            usage.input_tokens,
            usage.output_tokens,
        )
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
