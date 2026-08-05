from typing import Literal

from pydantic import Field

from ..base import DocModelBase


class PlannedQuery(DocModelBase):
    sub_question_index: int
    text: str = Field(min_length=1)


class PlanOutput(DocModelBase):
    sub_questions: list[str]
    queries: list[PlannedQuery]


class AnnotatedFinding(DocModelBase):
    text: str = Field(min_length=1)
    evidence_quote: str | None
    confidence: Literal["high", "medium", "low"]
    sub_question_indices: list[int]


class AnnotationOutput(DocModelBase):
    findings: list[AnnotatedFinding]


class MapCoverage(DocModelBase):
    sub_question_index: int
    strength: Literal["strong", "thin", "absent"]
    supporting_finding_indices: list[int]


class MapContradiction(DocModelBase):
    finding_index_a: int
    finding_index_b: int
    note: str = Field(min_length=1)


class MapOutput(DocModelBase):
    coverage: list[MapCoverage]
    contradictions: list[MapContradiction]


class ReflectFollowUp(DocModelBase):
    sub_question_index: int
    text: str = Field(min_length=1)


class ReflectRabbitHole(DocModelBase):
    question: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    sparked_by_finding_indices: list[int]


class ReflectOutput(DocModelBase):
    follow_ups: list[ReflectFollowUp]
    rabbit_holes: list[ReflectRabbitHole]


class NarrativeTheme(DocModelBase):
    theme: str = Field(min_length=1)
    text: str = Field(min_length=1)
    finding_indices: list[int]


class NarrativeOutput(DocModelBase):
    executive_summary: str = Field(min_length=1)
    per_theme_synthesis: list[NarrativeTheme]
