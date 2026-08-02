from datetime import UTC, datetime

from ..events import (
    CoverageMapped,
    GapDetected,
    IterationStarted,
    MimirEvent,
    QuoteRejected,
    SourcesRetrieved,
)
from ..findings import Contradiction, Coverage, Finding, SubQuestion
from ..items import RetrievedItem
from ..ports import LLMClient, OnEvent, Retriever, Verifier
from ..report import FunnelStage, ResearchReport
from ..scope import ResearchScope, SearchFilters
from ..text import quote_contained
from .dedupe import DedupeResult, EvidenceText, dedupe
from .prompts import annotate_prompt, map_prompt, plan_prompt
from .schemas import AnnotationOutput, MapOutput, PlanOutput

_SCREEN_LIMITS = {"shallow": 3, "standard": 5, "deep": 8}


def _emit(on_event: OnEvent | None, event: MimirEvent) -> None:
    if on_event is not None:
        on_event(event)


def _index(index: int, size: int, label: str) -> int:
    if index < 0 or index >= size:
        raise ValueError(f"{label} index out of range: {index}")
    return index


def _search_filters(scope: ResearchScope) -> SearchFilters:
    return SearchFilters(
        year_min=scope.recency_window.year_min if scope.recency_window else None,
        year_max=scope.recency_window.year_max if scope.recency_window else None,
        hints=scope.retriever_hints,
    )


def _screen(result: DedupeResult, depth: str) -> list[str]:
    remaining = {
        question_id: _SCREEN_LIMITS[depth]
        for source_lineage in result.lineage.values()
        for question_id in source_lineage
    }
    survivors: list[str] = []
    for source in result.sources:
        source_lineage = result.lineage[source.id]
        selected = [question_id for question_id in source_lineage if remaining[question_id] > 0]
        if selected:
            survivors.append(source.id)
            for question_id in selected:
                remaining[question_id] -= 1
    return survivors


def _fetch(survivor_ids: list[str], evidence: dict[str, EvidenceText]) -> None:
    for source_id in survivor_ids:
        record = evidence[source_id]
        if record.tier == "full":
            continue
        try:
            fetched = record.retriever.fetch_text(record.item)
        except Exception:
            continue
        if fetched:
            record.text = fetched
            record.tier = "full"


def _coverage_counts(
    sub_questions: list[SubQuestion],
    findings: list[Finding],
    survivor_ids: list[str],
    result: DedupeResult,
) -> dict[str, dict[str, object]]:
    counts: dict[str, dict[str, object]] = {}
    for question in sub_questions:
        relevant_findings = [
            finding for finding in findings if question.id in finding.sub_question_ids
        ]
        tiers = [
            result.evidence[source_id].tier
            for source_id in survivor_ids
            if question.id in result.lineage[source_id]
        ]
        counts[question.id] = {
            "finding_count": len(relevant_findings),
            "verified_count": sum(
                finding.verification == "verified" for finding in relevant_findings
            ),
            "text_tiers": tiers,
        }
    return counts


def compile(
    topic: str | ResearchScope,
    *,
    retrievers: list[Retriever],
    llm: LLMClient,
    verifier: Verifier | None = None,
    on_event: OnEvent | None = None,
) -> ResearchReport:
    """Run Mimir's single, deterministic research pass."""
    if not retrievers:
        raise ValueError("at least one retriever is required")
    scope = ResearchScope(topic=topic) if isinstance(topic, str) else topic
    _emit(on_event, IterationStarted(iteration=1))

    planned = llm.complete_structured(
        plan_prompt(scope, seeded=bool(scope.sub_questions)), PlanOutput
    )
    question_texts = scope.sub_questions if scope.sub_questions else planned.sub_questions
    sub_questions = [
        SubQuestion(id=f"sq_{index:03d}", text=text)
        for index, text in enumerate(question_texts, start=1)
    ]
    query_plan: list[tuple[str, str]] = []
    for query in planned.queries:
        question_index = _index(query.sub_question_index, len(sub_questions), "sub-question")
        query_plan.append((sub_questions[question_index].id, query.text))

    retrieved: list[tuple[RetrievedItem, Retriever, set[str]]] = []
    filters = _search_filters(scope)
    for question_id, query in query_plan:
        for retriever in retrievers:
            try:
                items = retriever.search(query, filters)
            except Exception:
                items = []
            retrieved.extend((item, retriever, {question_id}) for item in items)
    _emit(
        on_event,
        SourcesRetrieved(total=len(retrieved), new_this_iteration=len(retrieved)),
    )

    result = dedupe(retrieved)
    survivor_ids = _screen(result, scope.depth)
    _fetch(survivor_ids, result.evidence)

    findings: list[Finding] = []
    for source_id in survivor_ids:
        source_text = result.evidence[source_id].text
        if not source_text.strip():
            continue
        annotation = llm.complete_structured(
            annotate_prompt(source_text, sub_questions), AnnotationOutput
        )
        for annotated in annotation.findings:
            question_ids = [
                sub_questions[_index(index, len(sub_questions), "sub-question")].id
                for index in annotated.sub_question_indices
            ]
            quote = annotated.evidence_quote
            if quote is not None and not quote_contained(quote, source_text):
                quote = None
                _emit(
                    on_event,
                    QuoteRejected(
                        finding_text=annotated.text,
                        reason="quote_not_in_source",
                    ),
                )
            findings.append(
                Finding(
                    id=f"f_{len(findings) + 1:03d}",
                    text=annotated.text,
                    source_ref_id=source_id,
                    evidence_quote=quote,
                    verification="unverified",
                    confidence=annotated.confidence,
                    sub_question_ids=question_ids,
                )
            )

    if verifier is not None:
        checked: list[Finding] = []
        for finding in findings:
            source_text = result.evidence[finding.source_ref_id].text
            if not source_text.strip():
                checked.append(finding)
                continue
            try:
                verdict = verifier.verify(finding.text, source_text)
            except Exception:
                checked.append(finding)
                continue
            if not quote_contained(verdict.evidence_quote, source_text):
                _emit(
                    on_event,
                    QuoteRejected(
                        finding_text=finding.text,
                        reason="verifier_quote_not_in_source",
                    ),
                )
                checked.append(
                    finding.model_copy(
                        update={"verification": "unverified", "evidence_quote": None}
                    )
                )
                continue
            checked.append(
                finding.model_copy(
                    update={
                        "verification": verdict.verdict,
                        "evidence_quote": verdict.evidence_quote,
                    }
                )
            )
        findings = checked

    counts = _coverage_counts(sub_questions, findings, survivor_ids, result)
    mapped = llm.complete_structured(map_prompt(sub_questions, findings, counts), MapOutput)
    mapped_coverage: dict[str, Coverage] = {}
    for coverage in mapped.coverage:
        question_index = _index(coverage.sub_question_index, len(sub_questions), "sub-question")
        question_id = sub_questions[question_index].id
        if question_id in mapped_coverage:
            raise ValueError(f"duplicate coverage for {question_id}")
        supporter_ids = [
            findings[_index(index, len(findings), "finding")].id
            for index in coverage.supporting_finding_indices
        ]
        if not supporter_ids:
            strength = "absent"
        elif coverage.strength == "absent":
            strength = "thin"
        else:
            strength = coverage.strength
        if (
            verifier is not None
            and strength == "strong"
            and not any(
                finding.verification == "verified"
                for finding in findings
                if finding.id in supporter_ids
            )
        ):
            strength = "thin"
        mapped_coverage[question_id] = Coverage(
            sub_question_id=question_id,
            strength=strength,
            supporting_finding_ids=supporter_ids,
        )
    coverage = [
        mapped_coverage.get(
            question.id,
            Coverage(sub_question_id=question.id, strength="absent", supporting_finding_ids=[]),
        )
        for question in sub_questions
    ]

    contradictions: list[Contradiction] = []
    for contradiction in mapped.contradictions:
        left = _index(contradiction.finding_index_a, len(findings), "finding")
        right = _index(contradiction.finding_index_b, len(findings), "finding")
        if left == right:
            raise ValueError("contradiction must reference distinct findings")
        contradictions.append(
            Contradiction(
                finding_a_id=findings[left].id,
                finding_b_id=findings[right].id,
                note=contradiction.note,
            )
        )

    _emit(
        on_event,
        CoverageMapped(strengths={item.sub_question_id: item.strength for item in coverage}),
    )
    unresolved_gaps = [
        item.sub_question_id for item in coverage if item.strength in {"thin", "absent"}
    ]
    for question_id in unresolved_gaps:
        _emit(on_event, GapDetected(sub_question_id=question_id))

    final_sources = [
        source.model_copy(update={"text_tier": result.evidence[source.id].tier})
        for source in result.sources
        if source.id in survivor_ids
    ]
    resolved = len({finding.source_ref_id for finding in findings})
    return ResearchReport(
        scope=scope,
        sub_questions=sub_questions,
        sources=final_sources,
        findings=findings,
        coverage=coverage,
        contradictions=contradictions,
        rabbit_holes=[],
        provenance=[
            FunnelStage(name="identified", count_in=len(retrieved), count_out=len(retrieved)),
            FunnelStage(name="deduped", count_in=len(retrieved), count_out=len(result.sources)),
            FunnelStage(name="screened", count_in=len(result.sources), count_out=len(survivor_ids)),
            FunnelStage(name="resolved", count_in=len(survivor_ids), count_out=resolved),
        ],
        verifier=verifier.name if verifier else None,
        iterations_run=1,
        unresolved_gaps=unresolved_gaps,
        narrative=None,
        generated_at=datetime.now(UTC),
    )
