from typing import Literal

from pydantic import Field, model_validator

from .base import DocModelBase

Verification = Literal["verified", "refuted", "unverified"]


class SubQuestion(DocModelBase):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)


class Finding(DocModelBase):
    id: str
    text: str = Field(min_length=1)
    source_ref_id: str
    evidence_quote: str | None
    verification: Verification
    confidence: Literal["high", "medium", "low"]
    sub_question_ids: list[str] = []

    @model_validator(mode="after")
    def _checked_findings_require_evidence(self) -> "Finding":
        if self.verification in {"verified", "refuted"} and not self.evidence_quote:
            raise ValueError("verified and refuted findings require an evidence_quote")
        if self.verification == "verified" and not self.sub_question_ids:
            raise ValueError("verified findings require sub_question_ids")
        return self


class Coverage(DocModelBase):
    sub_question_id: str
    strength: Literal["strong", "thin", "absent"]
    supporting_finding_ids: list[str]

    @model_validator(mode="after")
    def _absence_matches_supporting_findings(self) -> "Coverage":
        if (self.strength == "absent") != (not self.supporting_finding_ids):
            raise ValueError(
                "absent coverage must have no findings; non-absent coverage must have findings"
            )
        return self


class Contradiction(DocModelBase):
    finding_a_id: str
    finding_b_id: str
    note: str = Field(min_length=1)

    @model_validator(mode="after")
    def _findings_are_distinct(self) -> "Contradiction":
        if self.finding_a_id == self.finding_b_id:
            raise ValueError("contradictions must reference distinct findings")
        return self


class RabbitHole(DocModelBase):
    question: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    sparked_by_finding_ids: list[str] = Field(min_length=1)
    sparked_by_source_ids: list[str] = []


class ThemeSynthesis(DocModelBase):
    theme: str = Field(min_length=1)
    text: str = Field(min_length=1)
    finding_ids: list[str] = Field(min_length=1)


class Narrative(DocModelBase):
    executive_summary: str = Field(min_length=1)
    per_theme_synthesis: list[ThemeSynthesis] = []
    finding_ids_cited: list[str] = Field(min_length=1)
