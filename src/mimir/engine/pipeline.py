from datetime import UTC, datetime

from ..base import DocModelBase
from ..budget import Budget
from ..events import (
    AnnotationFailed,
    CoverageMapped,
    FetchFailed,
    GapDetected,
    InvalidLLMOutput,
    IterationStarted,
    LoopStopped,
    MimirEvent,
    NarrativeFailed,
    QuoteRejected,
    SearchFailed,
    SourcesRetrieved,
)
from ..findings import (
    Contradiction,
    Coverage,
    Finding,
    Narrative,
    RabbitHole,
    SubQuestion,
    ThemeSynthesis,
)
from ..items import RetrievedItem, SourceRef
from ..ports import LLMCallError, LLMClient, OnEvent, Retriever, StructuredOutputError, Verifier
from ..report import FunnelStage, ResearchReport
from ..scope import ResearchScope, SearchFilters
from ..text import normalize_text, quote_contained
from .dedupe import Deduper, DedupeResult, EvidenceText
from .prompts import annotate_prompt, map_prompt, narrative_prompt, plan_prompt, reflect_prompt
from .schemas import (
    AnnotationOutput,
    MapOutput,
    NarrativeOutput,
    PlanOutput,
    ReflectOutput,
)

_SCREEN_LIMITS = {"shallow": 3, "standard": 5, "deep": 8}
_DEPTH_MAX_ITERATIONS = {"shallow": 1, "standard": 3, "deep": 6}


def _emit(on_event: OnEvent | None, event: MimirEvent) -> None:
    if on_event is not None:
        on_event(event)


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


def _fetch(
    survivor_ids: list[str],
    evidence: dict[str, EvidenceText],
    processed_ids: set[str],
    on_event: OnEvent | None,
) -> int:
    """Fetch full text for new survivors lacking it; returns the number of calls made."""
    calls = 0
    for source_id in survivor_ids:
        if source_id in processed_ids:
            continue
        record = evidence[source_id]
        if record.tier == "full":
            continue
        calls += 1
        try:
            fetched = record.retriever.fetch_text(record.item)
        except Exception as exc:
            _emit(on_event, FetchFailed(source_id=source_id, reason=str(exc)))
            continue
        if fetched:
            record.text = fetched
            record.tier = "full"
    return calls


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


class _CountingLLM:
    """Wraps the LLMClient port so the engine can enforce call budgets."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self.calls = 0

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        self.calls += 1
        return self._llm.complete_structured(prompt, schema)


def _resolve_budget(budget: Budget | None, depth: str) -> tuple[int | None, int | None, int | None]:
    if budget is None:
        return _DEPTH_MAX_ITERATIONS[depth], None, None
    return budget.max_iterations, budget.max_llm_calls, budget.max_retriever_calls


def _build_coverage(
    mapped: MapOutput,
    findings: list[Finding],
    sub_questions: list[SubQuestion],
    verifier: Verifier | None,
    on_event: OnEvent | None,
) -> tuple[list[Coverage], list[Contradiction]]:
    mapped_coverage: dict[str, Coverage] = {}
    for coverage in mapped.coverage:
        if not 0 <= coverage.sub_question_index < len(sub_questions):
            _emit(
                on_event,
                InvalidLLMOutput(
                    stage="map",
                    reason=f"sub-question index out of range: {coverage.sub_question_index}",
                ),
            )
            continue
        question_id = sub_questions[coverage.sub_question_index].id
        if question_id in mapped_coverage:
            _emit(
                on_event,
                InvalidLLMOutput(stage="map", reason=f"duplicate coverage for {question_id}"),
            )
            continue
        supporter_ids: list[str] = []
        for index in coverage.supporting_finding_indices:
            if not 0 <= index < len(findings):
                _emit(
                    on_event,
                    InvalidLLMOutput(
                        stage="map", reason=f"finding index out of range: {index}"
                    ),
                )
                continue
            finding_id = findings[index].id
            if finding_id not in supporter_ids:
                supporter_ids.append(finding_id)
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
        left = contradiction.finding_index_a
        right = contradiction.finding_index_b
        if not (0 <= left < len(findings)) or not (0 <= right < len(findings)):
            _emit(
                on_event,
                InvalidLLMOutput(
                    stage="map",
                    reason=(
                        "contradiction finding index out of range: "
                        f"{contradiction.finding_index_a}, {contradiction.finding_index_b}"
                    ),
                ),
            )
            continue
        if left == right:
            _emit(
                on_event,
                InvalidLLMOutput(
                    stage="map",
                    reason=f"contradiction references the same finding twice: {left}",
                ),
            )
            continue
        contradictions.append(
            Contradiction(
                finding_a_id=findings[left].id,
                finding_b_id=findings[right].id,
                note=contradiction.note,
            )
        )
    return coverage, contradictions


def _annotate_survivors(
    survivor_ids: list[str],
    evidence: dict[str, EvidenceText],
    sub_questions: list[SubQuestion],
    processed_ids: set[str],
    findings: list[Finding],
    llm: _CountingLLM,
    on_event: OnEvent | None,
) -> list[Finding]:
    new_findings: list[Finding] = []
    for source_id in survivor_ids:
        if source_id in processed_ids:
            continue
        processed_ids.add(source_id)
        source_text = evidence[source_id].text
        if not source_text.strip():
            continue
        try:
            annotation = llm.complete_structured(
                annotate_prompt(source_text, sub_questions), AnnotationOutput
            )
        except (StructuredOutputError, LLMCallError) as exc:
            _emit(on_event, AnnotationFailed(source_id=source_id, reason=str(exc)))
            continue
        for annotated in annotation.findings:
            if any(
                not 0 <= index < len(sub_questions)
                for index in annotated.sub_question_indices
            ):
                _emit(
                    on_event,
                    InvalidLLMOutput(
                        stage="annotate",
                        reason=(
                            "sub-question index out of range in finding: "
                            f"{annotated.text}"
                        ),
                    ),
                )
                continue
            question_ids = [
                sub_questions[index].id for index in annotated.sub_question_indices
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
            finding = Finding(
                id=f"f_{len(findings) + 1:03d}",
                text=annotated.text,
                source_ref_id=source_id,
                evidence_quote=quote,
                verification="unverified",
                confidence=annotated.confidence,
                sub_question_ids=question_ids,
            )
            findings.append(finding)
            new_findings.append(finding)
    return new_findings


def _add_rabbit_holes(
    reflected: ReflectOutput,
    findings: list[Finding],
    rabbit_holes: list[RabbitHole],
    seen_questions: set[str],
) -> None:
    for hole in reflected.rabbit_holes:
        key = normalize_text(hole.question)
        if not key or key in seen_questions:
            continue
        indices = hole.sparked_by_finding_indices
        if not indices or any(index < 0 or index >= len(findings) for index in indices):
            continue
        seen_questions.add(key)
        finding_ids = [findings[index].id for index in indices]
        source_ids = list(dict.fromkeys(findings[index].source_ref_id for index in indices))
        rabbit_holes.append(
            RabbitHole(
                question=hole.question,
                rationale=hole.rationale,
                sparked_by_finding_ids=finding_ids,
                sparked_by_source_ids=source_ids,
            )
        )


def _build_narrative(output: NarrativeOutput, findings: list[Finding]) -> Narrative | None:
    themes: list[ThemeSynthesis] = []
    cited: list[str] = []
    for theme in output.per_theme_synthesis:
        resolved = [
            findings[index].id for index in theme.finding_indices if 0 <= index < len(findings)
        ]
        if not resolved:
            continue
        themes.append(
            ThemeSynthesis(theme=theme.theme, text=theme.text, finding_ids=resolved)
        )
        for finding_id in resolved:
            if finding_id not in cited:
                cited.append(finding_id)
    if not themes or not cited:
        return None
    return Narrative(
        executive_summary=output.executive_summary,
        per_theme_synthesis=themes,
        finding_ids_cited=cited,
    )


def compile(
    topic: str | ResearchScope,
    *,
    retrievers: list[Retriever],
    llm: LLMClient,
    verifier: Verifier | None = None,
    budget: Budget | None = None,
    narrative: bool = False,
    on_event: OnEvent | None = None,
) -> ResearchReport:
    """Run Mimir's agentic research loop: plan once, then reflect/re-query until done.

    Once planning succeeds, compile() always returns a ResearchReport. Annotate
    and narrative tolerate LLM failures (StructuredOutputError and LLMCallError)
    as skip-and-count with AnnotationFailed/NarrativeFailed events; map/reflect
    failures stop the loop with stop_reason="error" and a partial report.
    Retriever failures are fail-open with SearchFailed/FetchFailed events, and
    an iteration where every search failed stops with "error", never
    "convergence". Plan failures raise. Semantically invalid LLM output
    (out-of-range indices, duplicate coverage, self-contradictions) is skipped
    with InvalidLLMOutput events.
    """
    if not retrievers:
        raise ValueError("at least one retriever is required")
    scope = ResearchScope(topic=topic) if isinstance(topic, str) else topic
    max_iterations, max_llm_calls, max_retriever_calls = _resolve_budget(budget, scope.depth)
    counting_llm = _CountingLLM(llm)

    planned = counting_llm.complete_structured(
        plan_prompt(scope, seeded=bool(scope.sub_questions)), PlanOutput
    )
    question_texts = scope.sub_questions if scope.sub_questions else planned.sub_questions
    sub_questions = [
        SubQuestion(id=f"sq_{index:03d}", text=text)
        for index, text in enumerate(question_texts, start=1)
    ]
    pending: list[tuple[str, str]] = []
    ledger: set[str] = set()
    for query in planned.queries:
        if not 0 <= query.sub_question_index < len(sub_questions):
            _emit(
                on_event,
                InvalidLLMOutput(
                    stage="plan",
                    reason=f"sub-question index out of range: {query.sub_question_index}",
                ),
            )
            continue
        question_id = sub_questions[query.sub_question_index].id
        normalized = normalize_text(query.text)
        if normalized and normalized not in ledger:
            ledger.add(normalized)
            pending.append((question_id, query.text))

    filters = _search_filters(scope)
    deduper = Deduper()
    # Initialized empty so the all-searches-fail stop (which breaks before the
    # first deduper.result() call) still assembles a valid empty report.
    result = deduper.result()
    findings: list[Finding] = []
    processed_ids: set[str] = set()
    rabbit_holes: list[RabbitHole] = []
    seen_rabbit_questions: set[str] = set()
    contradictions: list[Contradiction] = []
    seen_contradiction_pairs: set[tuple[str, str]] = set()
    coverage: list[Coverage] = []
    total_received = 0
    retriever_calls = 0
    iteration = 0
    survivor_ids: list[str] = []
    stop_reason = ""
    stop_detail: str | None = None

    while True:
        iteration += 1
        _emit(on_event, IterationStarted(iteration=iteration))

        iteration_queries = pending
        pending = []
        received_this_iteration = 0
        retrieved_batch: list[tuple[RetrievedItem, Retriever, set[str]]] = []
        searches_run = 0
        search_failures = 0
        for question_id, query in iteration_queries:
            for retriever in retrievers:
                retriever_calls += 1
                searches_run += 1
                try:
                    items = retriever.search(query, filters)
                except Exception as exc:
                    _emit(
                        on_event,
                        SearchFailed(retriever=retriever.name, query=query, reason=str(exc)),
                    )
                    search_failures += 1
                    items = []
                received_this_iteration += len(items)
                retrieved_batch.extend((item, retriever, {question_id}) for item in items)
        total_received += received_this_iteration
        _emit(
            on_event,
            SourcesRetrieved(total=total_received, new_this_iteration=received_this_iteration),
        )

        if searches_run and search_failures == searches_run:
            stop_reason = "error"
            stop_detail = f"all {search_failures} retriever searches failed this iteration"
            break

        new_source_ids = deduper.add(retrieved_batch)
        result = deduper.result()
        survivor_ids = _screen(result, scope.depth)
        retriever_calls += _fetch(survivor_ids, result.evidence, processed_ids, on_event)

        new_findings = _annotate_survivors(
            survivor_ids,
            result.evidence,
            sub_questions,
            processed_ids,
            findings,
            counting_llm,
            on_event,
        )
        if verifier is not None and new_findings:
            replacements: dict[str, Finding] = {}
            for finding in new_findings:
                source_text = result.evidence[finding.source_ref_id].text
                if not source_text.strip():
                    continue
                try:
                    verdict = verifier.verify(finding.text, source_text)
                except Exception:
                    continue
                if not quote_contained(verdict.evidence_quote, source_text):
                    _emit(
                        on_event,
                        QuoteRejected(
                            finding_text=finding.text,
                            reason="verifier_quote_not_in_source",
                        ),
                    )
                    replacements[finding.id] = finding.model_copy(
                        update={"verification": "unverified", "evidence_quote": None}
                    )
                    continue
                replacements[finding.id] = finding.model_copy(
                    update={
                        "verification": verdict.verdict,
                        "evidence_quote": verdict.evidence_quote,
                    }
                )
            findings = [replacements.get(finding.id, finding) for finding in findings]

        counts = _coverage_counts(sub_questions, findings, survivor_ids, result)
        try:
            mapped = counting_llm.complete_structured(
                map_prompt(sub_questions, findings, counts), MapOutput
            )
        except (StructuredOutputError, LLMCallError) as exc:
            stop_reason = "error"
            stop_detail = f"map failed: {exc}"
            break
        coverage, new_contradictions = _build_coverage(
            mapped, findings, sub_questions, verifier, on_event
        )
        for contradiction in new_contradictions:
            pair = (contradiction.finding_a_id, contradiction.finding_b_id)
            if pair not in seen_contradiction_pairs:
                seen_contradiction_pairs.add(pair)
                contradictions.append(contradiction)

        _emit(
            on_event,
            CoverageMapped(strengths={item.sub_question_id: item.strength for item in coverage}),
        )
        gaps = [
            item.sub_question_id for item in coverage if item.strength in {"thin", "absent"}
        ]
        for question_id in gaps:
            _emit(on_event, GapDetected(sub_question_id=question_id))

        if not gaps:
            stop_reason = "coverage"
        elif not new_source_ids:
            stop_reason = "convergence"
        elif (max_llm_calls is not None and counting_llm.calls >= max_llm_calls) or (
            max_retriever_calls is not None and retriever_calls >= max_retriever_calls
        ):
            stop_reason = "budget"
        elif max_iterations is not None and iteration >= max_iterations:
            stop_reason = "max_iterations"
        else:
            try:
                reflected = counting_llm.complete_structured(
                    reflect_prompt(sub_questions, findings, counts, gaps, sorted(ledger)),
                    ReflectOutput,
                )
            except (StructuredOutputError, LLMCallError) as exc:
                stop_reason = "error"
                stop_detail = f"reflect failed: {exc}"
                break
            _add_rabbit_holes(reflected, findings, rabbit_holes, seen_rabbit_questions)
            fresh: list[tuple[str, str]] = []
            for follow_up in reflected.follow_ups:
                if not 0 <= follow_up.sub_question_index < len(sub_questions):
                    _emit(
                        on_event,
                        InvalidLLMOutput(
                            stage="reflect",
                            reason=(
                                "sub-question index out of range: "
                                f"{follow_up.sub_question_index}"
                            ),
                        ),
                    )
                    continue
                question_id = sub_questions[follow_up.sub_question_index].id
                normalized = normalize_text(follow_up.text)
                if normalized in ledger:
                    continue
                ledger.add(normalized)
                fresh.append((question_id, follow_up.text))
            if fresh:
                pending.extend(fresh)
                continue
            stop_reason = "convergence"
        break

    _emit(on_event, LoopStopped(reason=stop_reason, detail=stop_detail))

    final_sources: list[SourceRef] = []
    included_ids: set[str] = set()
    for source in result.sources:
        if source.id in survivor_ids:
            final_sources.append(
                source.model_copy(update={"text_tier": result.evidence[source.id].tier})
            )
            included_ids.add(source.id)
    finding_source_ids = {finding.source_ref_id for finding in findings}
    for source in result.sources:
        if source.id not in included_ids and source.id in finding_source_ids:
            final_sources.append(
                source.model_copy(update={"text_tier": result.evidence[source.id].tier})
            )
            included_ids.add(source.id)

    if coverage:
        unresolved_gaps = [
            item.sub_question_id for item in coverage if item.strength in {"thin", "absent"}
        ]
    else:
        # Map never ran (error stop): every question is honestly unresolved.
        unresolved_gaps = [question.id for question in sub_questions]
    narrative_value = None
    if narrative and findings:
        try:
            narrative_output = counting_llm.complete_structured(
                narrative_prompt(sub_questions, findings, coverage), NarrativeOutput
            )
            narrative_value = _build_narrative(narrative_output, findings)
        except (StructuredOutputError, LLMCallError) as exc:
            _emit(on_event, NarrativeFailed(reason=str(exc)))

    return ResearchReport(
        scope=scope,
        sub_questions=sub_questions,
        sources=final_sources,
        findings=findings,
        coverage=coverage,
        contradictions=contradictions,
        rabbit_holes=rabbit_holes,
        provenance=[
            FunnelStage(name="identified", count_in=total_received, count_out=total_received),
            FunnelStage(name="deduped", count_in=total_received, count_out=len(result.sources)),
            FunnelStage(
                name="screened",
                count_in=len(result.sources),
                count_out=len(final_sources),
            ),
            FunnelStage(
                name="resolved",
                count_in=len(final_sources),
                count_out=len(finding_source_ids),
            ),
        ],
        verifier=verifier.name if verifier else None,
        iterations_run=iteration,
        stop_reason=stop_reason,
        unresolved_gaps=unresolved_gaps,
        narrative=narrative_value,
        generated_at=datetime.now(UTC),
    )
