from datetime import UTC, date, datetime
from typing import Any

import pytest

from mimir import (
    Contradiction,
    Coverage,
    CoverageMapped,
    FetchFailed,
    Finding,
    FunnelStage,
    GapDetected,
    InvalidLLMOutput,
    IterationStarted,
    LoopStopped,
    Narrative,
    QuoteRejected,
    RabbitHole,
    RecencyWindow,
    ResearchReport,
    ResearchScope,
    RetrievedItem,
    SearchFailed,
    SearchFilters,
    SourceRef,
    SourcesRetrieved,
    SubQuestion,
    ThemeSynthesis,
    VerdictModel,
)


def make_valid_report(**changes: Any) -> ResearchReport:
    """Return one report that exercises every report-level reference."""
    values: dict[str, Any] = {
        "scope": ResearchScope(topic="Renewable energy"),
        "sub_questions": [SubQuestion(id="sq-1", text="What changed?")],
        "sources": [
            SourceRef(
                id="source-1",
                title="A source",
                url="https://example.test/source",
                doi=None,
                source_type="web",
                published=date(2026, 8, 1),
                authors=["Ada Lovelace"],
                corroborating_retrievers=["fake-retriever"],
                text_tier="full",
            )
        ],
        "findings": [
            Finding(
                id="finding-1",
                text="Renewables grew.",
                source_ref_id="source-1",
                evidence_quote="Renewables grew.",
                verification="verified",
                confidence="high",
                sub_question_ids=["sq-1"],
            ),
            Finding(
                id="finding-2",
                text="Costs may vary.",
                source_ref_id="source-1",
                evidence_quote=None,
                verification="unverified",
                confidence="low",
                sub_question_ids=["sq-1"],
            ),
        ],
        "coverage": [
            Coverage(
                sub_question_id="sq-1",
                strength="strong",
                supporting_finding_ids=["finding-1", "finding-2"],
            )
        ],
        "contradictions": [
            Contradiction(
                finding_a_id="finding-1",
                finding_b_id="finding-2",
                note="The sources differ in certainty.",
            )
        ],
        "rabbit_holes": [
            RabbitHole(
                question="How do regional costs differ?",
                rationale="It may explain the variation.",
                sparked_by_finding_ids=["finding-2"],
                sparked_by_source_ids=["source-1"],
            )
        ],
        "provenance": [FunnelStage(name="identified", count_in=2, count_out=1, note="Deduped.")],
        "verifier": "fake-verifier",
        "iterations_run": 1,
        "unresolved_gaps": [],
        "narrative": Narrative(
            executive_summary="Renewables grew, though costs may vary.",
            per_theme_synthesis=[
                ThemeSynthesis(
                    theme="Growth",
                    text="Growth is supported by the checked finding.",
                    finding_ids=["finding-1"],
                )
            ],
            finding_ids_cited=["finding-1", "finding-2"],
        ),
        "generated_at": datetime(2026, 8, 1, 12, 0, tzinfo=UTC),
    }
    values.update(changes)
    return ResearchReport(**values)


@pytest.fixture
def valid_report() -> ResearchReport:
    return make_valid_report()


@pytest.fixture
def valid_model_payloads() -> list[tuple[type[Any], dict[str, Any]]]:
    return [
        (RecencyWindow, {"year_min": 2020, "year_max": 2026}),
        (ResearchScope, {"topic": "A topic"}),
        (SearchFilters, {}),
        (
            RetrievedItem,
            {
                "title": "Item",
                "url": None,
                "doi": None,
                "snippet": None,
                "full_text": None,
                "source_type": "web",
                "published": None,
                "provenance": "fake",
            },
        ),
        (
            SourceRef,
            {
                "id": "source-1",
                "title": "Source",
                "url": None,
                "doi": None,
                "source_type": "web",
                "published": None,
                "text_tier": "none",
            },
        ),
        (SubQuestion, {"id": "sq-1", "text": "Question?"}),
        (
            Finding,
            {
                "id": "finding-1",
                "text": "Claim",
                "source_ref_id": "source-1",
                "evidence_quote": None,
                "verification": "unverified",
                "confidence": "medium",
            },
        ),
        (
            Coverage,
            {
                "sub_question_id": "sq-1",
                "strength": "absent",
                "supporting_finding_ids": [],
            },
        ),
        (
            Contradiction,
            {
                "finding_a_id": "finding-1",
                "finding_b_id": "finding-2",
                "note": "Tension",
            },
        ),
        (
            RabbitHole,
            {
                "question": "Question?",
                "rationale": "Reason.",
                "sparked_by_finding_ids": ["finding-1"],
            },
        ),
        (ThemeSynthesis, {"theme": "Theme", "text": "Synthesis", "finding_ids": ["finding-1"]}),
        (Narrative, {"executive_summary": "Summary", "finding_ids_cited": ["finding-1"]}),
        (FunnelStage, {"name": "identified", "count_in": 1, "count_out": 1}),
        (VerdictModel, {"verdict": "verified", "evidence_quote": "Quote"}),
        (ResearchReport, make_valid_report().model_dump(mode="python")),
        (IterationStarted, {"iteration": 1}),
        (SourcesRetrieved, {"total": 1, "new_this_iteration": 1}),
        (CoverageMapped, {"strengths": {"sq-1": "thin"}}),
        (GapDetected, {"sub_question_id": "sq-1"}),
        (QuoteRejected, {"finding_text": "Claim", "reason": "Reason"}),
        (LoopStopped, {"reason": "coverage"}),
        (LoopStopped, {"reason": "error", "detail": "map failed: boom"}),
        (SearchFailed, {"retriever": "fake-retriever", "query": "q", "reason": "down"}),
        (FetchFailed, {"source_id": "src_001", "reason": "boom"}),
        (InvalidLLMOutput, {"stage": "map", "reason": "duplicate coverage for sq_001"}),
    ]
