"""Deterministic, LLM-free Markdown projection of a `ResearchReport`.

A pure function of the report: the same report always renders to the same
bytes. Content is emitted verbatim — no escaping beyond markdown prefixing.

Section order is pinned (see the phase-4 brief): title + metadata, Summary
(when a narrative exists), Coverage, Findings (grouped by sub-question, in
report order; findings without sub-questions under `### Ungrouped`),
Contradictions / Unresolved gaps / Rabbit holes (omitted when empty),
Provenance, Sources.
"""

from ..findings import Finding
from ..items import SourceRef
from ..report import ResearchReport

_COVERAGE_HEADER = "| Sub-question | Question | Strength | Supporting findings |"
_PROVENANCE_HEADER = "| Stage | In | Out | Note |"
_TABLE_SEPARATOR = "|---|---|---|---|"


def markdown(report: ResearchReport) -> str:
    sections = [
        _header(report),
        _summary(report),
        _coverage(report),
        _findings(report),
        _contradictions(report),
        _unresolved_gaps(report),
        _rabbit_holes(report),
        _provenance(report),
        _sources(report),
    ]
    return "\n\n".join(section for section in sections if section is not None) + "\n"


def _header(report: ResearchReport) -> str:
    verifier = report.verifier or "none"
    metadata = (
        f"*Generated: {report.generated_at.isoformat()} · Depth: {report.scope.depth} · "
        f"Iterations: {report.iterations_run} · Verifier: {verifier}*"
    )
    return f"# {report.scope.topic}\n\n{metadata}"


def _summary(report: ResearchReport) -> str | None:
    narrative = report.narrative
    if narrative is None:
        return None
    blocks = ["## Summary", narrative.executive_summary]
    for synthesis in narrative.per_theme_synthesis:
        blocks.extend([f"### {synthesis.theme}", synthesis.text])
    return "\n\n".join(blocks)


def _coverage(report: ResearchReport) -> str:
    question_by_id = {question.id: question for question in report.sub_questions}
    rows = [_COVERAGE_HEADER, _TABLE_SEPARATOR]
    for coverage in report.coverage:
        question = question_by_id[coverage.sub_question_id]
        rows.append(
            f"| {coverage.sub_question_id} | {question.text} | {coverage.strength} | "
            f"{len(coverage.supporting_finding_ids)} |"
        )
    return "## Coverage\n\n" + "\n".join(rows)


def _findings(report: ResearchReport) -> str:
    source_by_id = {source.id: source for source in report.sources}

    def _first_question_id(finding: Finding) -> str | None:
        for question in report.sub_questions:
            if question.id in finding.sub_question_ids:
                return question.id
        return None

    grouped: dict[str, list[Finding]] = {}
    ungrouped: list[Finding] = []
    for finding in report.findings:
        first_question_id = _first_question_id(finding)
        if first_question_id is None:
            ungrouped.append(finding)
        else:
            grouped.setdefault(first_question_id, []).append(finding)

    blocks = ["## Findings"]
    for question in report.sub_questions:
        findings = grouped.get(question.id)
        if findings is None:
            continue
        blocks.append(f"### {question.id} — {question.text}")
        blocks.extend(_render_finding(finding, source_by_id) for finding in findings)
    if ungrouped:
        blocks.append("### Ungrouped")
        blocks.extend(_render_finding(finding, source_by_id) for finding in ungrouped)
    return "\n\n".join(blocks)


def _render_finding(finding: Finding, source_by_id: dict[str, SourceRef]) -> str:
    lines = [f"- **{finding.id}** — {finding.text}"]
    lines.append(f"  Verification: {finding.verification} · Confidence: {finding.confidence}")
    if finding.evidence_quote:
        lines.extend(f"  > {line}" for line in finding.evidence_quote.splitlines())
    lines.append(f"  Source: {_source_link(source_by_id[finding.source_ref_id])}")
    return "\n".join(lines)


def _source_link(source: SourceRef) -> str:
    if source.url is None:
        return source.id
    return f"[{source.id}]({source.url})"


def _contradictions(report: ResearchReport) -> str | None:
    if not report.contradictions:
        return None
    blocks = ["## Contradictions"]
    for contradiction in report.contradictions:
        blocks.append(
            f"- {contradiction.finding_a_id} ↔ {contradiction.finding_b_id} — "
            f"{contradiction.note}"
        )
    return "\n".join(blocks)


def _unresolved_gaps(report: ResearchReport) -> str | None:
    if not report.unresolved_gaps:
        return None
    question_by_id = {question.id: question for question in report.sub_questions}
    blocks = ["## Unresolved gaps"]
    blocks.extend(f"- {question_by_id[question_id].text}" for question_id in report.unresolved_gaps)
    return "\n".join(blocks)


def _rabbit_holes(report: ResearchReport) -> str | None:
    if not report.rabbit_holes:
        return None
    blocks = ["## Rabbit holes"]
    for hole in report.rabbit_holes:
        blocks.append(f"- **{hole.question}** — {hole.rationale}")
    return "\n".join(blocks)


def _provenance(report: ResearchReport) -> str:
    rows = [_PROVENANCE_HEADER, _TABLE_SEPARATOR]
    for stage in report.provenance:
        rows.append(
            f"| {stage.name} | {stage.count_in} | {stage.count_out} | {stage.note or ''} |"
        )
    return "## Provenance\n\n" + "\n".join(rows)


def _sources(report: ResearchReport) -> str:
    items = [
        f"{index}. {_source_entry(source)}"
        for index, source in enumerate(report.sources, start=1)
    ]
    return "## Sources\n\n" + "\n".join(items)


def _source_entry(source: SourceRef) -> str:
    title = f"[{source.title}]({source.url})" if source.url is not None else source.title
    parts = [f"{source.id} — {title}"]
    if source.authors:
        parts.append(f"Authors: {', '.join(source.authors)}")
    if source.published is not None:
        parts.append(f"Published: {source.published.isoformat()}")
    parts.append(f"Tier: {source.text_tier}")
    if source.corroborating_retrievers:
        parts.append(f"Corroborated by: {', '.join(source.corroborating_retrievers)}")
    return " — ".join(parts)
