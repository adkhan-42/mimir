import pytest
from conftest import make_valid_report
from pydantic import ValidationError

from mimir import RabbitHole, ThemeSynthesis


def test_valid_report_passes(valid_report):
    assert valid_report.findings[0].id == "finding-1"


@pytest.mark.parametrize(
    "field, replacement",
    [
        (
            "sources",
            lambda report: report.sources + [report.sources[0].model_copy()],
        ),
        (
            "findings",
            lambda report: report.findings + [report.findings[0].model_copy()],
        ),
        (
            "sub_questions",
            lambda report: report.sub_questions + [report.sub_questions[0].model_copy()],
        ),
    ],
)
def test_report_ids_must_be_unique(field, replacement, valid_report):
    with pytest.raises(ValidationError):
        make_valid_report(**{field: replacement(valid_report)})


@pytest.mark.parametrize(
    "field, replacement",
    [
        (
            "findings",
            lambda report: (
                [report.findings[0].model_copy(update={"source_ref_id": "missing"})]
                + report.findings[1:]
            ),
        ),
        (
            "findings",
            lambda report: (
                [report.findings[0].model_copy(update={"sub_question_ids": ["missing"]})]
                + report.findings[1:]
            ),
        ),
        (
            "coverage",
            lambda report: [report.coverage[0].model_copy(update={"sub_question_id": "missing"})],
        ),
        (
            "coverage",
            lambda report: [
                report.coverage[0].model_copy(update={"supporting_finding_ids": ["missing"]})
            ],
        ),
        (
            "contradictions",
            lambda report: [
                report.contradictions[0].model_copy(update={"finding_a_id": "missing"})
            ],
        ),
        (
            "narrative",
            lambda report: report.narrative.model_copy(update={"finding_ids_cited": ["missing"]}),
        ),
        (
            "narrative",
            lambda report: report.narrative.model_copy(
                update={
                    "per_theme_synthesis": [
                        ThemeSynthesis(theme="Theme", text="Text", finding_ids=["missing"])
                    ]
                }
            ),
        ),
        ("unresolved_gaps", lambda report: ["missing"]),
        (
            "rabbit_holes",
            lambda report: [
                report.rabbit_holes[0].model_copy(update={"sparked_by_finding_ids": ["missing"]})
            ],
        ),
        (
            "rabbit_holes",
            lambda report: [
                report.rabbit_holes[0].model_copy(update={"sparked_by_source_ids": ["missing"]})
            ],
        ),
    ],
)
def test_report_references_must_resolve(field, replacement, valid_report):
    with pytest.raises(ValidationError):
        make_valid_report(**{field: replacement(valid_report)})


def test_rabbit_hole_requires_grounding_finding():
    with pytest.raises(ValidationError):
        RabbitHole(question="Question?", rationale="Reason.", sparked_by_finding_ids=[])


def test_no_verifier_means_all_findings_are_unverified(valid_report):
    with pytest.raises(ValidationError):
        make_valid_report(verifier=None)


def test_verifier_requires_verified_finding_for_strong_coverage(valid_report):
    unverified = valid_report.findings[0].model_copy(
        update={"verification": "unverified", "evidence_quote": None}
    )
    with pytest.raises(ValidationError):
        make_valid_report(findings=[unverified, valid_report.findings[1]])


def test_verifier_allows_strong_coverage_with_verified_finding(valid_report):
    assert make_valid_report().coverage[0].strength == "strong"


def test_report_rejects_zero_iterations():
    with pytest.raises(ValidationError):
        make_valid_report(iterations_run=0)


def test_stop_reason_defaults_to_none_for_legacy_reports(valid_report):
    assert valid_report.stop_reason is None
