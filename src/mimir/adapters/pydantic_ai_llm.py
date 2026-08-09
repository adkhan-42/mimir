"""Provider-agnostic LLM client backed by pydantic-ai.

The model string (e.g. "anthropic:claude-sonnet-4-5", "openai:gpt-5") is
resolved by pydantic-ai, which also owns provider authentication via its own
env-var chain (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) — Mimir never touches
provider keys. One Agent is built per call (cheap); caching per schema is a
later optimization.

Two failure contracts (see mimir.ports):

- Malformed structured output is retried by pydantic-ai (output_retries,
  default 3); when those retries exhaust on a schema-validation failure the
  error surfaces as StructuredOutputError.
- Call failures (rate limits, 5xx, network) are retried here with exponential
  backoff (max_attempts, base_delay); on exhaustion — or immediately for
  non-retryable causes like auth — the error surfaces as LLMCallError.
"""

import os
import time
from collections.abc import Callable

import httpx
import pydantic_ai
from pydantic import ValidationError

from ..base import DocModelBase
from ..ports import LLMCallError, StructuredOutputError

_RETRYABLE_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}
_MAX_DELAY_SECONDS = 30.0


def _is_validation_failure(exc: BaseException) -> bool:
    """True when the exception cause chain contains a pydantic ValidationError."""
    while exc is not None:
        if isinstance(exc, ValidationError):
            return True
        exc = exc.__cause__
    return False


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, pydantic_ai.exceptions.ModelHTTPError):
        return exc.status_code in _RETRYABLE_STATUSES
    return isinstance(exc, httpx.TransportError)


class PydanticAILLM:
    def __init__(
        self,
        model: str | None = None,
        output_retries: int = 3,
        max_attempts: int = 3,
        base_delay: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        resolved = model if model is not None else os.environ.get("MIMIR_MODEL")
        if resolved is None:
            raise ValueError(
                "no model configured: pass model=... or set the MIMIR_MODEL environment variable"
            )
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._model = resolved
        self._output_retries = output_retries
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._sleep = sleep

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        agent = pydantic_ai.Agent(
            self._model, output_type=schema, retries={"output": self._output_retries}
        )
        for attempt in range(self._max_attempts):
            try:
                return agent.run_sync(prompt).output
            except pydantic_ai.exceptions.UnexpectedModelBehavior as exc:
                if _is_validation_failure(exc):
                    raise StructuredOutputError(str(exc)) from exc
                raise LLMCallError(str(exc)) from exc
            except (pydantic_ai.exceptions.AgentRunError, httpx.HTTPError) as exc:
                if _is_retryable(exc) and attempt + 1 < self._max_attempts:
                    self._sleep(min(self._base_delay * 2**attempt, _MAX_DELAY_SECONDS))
                    continue
                raise LLMCallError(str(exc)) from exc
        raise AssertionError("unreachable: retry loop always returns or raises")
