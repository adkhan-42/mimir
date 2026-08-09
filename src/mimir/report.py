from datetime import datetime

from pydantic import Field, model_validator

from .base import DocModelBase, VersionedModel
from .findings import (
    Contradiction,
    Coverage,
    Finding,
    Narrative,
    RabbitHole,
    SubQuestion,
)
from .items import SourceRef
from .scope import ResearchScope


class FunnelStage(DocModelBase):
    name: str = Field(min_length=1)
    count_in: int = Field(ge=0)
    count_out: int = Field(ge=0)
    note: str | None = None

    @model_validator(mode="after")
    def _count_out_does_not_exceed_count_in(self) -> "FunnelStage":
        if self.count_out > self.count_in:
            raise ValueError("count_out must not exceed count_in")
        return self


class ResearchReport(VersionedModel):
    scope: ResearchScope
    sub_questions: list[SubQuestion]
    sources: list[SourceRef]
    findings: list[Finding]
    coverage: list[Coverage]
    contradictions: list[Contradiction]
    rabbit_holes: list[RabbitHole] = []
    provenance: list[FunnelStage]
    verifier: str | None = None
    iterations_run: int = Field(ge=1)
    stop_reason: str | None = None  # None only for legacy JSON; compile() always sets it
    unresolved_gaps: list[str]
    narrative: Narrative | None
    generated_at: datetime

    @model_validator(mode="after")
    def _sources_unique(self) -> "ResearchReport":
        self._require_unique((source.id for source in self.sources), "source ids")
        return self

    @model_validator(mode="after")
    def _findings_unique(self) -> "ResearchReport":
        self._require_unique((finding.id for finding in self.findings), "finding ids")
        return self

    @model_validator(mode="after")
    def _sub_questions_unique(self) -> "ResearchReport":
        self._require_unique((question.id for question in self.sub_questions), "sub-question ids")
        return self

    @model_validator(mode="after")
    def _finding_references_resolve(self) -> "ResearchReport":
        source_ids = {source.id for source in self.sources}
        question_ids = {question.id for question in self.sub_questions}
        for finding in self.findings:
            self._require_resolved(finding.source_ref_id, source_ids, "source_ref_id")
            for question_id in finding.sub_question_ids:
                self._require_resolved(question_id, question_ids, "finding sub_question_ids")
        return self

    @model_validator(mode="after")
    def _coverage_references_resolve(self) -> "ResearchReport":
        question_ids = {question.id for question in self.sub_questions}
        finding_ids = {finding.id for finding in self.findings}
        for coverage in self.coverage:
            self._require_resolved(
                coverage.sub_question_id, question_ids, "coverage sub_question_id"
            )
            for finding_id in coverage.supporting_finding_ids:
                self._require_resolved(finding_id, finding_ids, "coverage supporting_finding_ids")
        return self

    @model_validator(mode="after")
    def _contradiction_references_resolve(self) -> "ResearchReport":
        finding_ids = {finding.id for finding in self.findings}
        for contradiction in self.contradictions:
            self._require_resolved(
                contradiction.finding_a_id, finding_ids, "contradiction finding_a_id"
            )
            self._require_resolved(
                contradiction.finding_b_id, finding_ids, "contradiction finding_b_id"
            )
        return self

    @model_validator(mode="after")
    def _narrative_references_resolve(self) -> "ResearchReport":
        if self.narrative is None:
            return self
        finding_ids = {finding.id for finding in self.findings}
        for finding_id in self.narrative.finding_ids_cited:
            self._require_resolved(finding_id, finding_ids, "narrative finding_ids_cited")
        for synthesis in self.narrative.per_theme_synthesis:
            for finding_id in synthesis.finding_ids:
                self._require_resolved(finding_id, finding_ids, "theme synthesis finding_ids")
        return self

    @model_validator(mode="after")
    def _rabbit_hole_references_resolve(self) -> "ResearchReport":
        finding_ids = {finding.id for finding in self.findings}
        source_ids = {source.id for source in self.sources}
        for rabbit_hole in self.rabbit_holes:
            for finding_id in rabbit_hole.sparked_by_finding_ids:
                self._require_resolved(finding_id, finding_ids, "rabbit hole finding ids")
            for source_id in rabbit_hole.sparked_by_source_ids:
                self._require_resolved(source_id, source_ids, "rabbit hole source ids")
        return self

    @model_validator(mode="after")
    def _unresolved_gaps_resolve(self) -> "ResearchReport":
        question_ids = {question.id for question in self.sub_questions}
        for question_id in self.unresolved_gaps:
            self._require_resolved(question_id, question_ids, "unresolved gap")
        return self

    @model_validator(mode="after")
    def _verifier_consistency(self) -> "ResearchReport":
        if self.verifier is None and any(
            finding.verification != "unverified" for finding in self.findings
        ):
            raise ValueError("reports without a verifier may contain only unverified findings")
        return self

    @model_validator(mode="after")
    def _strong_coverage_requires_verified_finding(self) -> "ResearchReport":
        if self.verifier is None:
            return self
        findings_by_id = {finding.id: finding for finding in self.findings}
        for coverage in self.coverage:
            if coverage.strength == "strong" and not any(
                findings_by_id[finding_id].verification == "verified"
                for finding_id in coverage.supporting_finding_ids
            ):
                raise ValueError("strong coverage requires a verified supporting finding")
        return self

    @staticmethod
    def _require_unique(ids: object, label: str) -> None:
        values = list(ids)  # type: ignore[arg-type]
        if len(values) != len(set(values)):
            raise ValueError(f"{label} must be unique")

    @staticmethod
    def _require_resolved(reference: str, known_ids: set[str], label: str) -> None:
        if reference not in known_ids:
            raise ValueError(f"{label} must resolve within the report")
