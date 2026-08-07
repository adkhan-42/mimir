"""Provider-agnostic LLM client backed by pydantic-ai.

The model string (e.g. "anthropic:claude-sonnet-4-5", "openai:gpt-5") is
resolved by pydantic-ai, which also owns provider authentication via its own
env-var chain (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) — Mimir never touches
provider keys. One Agent is built per call (cheap); caching per schema is a
later optimization. Malformed structured output is retried (output_retries,
default 3); when the retries exhaust on a schema-validation failure the error
surfaces as StructuredOutputError. All other model failures (auth, network,
rate limits, content filter, token limits) propagate unchanged.
"""

import os

import pydantic_ai
from pydantic import ValidationError

from ..base import DocModelBase
from ..ports import StructuredOutputError


def _is_validation_failure(exc: BaseException) -> bool:
    """True when the exception cause chain contains a pydantic ValidationError."""
    while exc is not None:
        if isinstance(exc, ValidationError):
            return True
        exc = exc.__cause__
    return False


class PydanticAILLM:
    def __init__(self, model: str | None = None, output_retries: int = 3) -> None:
        resolved = model if model is not None else os.environ.get("MIMIR_MODEL")
        if resolved is None:
            raise ValueError(
                "no model configured: pass model=... or set the MIMIR_MODEL environment variable"
            )
        self._model = resolved
        self._output_retries = output_retries

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        agent = pydantic_ai.Agent(
            self._model, output_type=schema, retries={"output": self._output_retries}
        )
        try:
            return agent.run_sync(prompt).output
        except pydantic_ai.exceptions.UnexpectedModelBehavior as exc:
            if _is_validation_failure(exc):
                raise StructuredOutputError(str(exc)) from exc
            raise
