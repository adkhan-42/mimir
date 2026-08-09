from typing import Literal

from pydantic import ConfigDict

from .base import DocModelBase


class IterationStarted(DocModelBase):
    model_config = ConfigDict(frozen=True)

    iteration: int


class SourcesRetrieved(DocModelBase):
    model_config = ConfigDict(frozen=True)

    total: int
    new_this_iteration: int


class CoverageMapped(DocModelBase):
    model_config = ConfigDict(frozen=True)

    strengths: dict[str, str]


class GapDetected(DocModelBase):
    model_config = ConfigDict(frozen=True)

    sub_question_id: str


class QuoteRejected(DocModelBase):
    model_config = ConfigDict(frozen=True)

    finding_text: str
    reason: str


class LoopStopped(DocModelBase):
    model_config = ConfigDict(frozen=True)

    reason: Literal["coverage", "budget", "convergence", "max_iterations", "error"]
    detail: str | None = None


class SearchFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    retriever: str
    query: str
    reason: str


class FetchFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    source_id: str
    reason: str


class InvalidLLMOutput(DocModelBase):
    model_config = ConfigDict(frozen=True)

    stage: Literal["plan", "annotate", "map", "reflect"]
    reason: str


class AnnotationFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    source_id: str
    reason: str


class NarrativeFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    reason: str


MimirEvent = (
    IterationStarted
    | SourcesRetrieved
    | CoverageMapped
    | GapDetected
    | QuoteRejected
    | LoopStopped
    | AnnotationFailed
    | NarrativeFailed
    | SearchFailed
    | FetchFailed
    | InvalidLLMOutput
)
