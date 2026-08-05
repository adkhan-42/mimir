from ..findings import Coverage, Finding, SubQuestion
from ..scope import ResearchScope


def plan_prompt(scope: ResearchScope, *, seeded: bool) -> str:
    recency = scope.recency_window.model_dump() if scope.recency_window else None
    instruction = (
        "Keep the supplied sub-questions verbatim and only generate queries."
        if seeded
        else "Propose 3–7 sub-questions and 1–3 focused queries per sub-question."
    )
    return (
        f"Research topic: {scope.topic}\n"
        f"Recency window: {recency}\n"
        f"Retriever hints: {scope.retriever_hints}\n"
        f"Seed sub-questions: {scope.sub_questions}\n"
        f"{instruction}\n"
        "Reference sub-questions only by their zero-based index."
    )


def annotate_prompt(source_text: str, sub_questions: list[SubQuestion]) -> str:
    questions = "\n".join(
        f"{index}: {question.text}" for index, question in enumerate(sub_questions)
    )
    return (
        "Extract atomic claims from this source. Evidence quotes must be verbatim passages "
        "copied exactly from the provided text; quotes not present in the text will be "
        "mechanically discarded. "
        "Reference sub-questions only by their zero-based index.\n"
        f"Sub-questions:\n{questions}\n"
        f"Source text:\n{source_text}"
    )


def map_prompt(
    sub_questions: list[SubQuestion],
    findings: list[Finding],
    counts: dict[str, dict[str, object]],
) -> str:
    questions = "\n".join(
        f"{index}: {question.text}; counts={counts[question.id]}"
        for index, question in enumerate(sub_questions)
    )
    finding_lines = "\n".join(
        f"{index}: {finding.text} (source={finding.source_ref_id}, "
        f"verification={finding.verification}, sub-questions={finding.sub_question_ids})"
        for index, finding in enumerate(findings)
    )
    return (
        "Map coverage from the supplied engine-computed counts and findings, not intuition. "
        "Coverage must follow the counts. Report contradictions only for genuine "
        "disagreement across sources. Reference sub-questions and findings only by their "
        "zero-based indices.\n"
        f"Sub-questions and counts:\n{questions}\n"
        f"Findings:\n{finding_lines}"
    )


def reflect_prompt(
    sub_questions: list[SubQuestion],
    findings: list[Finding],
    counts: dict[str, dict[str, object]],
    gaps: list[str],
    asked_queries: list[str],
) -> str:
    gap_lines = "\n".join(
        f"{index}: {question.text}; counts={counts[question.id]}"
        for index, question in enumerate(sub_questions)
        if question.id in gaps
    )
    finding_lines = "\n".join(
        f"{index}: {finding.text} (source={finding.source_ref_id}, "
        f"verification={finding.verification}, sub-questions={finding.sub_question_ids})"
        for index, finding in enumerate(findings)
    )
    asked = "\n".join(f"- {query}" for query in asked_queries)
    return (
        "Reflect on the ongoing research pass. Generate targeted follow-up queries ONLY for "
        "sub-questions with thin or absent coverage; each follow-up must reference a "
        "thin/absent sub-question by its zero-based index. Do not re-ask queries already "
        "asked. Out-of-scope but interesting adjacent topics go to rabbit holes, each "
        "grounded in at least one finding index. Reference sub-questions and findings only "
        "by their zero-based indices.\n"
        f"Thin/absent sub-questions and counts:\n{gap_lines}\n"
        f"Findings:\n{finding_lines}\n"
        f"Queries already asked:\n{asked}"
    )


def narrative_prompt(
    sub_questions: list[SubQuestion],
    findings: list[Finding],
    coverage: list[Coverage],
) -> str:
    finding_lines = "\n".join(
        f"{index}: {finding.text} (verification={finding.verification}, "
        f"source={finding.source_ref_id}, quote={finding.evidence_quote})"
        for index, finding in enumerate(findings)
    )
    coverage_lines = "\n".join(f"{item.sub_question_id}: {item.strength}" for item in coverage)
    return (
        "Write a research narrative strictly from the supplied findings. Every claim in the "
        "executive summary and every theme synthesis must trace to finding indices; do not "
        "introduce claims absent from the findings. Reference findings only by their "
        "zero-based indices.\n"
        f"Findings:\n{finding_lines}\n"
        f"Coverage:\n{coverage_lines}"
    )
