import os
from datetime import UTC, datetime
from pathlib import Path

from conftest import make_valid_report

from mimir import (
    Coverage,
    Finding,
    FunnelStage,
    ResearchReport,
    ResearchScope,
    SubQuestion,
)
from mimir.render import markdown

PHASE3_GOLDEN_PATH = Path(__file__).parent / "golden" / "report_phase3.json"
PHASE4_GOLDEN_PATH = Path(__file__).parent / "golden" / "report_phase4.md"


def test_1_phase3_report_renders_to_phase4_golden():
    report = ResearchReport.model_validate_json(PHASE3_GOLDEN_PATH.read_text(encoding="utf-8"))
    rendered = markdown(report)

    if os.environ.get("GOLDEN_OVERWRITE") == "1":
        PHASE4_GOLDEN_PATH.write_text(rendered, encoding="utf-8")
    assert rendered == PHASE4_GOLDEN_PATH.read_text(encoding="utf-8")


def test_2_narrative_none_omits_summary_section():
    with_narrative = markdown(make_valid_report())
    assert "## Summary" in with_narrative
    assert "### Growth" in with_narrative
    assert "Renewables grew, though costs may vary." in with_narrative

    without_narrative = markdown(make_valid_report(narrative=None))
    assert "## Summary" not in without_narrative
    assert without_narrative.startswith("# Renewable energy")
    assert "## Findings" in without_narrative


def test_3_honest_empty_report_renders_without_crashing():
    report = ResearchReport(
        scope=ResearchScope(topic="Empty topic"),
        sub_questions=[SubQuestion(id="sq-1", text="Nothing found?")],
        sources=[],
        findings=[],
        coverage=[Coverage(sub_question_id="sq-1", strength="absent", supporting_finding_ids=[])],
        contradictions=[],
        rabbit_holes=[],
        provenance=[FunnelStage(name="identified", count_in=0, count_out=0, note=None)],
        verifier=None,
        iterations_run=1,
        unresolved_gaps=["sq-1"],
        narrative=None,
        generated_at=datetime(2026, 8, 1, 12, 0, tzinfo=UTC),
    )

    rendered = markdown(report)
    assert "## Findings" in rendered
    assert "## Unresolved gaps" in rendered
    assert "- Nothing found?" in rendered


def test_4_each_finding_renders_exactly_once_grouped_or_ungrouped():
    report = make_valid_report(
        sub_questions=[
            SubQuestion(id="sq-1", text="Question one?"),
            SubQuestion(id="sq-2", text="Question two?"),
        ],
        findings=[
            Finding(
                id="finding-1",
                text="Grouped claim.",
                source_ref_id="source-1",
                evidence_quote=None,
                verification="unverified",
                confidence="medium",
                sub_question_ids=["sq-1"],
            ),
            Finding(
                id="finding-2",
                text="Loose claim.",
                source_ref_id="source-1",
                evidence_quote=None,
                verification="unverified",
                confidence="low",
                sub_question_ids=[],
            ),
            Finding(
                id="finding-3",
                text="Multi-claim.",
                source_ref_id="source-1",
                evidence_quote=None,
                verification="unverified",
                confidence="low",
                sub_question_ids=["sq-2", "sq-1"],
            ),
        ],
        coverage=[
            Coverage(
                sub_question_id="sq-1",
                strength="thin",
                supporting_finding_ids=["finding-1", "finding-3"],
            ),
            Coverage(sub_question_id="sq-2", strength="absent", supporting_finding_ids=[]),
        ],
        contradictions=[],
        rabbit_holes=[],
        verifier=None,
        unresolved_gaps=[],
        narrative=None,
    )

    rendered = markdown(report)
    for finding_id in ("finding-1", "finding-2", "finding-3"):
        assert rendered.count(f"**{finding_id}**") == 1
    assert "### sq-1 — Question one?" in rendered
    assert "### Ungrouped" in rendered
    assert "### sq-2" not in rendered
    assert rendered.index("**finding-3**") < rendered.index("### Ungrouped")
    assert rendered.index("### Ungrouped") > rendered.index("### sq-1 — Question one?")


def test_multiline_evidence_quote_gets_blockquote_on_every_line():
    base = make_valid_report()
    report = make_valid_report(
        findings=[
            Finding(
                id="finding-1",
                text="Renewables grew.",
                source_ref_id="source-1",
                evidence_quote="First line.\nSecond line.",
                verification="verified",
                confidence="high",
                sub_question_ids=["sq-1"],
            ),
            base.findings[1],
        ]
    )

    rendered = markdown(report)

    assert "  > First line.\n  > Second line." in rendered
    assert "  > First line." in rendered
    assert "  > Second line." in rendered
