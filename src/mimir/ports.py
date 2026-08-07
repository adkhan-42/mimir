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
    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T: ...


class StructuredOutputError(Exception):
    """LLM output failed structured-schema validation after retries (LLMClient contract)."""


@runtime_checkable
class Verifier(Protocol):
    name: str

    def verify(self, claim: str, source_text: str) -> VerdictModel: ...


OnEvent = Callable[[MimirEvent], None]
