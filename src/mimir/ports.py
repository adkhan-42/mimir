from collections.abc import Callable
from typing import Literal, Protocol, runtime_checkable

from pydantic import Field

from .base import DocModelBase
from .events import MimirEvent
from .items import RetrievedItem
from .scope import SearchFilters


class VerdictModel(DocModelBase):
    verdict: Literal["verified", "refuted"]
    evidence_quote: str = Field(min_length=1)


@runtime_checkable
class Retriever(Protocol):
    name: str

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]: ...

    def fetch_text(self, item: RetrievedItem) -> str | None: ...


@runtime_checkable
class LLMClient(Protocol):
    """Structured-output LLM port.

    Implementations must raise only two error types from complete_structured:
    StructuredOutputError (output failed schema validation after output retries)
    and LLMCallError (the call itself failed after the adapter's own retries).
    """

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T: ...


class StructuredOutputError(Exception):
    """LLM output failed structured-schema validation after retries (LLMClient contract)."""


class LLMCallError(Exception):
    """The LLM call itself failed after the adapter's retries (LLMCallError contract).

    Raised for rate limits, 5xx, network errors, auth failures, and context
    overflows — anything where the model never produced output to validate.
    Adapters retry transient causes internally first; this surfaces only after
    those retries are exhausted (or immediately for non-retryable causes).
    """


@runtime_checkable
class Verifier(Protocol):
    name: str

    def verify(self, claim: str, source_text: str) -> VerdictModel: ...


OnEvent = Callable[[MimirEvent], None]
