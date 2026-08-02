import pytest
from pydantic import ValidationError

from mimir import Contradiction, Coverage, Finding, FunnelStage, Narrative


def finding(**changes):
    values = {
        "id": "finding-1",
        "text": "Claim",
        "source_ref_id": "source-1",
        "evidence_quote": "A quote",
        "verification": "verified",
        "confidence": "high",
        "sub_question_ids": ["sq-1"],
    }
    values.update(changes)
    return Finding(**values)


@pytest.mark.parametrize(
    "changes",
    [
        {"evidence_quote": None},
        {"evidence_quote": ""},
        {"sub_question_ids": []},
        {"verification": "refuted", "evidence_quote": None},
    ],
)
def test_checked_findings_require_evidence_and_verified_findings_require_sub_questions(changes):
    with pytest.raises(ValidationError):
        finding(**changes)


def test_unverified_finding_without_quote_is_valid():
    assert finding(verification="unverified", evidence_quote=None).verification == "unverified"


@pytest.mark.parametrize("strength", ["thin", "strong"])
def test_non_absent_coverage_requires_supporting_findings(strength):
    with pytest.raises(ValidationError):
        Coverage(sub_question_id="sq-1", strength=strength, supporting_finding_ids=[])


def test_absent_coverage_cannot_have_supporting_findings():
    with pytest.raises(ValidationError):
        Coverage(sub_question_id="sq-1", strength="absent", supporting_finding_ids=["finding-1"])


def test_contradiction_requires_distinct_findings():
    with pytest.raises(ValidationError):
        Contradiction(finding_a_id="finding-1", finding_b_id="finding-1", note="Conflict")


def test_funnel_stage_count_out_cannot_exceed_count_in():
    with pytest.raises(ValidationError):
        FunnelStage(name="identified", count_in=1, count_out=2)


def test_narrative_requires_cited_findings():
    with pytest.raises(ValidationError):
        Narrative(executive_summary="Summary", finding_ids_cited=[])
