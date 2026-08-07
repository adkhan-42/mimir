import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mimir import (
    FakeLLM,
    FakeRetriever,
    FakeVerifier,
    RecencyWindow,
    ResearchScope,
    RetrievedItem,
    VerdictModel,
    compile,
)
from mimir.engine.prompts import annotate_prompt, map_prompt, plan_prompt
from mimir.engine.schemas import (
    AnnotatedFinding,
    AnnotationOutput,
    MapCoverage,
    MapOutput,
    NarrativeOutput,
    PlannedQuery,
    PlanOutput,
    ReflectOutput,
)
from mimir.events import AnnotationFailed, NarrativeFailed
from mimir.ports import StructuredOutputError

GOLDEN_PATH = Path(__file__).parent / "golden" / "report_phase2.json"


def item(
    title: str = "Source",
    *,
    snippet: str | None = None,
    full_text: str | None = None,
) -> RetrievedItem:
    return RetrievedItem(
        title=title,
        url=f"https://example.test/{title.lower().replace(' ', '-')}",
        doi=None,
        snippet=snippet,
        full_text=full_text,
        source_type="web",
        published=None,
        provenance="fake-retriever",
    )


def plan(*, questions: list[str] | None = None, query: str = "query") -> PlanOutput:
    return PlanOutput(
        sub_questions=questions or ["What does the evidence show?"],
        queries=[PlannedQuery(sub_question_index=0, text=query)],
    )


def annotation(
    *, quote: str | None = "Evidence supports the claim.", indices: list[int] | None = None
) -> AnnotationOutput:
    return AnnotationOutput(
        findings=[
            AnnotatedFinding(
                text="The evidence supports the claim.",
                evidence_quote=quote,
                confidence="high",
                sub_question_indices=[0] if indices is None else indices,
            )
        ]
    )


def mapped(*, strength: str = "thin", supporters: list[int] | None = None) -> MapOutput:
    return MapOutput(
        coverage=[
            MapCoverage(
                sub_question_index=0,
                strength=strength,  # type: ignore[arg-type]
                supporting_finding_indices=[0] if supporters is None else supporters,
            )
        ],
        contradictions=[],
    )


def scripted_llm(
    *,
    plan_output: PlanOutput | None = None,
    annotation_output: AnnotationOutput | None = None,
    map_output: MapOutput | None = None,
) -> FakeLLM:
    scripted = {
        PlanOutput: [plan_output or plan()],
        MapOutput: [map_output or mapped()],
        ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
    }
    if annotation_output is not None:
        scripted[AnnotationOutput] = [annotation_output]
    return FakeLLM(scripted)


def test_prompts_include_required_context_and_evidence_guards():
    scope = ResearchScope(
        topic="Topic",
        recency_window=RecencyWindow(year_min=2020, year_max=2026),
        retriever_hints={"jurisdiction": "US"},
    )
    assert "3–7" in plan_prompt(scope, seeded=False)
    assert "2020" in plan_prompt(scope, seeded=False)
    assert "jurisdiction" in plan_prompt(scope, seeded=False)
    assert "verbatim" in annotate_prompt("Source text", [])
    assert "mechanically discarded" in annotate_prompt("Source text", [])
    assert "counts" in map_prompt([], [], {})
    assert "contradictions" in map_prompt([], [], {})


def test_happy_path_without_verifier_returns_honest_valid_report():
    llm = scripted_llm(annotation_output=annotation())
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm)

    assert report.model_validate(report.model_dump()) == report
    assert [finding.verification for finding in report.findings] == ["unverified"]
    assert report.iterations_run == 1
    assert [(stage.name, stage.count_in, stage.count_out) for stage in report.provenance] == [
        ("identified", 1, 1),
        ("deduped", 1, 1),
        ("screened", 1, 1),
        ("resolved", 1, 1),
    ]
    assert report.unresolved_gaps == ["sq_001"]


def test_happy_path_with_verifier_keeps_strong_coverage_when_supported():
    llm = scripted_llm(annotation_output=annotation(), map_output=mapped(strength="strong"))
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, verifier=FakeVerifier())

    assert report.verifier == "fake-verifier"
    assert report.findings[0].verification == "verified"
    assert report.coverage[0].strength == "strong"


def test_annotation_quote_not_contained_is_discarded_and_emits_event():
    events = []
    llm = scripted_llm(annotation_output=annotation(quote="Invented quote"))
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.findings[0].evidence_quote is None
    assert report.findings[0].verification == "unverified"
    assert [
        (event.finding_text, event.reason) for event in events if hasattr(event, "finding_text")
    ] == [("The evidence supports the claim.", "quote_not_in_source")]


def test_verifier_quote_not_contained_is_discarded_and_emits_event():
    events = []
    llm = scripted_llm(annotation_output=annotation())
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    verifier = FakeVerifier(
        {
            "The evidence supports the claim.": VerdictModel(
                verdict="verified", evidence_quote="Invented"
            )
        }
    )

    report = compile(
        "Topic", retrievers=[retriever], llm=llm, verifier=verifier, on_event=events.append
    )

    assert report.findings[0].verification == "unverified"
    assert report.findings[0].evidence_quote is None
    assert [
        (event.finding_text, event.reason) for event in events if hasattr(event, "finding_text")
    ] == [("The evidence supports the claim.", "verifier_quote_not_in_source")]


def test_textless_source_skips_annotation_and_verification():
    llm = scripted_llm(map_output=MapOutput(coverage=[], contradictions=[]))
    retriever = FakeRetriever("fake-retriever", {"query": [item()]})
    verifier = FakeVerifier()

    report = compile("Topic", retrievers=[retriever], llm=llm, verifier=verifier)

    assert report.sources[0].text_tier == "none"
    assert report.findings == []
    assert [schema for _, schema in llm.calls] == [PlanOutput, MapOutput, ReflectOutput]


def test_fetch_upgrades_snippet_and_uses_full_text_for_annotation():
    llm = scripted_llm(annotation_output=annotation(quote="Full evidence supports the claim."))
    source = item(snippet="Short evidence.")
    retriever = FakeRetriever(
        "fake-retriever", {"query": [source]}, texts={"Source": "Full evidence supports the claim."}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm)

    assert report.sources[0].text_tier == "full"
    assert "Full evidence" in llm.calls[1][0]


@pytest.mark.parametrize(("depth", "count"), [("shallow", 3), ("standard", 5), ("deep", 8)])
def test_screen_keeps_first_n_sources_for_scope_depth(depth: str, count: int):
    sources = [item(f"Source {number}", full_text=f"Evidence {number}.") for number in range(10)]
    annotations = [
        AnnotationOutput(
            findings=[
                AnnotatedFinding(
                    text=f"Claim {number}",
                    evidence_quote=f"Evidence {number}.",
                    confidence="medium",
                    sub_question_indices=[0],
                )
            ]
        )
        for number in range(count)
    ]
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: annotations,
            MapOutput: [mapped(supporters=list(range(count)))],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever("fake-retriever", {"query": sources})

    report = compile(ResearchScope(topic="Topic", depth=depth), retrievers=[retriever], llm=llm)

    assert [source.title for source in report.sources] == [
        f"Source {number}" for number in range(count)
    ]
    assert report.provenance[2].count_in == 10
    assert report.provenance[2].count_out == count


def test_empty_retrieval_still_returns_an_honest_empty_report():
    llm = scripted_llm(map_output=MapOutput(coverage=[], contradictions=[]))
    retriever = FakeRetriever("fake-retriever", {"query": []})

    report = compile("Topic", retrievers=[retriever], llm=llm)

    assert report.findings == []
    assert report.coverage[0].strength == "absent"
    assert report.unresolved_gaps == ["sq_001"]
    assert [(stage.count_in, stage.count_out) for stage in report.provenance] == [(0, 0)] * 4


def test_seeded_scope_preserves_questions_and_plan_generates_only_queries():
    scope = ResearchScope(topic="Topic", sub_questions=["Keep this exactly."])
    llm = scripted_llm(
        plan_output=PlanOutput(
            sub_questions=["Ignored replacement"],
            queries=[PlannedQuery(sub_question_index=0, text="query")],
        ),
        map_output=MapOutput(coverage=[], contradictions=[]),
    )
    retriever = FakeRetriever("fake-retriever", {"query": []})

    report = compile(scope, retrievers=[retriever], llm=llm)

    assert [question.text for question in report.sub_questions] == ["Keep this exactly."]
    assert "Keep this exactly." in llm.calls[0][0]
    assert "only generate queries" in llm.calls[0][0]


def test_strong_coverage_is_capped_without_verified_supporter():
    llm = scripted_llm(annotation_output=annotation(), map_output=mapped(strength="strong"))
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    verifier = FakeVerifier(
        {
            "The evidence supports the claim.": VerdictModel(
                verdict="refuted", evidence_quote="Evidence supports the claim."
            )
        }
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, verifier=verifier)

    assert report.findings[0].verification == "refuted"
    assert report.coverage[0].strength == "thin"


@pytest.mark.parametrize(
    "plan_output",
    [
        PlanOutput(
            sub_questions=["Question"], queries=[PlannedQuery(sub_question_index=1, text="query")]
        ),
    ],
)
def test_out_of_range_llm_index_raises_value_error_without_a_report(plan_output: PlanOutput):
    llm = scripted_llm(plan_output=plan_output)

    with pytest.raises(ValueError, match="sub-question index"):
        compile("Topic", retrievers=[FakeRetriever("fake-retriever", {})], llm=llm)


def test_compile_rejects_empty_retrievers():
    with pytest.raises(ValueError, match="retriever"):
        compile("Topic", retrievers=[], llm=scripted_llm())


def test_annotate_failure_skips_source_and_emits_event():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [StructuredOutputError("bad json"), annotation()],
            MapOutput: [mapped(supporters=[0])],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {
            "query": [
                item("Failing source", full_text="Failing evidence."),
                item("Healthy source", full_text="Evidence supports the claim."),
            ]
        },
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert [finding.source_ref_id for finding in report.findings] == ["src_002"]
    assert [event for event in events if isinstance(event, AnnotationFailed)] == [
        AnnotationFailed(source_id="src_001", reason="bad json")
    ]


def test_annotate_failure_on_all_sources_still_returns_report():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [StructuredOutputError("bad json")],
            MapOutput: [MapOutput(coverage=[], contradictions=[])],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.findings == []
    assert report.coverage[0].strength == "absent"
    assert report.unresolved_gaps == ["sq_001"]
    assert any(isinstance(event, AnnotationFailed) for event in events)


def test_narrative_failure_returns_report_with_none_narrative():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped(supporters=[0])],
            NarrativeOutput: [StructuredOutputError("bad json")],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile(
        "Topic", retrievers=[retriever], llm=llm, on_event=events.append, narrative=True
    )

    assert report.narrative is None
    assert [event for event in events if isinstance(event, NarrativeFailed)] == [
        NarrativeFailed(reason="bad json")
    ]


def test_plan_failure_propagates_out_of_compile():
    llm = FakeLLM({PlanOutput: [StructuredOutputError("plan failed")]})

    with pytest.raises(StructuredOutputError, match="plan failed"):
        compile("Topic", retrievers=[FakeRetriever("fake-retriever", {})], llm=llm)


def test_phase2_happy_path_matches_golden():
    llm = scripted_llm(annotation_output=annotation())
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    report = compile("Topic", retrievers=[retriever], llm=llm)
    payload = report.model_dump(mode="json")
    payload["generated_at"] = datetime(2026, 8, 1, tzinfo=UTC).isoformat()
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    if os.environ.get("GOLDEN_OVERWRITE") == "1":
        GOLDEN_PATH.write_text(serialized, encoding="utf-8")
    assert serialized == GOLDEN_PATH.read_text(encoding="utf-8")
