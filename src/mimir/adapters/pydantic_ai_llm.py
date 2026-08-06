"""Provider-agnostic LLM client backed by pydantic-ai.

The model string (e.g. "anthropic:claude-sonnet-4-5", "openai:gpt-5") is
resolved by pydantic-ai, which also owns provider authentication via its own
env-var chain (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) — Mimir never touches
provider keys. One Agent is built per call (cheap); caching per schema is a
later optimization. LLM exceptions always propagate (phase-1 rule).
"""

import os

import pydantic_ai

from ..base import DocModelBase


class PydanticAILLM:
    def __init__(self, model: str | None = None) -> None:
        resolved = model if model is not None else os.environ.get("MIMIR_MODEL")
        if resolved is None:
            raise ValueError(
                "no model configured: pass model=... or set the MIMIR_MODEL environment variable"
            )
        self._model = resolved

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        agent = pydantic_ai.Agent(self._model, output_type=schema)
        return agent.run_sync(prompt).output
