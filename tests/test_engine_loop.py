import json
import os
from datetime import UTC, datetime
from pathlib import Path

from mimir import (
    Budget,
    FakeLLM,
    FakeRetriever,
    FakeVerifier,
    ResearchScope,
    RetrievedItem,
    compile,
)
from mimir.engine.prompts import narrative_prompt, reflect_prompt
from mimir.engine.schemas import (
    AnnotatedFinding,
    AnnotationOutput,
    MapContradiction,
    MapCoverage,
    MapOutput,
    NarrativeOutput,
    NarrativeTheme,
    PlannedQuery,
    PlanOutput,
    ReflectFollowUp,
    ReflectOutput,
    ReflectRabbitHole,
)

PHASE2_GOLDEN_PATH = Path(__file__).parent / "golden" / "report_phase2.json"
PHASE3_GOLDEN_PATH = Path(__file__).parent / "golden" / "report_phase3.json"
PINNED_GENERATED_AT = datetime(2026, 8, 1, tzinfo=UTC)


def item(
    title: str,
    *,
    full_text: str | None = None,
    doi: str | None = None,
    provenance: str = "fake-retriever",
) -> RetrievedItem:
    return RetrievedItem(
        title=title,
        url=f"https://example.test/{title.lower().replace(' ', '-')}",
        doi=doi,
        snippet=None,
        full_text=full_text,
        source_type="web",
        published=None,
        provenance=provenance,
    )


def plan(*, questions: list[str], queries: list[tuple[int, str]]) -> PlanOutput:
    return PlanOutput(
        sub_questions=questions,
        queries=[PlannedQuery(sub_question_index=index, text=text) for index, text in queries],
    )


def annotation(*, text: str, quote: str, indices: list[int]) -> AnnotationOutput:
    return AnnotationOutput(
        findings=[
            AnnotatedFinding(
                text=text,
                evidence_quote=quote,
                confidence="high",
                sub_question_indices=indices,
            )
        ]
    )


def mapped(
    *,
    entries: list[tuple[int, str, list[int]]],
    contradictions: list[tuple[int, int, str]] | None = None,
) -> MapOutput:
    return MapOutput(
        coverage=[
            MapCoverage(
                sub_question_index=index,
                strength=strength,
                supporting_finding_indices=supporters,
            )
            for index, strength, supporters in entries
        ],
        contradictions=[
            MapContradiction(finding_index_a=left, finding_index_b=right, note=note)
            for left, right, note in (contradictions or [])
        ],
    )


def reflect(
    *,
    follow_ups: list[tuple[int, str]] | None = None,
    rabbit_holes: list[ReflectRabbitHole] | None = None,
) -> ReflectOutput:
    return ReflectOutput(
        follow_ups=[
            ReflectFollowUp(sub_question_index=index, text=text)
            for index, text in (follow_ups or [])
        ],
        rabbit_holes=rabbit_holes or [],
    )


def hole(
    question: str,
    indices: list[int],
    rationale: str = "Interesting adjacent topic.",
) -> ReflectRabbitHole:
    return ReflectRabbitHole(
        question=question, rationale=rationale, sparked_by_finding_indices=indices
    )


class CountingVerifier:
    """Delegating verifier that counts verify() calls."""

    def __init__(self, inner: FakeVerifier) -> None:
        self._inner = inner
        self.name = inner.name
        self.calls = 0

    def verify(self, claim: str, source_text: str) -> object:
        self.calls += 1
        return self._inner.verify(claim, source_text)


def two_iteration_llm() -> FakeLLM:
    """Scripted LLM for the standard strengthening run shared across tests."""
    return FakeLLM(
        {
            PlanOutput: [
                plan(
                    questions=["What is Q1?", "What is Q2?"],
                    queries=[(0, "q1"), (1, "q2")],
                )
            ],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q2.", indices=[1]),
                annotation(text="Gamma claim", quote="Gamma evidence for Q2.", indices=[1]),
            ],
            MapOutput: [
                mapped(entries=[(0, "strong", [0]), (1, "thin", [1])]),
                mapped(entries=[(0, "strong", [0]), (1, "strong", [1, 2])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(1, "q2-followup")])],
        }
    )


def two_iteration_retriever() -> FakeRetriever:
    return FakeRetriever(
        "fake-retriever",
        {
            "q1": [item("Alpha source", full_text="Alpha evidence for Q1.")],
            "q2": [item("Beta source", full_text="Beta evidence for Q2.")],
            "q2-followup": [item("Gamma source", full_text="Gamma evidence for Q2.")],
        },
    )


def test_1_two_iteration_strengthening_stops_on_coverage():
    events = []
    llm = two_iteration_llm()

    report = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=llm,
        on_event=events.append,
    )

    assert report.iterations_run == 2
    assert report.unresolved_gaps == []
    assert [coverage.strength for coverage in report.coverage] == ["strong", "strong"]
    assert events[-1].reason == "coverage"


def test_2_convergence_when_follow_up_returns_only_already_seen_items():
    events = []
    alpha = item("Alpha source", full_text="Alpha evidence for Q1.")
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [
                mapped(entries=[(0, "thin", [0])]),
                mapped(entries=[(0, "thin", [0])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(0, "q2")])],
        }
    )

    report = compile(
        "Topic",
        retrievers=[FakeRetriever("fake-retriever", {"q1": [alpha], "q2": [alpha]})],
        llm=llm,
        on_event=events.append,
    )

    assert report.iterations_run == 2
    assert len(report.sources) == 1
    assert events[-1].reason == "convergence"


def test_3_ledger_deduplicates_repeated_query_and_stops_on_convergence():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect(follow_ups=[(0, "q1")])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert [query for query, _ in retriever.calls] == ["q1"]
    assert events[-1].reason == "convergence"
    assert report.iterations_run == 1


def test_4_empty_reflect_stops_on_convergence_without_extra_retriever_calls():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert [query for query, _ in retriever.calls] == ["q1"]
    assert events[-1].reason == "convergence"
    assert report.iterations_run == 1


def test_5_max_iterations_stops_with_honest_unresolved_gaps():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q1.", indices=[0]),
            ],
            MapOutput: [
                mapped(entries=[(0, "thin", [0])]),
                mapped(entries=[(0, "thin", [0, 1])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(0, "q2")])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {
            "q1": [item("Alpha source", full_text="Alpha evidence for Q1.")],
            "q2": [item("Beta source", full_text="Beta evidence for Q1.")],
        },
    )

    report = compile(
        "Topic",
        retrievers=[retriever],
        llm=llm,
        budget=Budget(max_iterations=2),
        on_event=events.append,
    )

    assert report.iterations_run == 2
    assert events[-1].reason == "max_iterations"
    assert report.unresolved_gaps == ["sq_001"]
    assert report.model_validate(report.model_dump()) == report


def test_6_call_budget_stops_with_a_valid_partial_report():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
        }
    )

    report = compile(
        "Topic",
        retrievers=[
            FakeRetriever(
                "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
            )
        ],
        llm=llm,
        budget=Budget(max_llm_calls=3),
        on_event=events.append,
    )

    assert report.iterations_run == 1
    assert events[-1].reason == "budget"
    assert [schema for _, schema in llm.calls] == [PlanOutput, AnnotationOutput, MapOutput]
    assert report.model_validate(report.model_dump()) == report


def test_6b_retriever_call_budget_stops_with_a_valid_partial_report():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
    )

    report = compile(
        "Topic",
        retrievers=[retriever],
        llm=llm,
        budget=Budget(max_retriever_calls=1),
        on_event=events.append,
    )

    assert report.iterations_run == 1
    assert events[-1].reason == "budget"
    assert [query for query, _ in retriever.calls] == ["q1"]
    assert report.model_validate(report.model_dump()) == report


def test_7_budget_exceeded_mid_iteration_completes_the_iteration():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q1.", indices=[0]),
            ],
            MapOutput: [
                mapped(entries=[(0, "thin", [0])]),
                mapped(entries=[(0, "thin", [0, 1])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(0, "q2")])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {
            "q1": [item("Alpha source", full_text="Alpha evidence for Q1.")],
            "q2": [item("Beta source", full_text="Beta evidence for Q1.")],
        },
    )

    report = compile(
        "Topic",
        retrievers=[retriever],
        llm=llm,
        budget=Budget(max_llm_calls=5),
        on_event=events.append,
    )

    assert report.iterations_run == 2
    assert events[-1].reason == "budget"
    assert len(report.findings) == 2
    assert report.model_validate(report.model_dump()) == report


def test_8_depth_defaults_control_iterations_and_reflect():
    shallow_llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
        }
    )
    shallow_events = []
    shallow = compile(
        ResearchScope(topic="Topic", depth="shallow"),
        retrievers=[
            FakeRetriever(
                "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
            )
        ],
        llm=shallow_llm,
        on_event=shallow_events.append,
    )

    assert shallow.iterations_run == 1
    assert shallow_events[-1].reason == "max_iterations"
    assert [schema for _, schema in shallow_llm.calls] == [
        PlanOutput,
        AnnotationOutput,
        MapOutput,
    ]

    standard = compile("Topic", retrievers=[two_iteration_retriever()], llm=two_iteration_llm())

    assert standard.iterations_run == 2
    assert standard.iterations_run <= 3


def test_9_stable_ids_across_iterations_and_sequence_continuation():
    report = compile("Topic", retrievers=[two_iteration_retriever()], llm=two_iteration_llm())

    assert [source.id for source in report.sources] == ["src_001", "src_002", "src_003"]
    assert [finding.id for finding in report.findings] == ["f_001", "f_002", "f_003"]
    assert [question.id for question in report.sub_questions] == ["sq_001", "sq_002"]
    assert [finding.source_ref_id for finding in report.findings] == [
        "src_001",
        "src_002",
        "src_003",
    ]


def test_10_cross_iteration_dedupe_unions_corroborating_retrievers():
    events = []
    first = item(
        "Alpha source", full_text="Alpha evidence for Q1.", doi="10.1000/alpha", provenance="one"
    )
    second = item(
        "Alpha again", full_text="Alpha evidence for Q1.", doi="10.1000/alpha", provenance="two"
    )
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [
                mapped(entries=[(0, "thin", [0])]),
                mapped(entries=[(0, "thin", [0])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(0, "q2")])],
        }
    )

    report = compile(
        "Topic",
        retrievers=[FakeRetriever("fake-retriever", {"q1": [first], "q2": [second]})],
        llm=llm,
        on_event=events.append,
    )

    assert len(report.sources) == 1
    assert report.sources[0].doi == "10.1000/alpha"
    assert report.sources[0].corroborating_retrievers == ["one", "two"]
    assert events[-1].reason == "convergence"


def test_11_no_reannotation_and_displaced_source_integrity():
    events = []
    alpha = item("Alpha source", full_text="Alpha evidence for Q1.", doi="10.1000/alpha")
    beta = item("Beta source", full_text="Beta evidence for Q2.")
    charlie = item("Charlie source", full_text="Charlie evidence for Q2.")
    delta = item("Delta source", full_text="Delta evidence for Q2.")
    echo = item("Echo source", full_text="Echo evidence for Q2.")
    foxtrot = item("Foxtrot source", full_text="Foxtrot evidence for Q2.")
    same_work_as_alpha = item(
        "Gamma same work", full_text="Gamma evidence for Q2.", doi="10.1000/alpha"
    )
    llm = FakeLLM(
        {
            PlanOutput: [
                plan(
                    questions=["What is Q1?", "What is Q2?"],
                    queries=[(0, "q1"), (1, "q2")],
                )
            ],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q2.", indices=[1]),
                annotation(text="Charlie claim", quote="Charlie evidence for Q2.", indices=[1]),
                annotation(text="Delta claim", quote="Delta evidence for Q2.", indices=[1]),
                annotation(text="Echo claim", quote="Echo evidence for Q2.", indices=[1]),
                annotation(text="Foxtrot claim", quote="Foxtrot evidence for Q2.", indices=[1]),
            ],
            MapOutput: [
                mapped(entries=[(0, "strong", [0]), (1, "thin", [1, 2, 3, 4, 5])]),
                mapped(entries=[(0, "strong", [0]), (1, "thin", [1, 2, 3, 4, 5])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(1, "followup")])],
        }
    )

    report = compile(
        "Topic",
        retrievers=[
            FakeRetriever(
                "fake-retriever",
                {
                    "q1": [alpha],
                    "q2": [beta, charlie, delta, echo, foxtrot],
                    "followup": [same_work_as_alpha],
                },
            )
        ],
        llm=llm,
        on_event=events.append,
    )

    assert sum(1 for _, schema in llm.calls if schema is AnnotationOutput) == 6
    assert [source.id for source in report.sources] == [
        "src_001",
        "src_002",
        "src_003",
        "src_004",
        "src_005",
        "src_006",
    ]
    assert any(finding.source_ref_id == "src_006" for finding in report.findings)
    assert events[-1].reason == "convergence"


def test_12_verify_once_per_finding_across_the_run():
    verifier = CountingVerifier(FakeVerifier())
    llm = FakeLLM(
        {
            PlanOutput: [
                plan(
                    questions=["What is Q1?", "What is Q2?"],
                    queries=[(0, "q1"), (1, "q2")],
                )
            ],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q2.", indices=[1]),
                annotation(text="Gamma claim", quote="Gamma evidence for Q2.", indices=[1]),
            ],
            MapOutput: [
                mapped(entries=[(0, "strong", [0]), (1, "thin", [1])]),
                mapped(entries=[(0, "strong", [0]), (1, "strong", [1, 2])]),
            ],
            ReflectOutput: [reflect(follow_ups=[(1, "q2-followup")])],
        }
    )

    report = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=llm,
        verifier=verifier,
    )

    assert verifier.calls == 3
    assert verifier.calls == len(report.findings)
    assert all(finding.verification == "verified" for finding in report.findings)


def test_12b_contradictions_accumulate_without_duplicates_across_iterations():
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q1.", indices=[0]),
                annotation(text="Gamma claim", quote="Gamma evidence for Q1.", indices=[0]),
            ],
            MapOutput: [
                mapped(
                    entries=[(0, "thin", [0, 1])],
                    contradictions=[(0, 1, "A disagrees with B.")],
                ),
                mapped(
                    entries=[(0, "strong", [0, 1, 2])],
                    contradictions=[
                        (0, 1, "A and B genuinely disagree."),
                        (1, 2, "B disagrees with C."),
                    ],
                ),
            ],
            ReflectOutput: [reflect(follow_ups=[(0, "q2")])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {
            "q1": [
                item("Alpha source", full_text="Alpha evidence for Q1."),
                item("Beta source", full_text="Beta evidence for Q1."),
            ],
            "q2": [item("Gamma source", full_text="Gamma evidence for Q1.")],
        },
    )

    report = compile("Topic", retrievers=[retriever], llm=llm)

    assert report.iterations_run == 2
    assert [(c.finding_a_id, c.finding_b_id, c.note) for c in report.contradictions] == [
        ("f_001", "f_002", "A disagrees with B."),
        ("f_002", "f_003", "B disagrees with C."),
    ]


def test_13_rabbit_holes_grounded_deduped_and_dropped_when_ungrounded():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0]),
                annotation(text="Beta claim", quote="Beta evidence for Q1.", indices=[0]),
                annotation(text="Gamma claim", quote="Gamma evidence for Q1.", indices=[0]),
            ],
            MapOutput: [
                mapped(entries=[(0, "thin", [0])]),
                mapped(entries=[(0, "thin", [0, 1])]),
                mapped(entries=[(0, "strong", [0, 1, 2])]),
            ],
            ReflectOutput: [
                reflect(
                    follow_ups=[(0, "q2")],
                    rabbit_holes=[hole("Rabbit?", [0]), hole("Bad hole?", [99])],
                ),
                reflect(follow_ups=[(0, "q3")], rabbit_holes=[hole("Rabbit?", [0])]),
            ],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {
            "q1": [item("Alpha source", full_text="Alpha evidence for Q1.")],
            "q2": [item("Beta source", full_text="Beta evidence for Q1.")],
            "q3": [item("Gamma source", full_text="Gamma evidence for Q1.")],
        },
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.iterations_run == 3
    assert events[-1].reason == "coverage"
    assert len(report.rabbit_holes) == 1
    assert report.rabbit_holes[0].question == "Rabbit?"
    assert report.rabbit_holes[0].sparked_by_finding_ids == ["f_001"]
    assert report.rabbit_holes[0].sparked_by_source_ids == ["src_001"]


def test_14_narrative_opt_in_resolves_and_falls_soft():
    retriever = FakeRetriever(
        "fake-retriever", {"q1": [item("Alpha source", full_text="Alpha evidence for Q1.")]}
    )

    cited_llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="The evidence is clear.",
                    per_theme_synthesis=[
                        NarrativeTheme(theme="Main", text="Supported.", finding_indices=[0])
                    ],
                )
            ],
        }
    )
    cited = compile("Topic", retrievers=[retriever], llm=cited_llm, narrative=True)

    assert cited.narrative is not None
    assert cited.narrative.finding_ids_cited == ["f_001"]
    assert cited.narrative.per_theme_synthesis[0].finding_ids == ["f_001"]
    assert cited_llm.calls[-1][1] is NarrativeOutput

    partial_llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="The evidence is clear.",
                    per_theme_synthesis=[
                        NarrativeTheme(
                            theme="Main", text="Supported.", finding_indices=[0, 99]
                        )
                    ],
                )
            ],
        }
    )
    partial = compile("Topic", retrievers=[retriever], llm=partial_llm, narrative=True)

    assert partial.narrative is not None
    assert partial.narrative.finding_ids_cited == ["f_001"]

    empty_llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="The evidence is clear.",
                    per_theme_synthesis=[
                        NarrativeTheme(theme="Main", text="Supported.", finding_indices=[])
                    ],
                )
            ],
        }
    )
    empty = compile("Topic", retrievers=[retriever], llm=empty_llm, narrative=True)

    assert empty.narrative is None

    base_llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["Q1?"], queries=[(0, "q1")])],
            AnnotationOutput: [
                annotation(text="Alpha claim", quote="Alpha evidence for Q1.", indices=[0])
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
        }
    )
    default = compile("Topic", retrievers=[retriever], llm=base_llm)

    assert default.narrative is None
    assert all(schema is not NarrativeOutput for _, schema in base_llm.calls)


def test_15_two_iteration_event_sequence_in_order():
    events = []
    llm = two_iteration_llm()

    compile("Topic", retrievers=[two_iteration_retriever()], llm=llm, on_event=events.append)

    assert [type(event).__name__ for event in events] == [
        "IterationStarted",
        "SourcesRetrieved",
        "CoverageMapped",
        "GapDetected",
        "IterationStarted",
        "SourcesRetrieved",
        "CoverageMapped",
        "LoopStopped",
    ]
    assert events[1].total == 2
    assert events[1].new_this_iteration == 2
    assert events[5].total == 3
    assert events[5].new_this_iteration == 1
    assert events[7].reason == "coverage"


def test_16_phase2_preservation_with_empty_reflect():
    llm = FakeLLM(
        {
            PlanOutput: [plan(questions=["What does the evidence show?"], queries=[(0, "query")])],
            AnnotationOutput: [
                annotation(
                    text="The evidence supports the claim.",
                    quote="Evidence supports the claim.",
                    indices=[0],
                )
            ],
            MapOutput: [mapped(entries=[(0, "thin", [0])])],
            ReflectOutput: [reflect()],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever",
        {"query": [item("Source", full_text="Evidence supports the claim.")]},
    )

    report = compile("Topic", retrievers=[retriever], llm=llm)

    assert report.iterations_run == 1
    payload = report.model_dump(mode="json")
    payload["generated_at"] = PINNED_GENERATED_AT.isoformat()
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    assert serialized == PHASE2_GOLDEN_PATH.read_text(encoding="utf-8")


def test_17_two_iteration_run_matches_phase3_golden():
    report = compile("Topic", retrievers=[two_iteration_retriever()], llm=two_iteration_llm())
    payload = report.model_dump(mode="json")
    payload["generated_at"] = PINNED_GENERATED_AT.isoformat()
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    if os.environ.get("GOLDEN_OVERWRITE") == "1":
        PHASE3_GOLDEN_PATH.write_text(serialized, encoding="utf-8")
    assert serialized == PHASE3_GOLDEN_PATH.read_text(encoding="utf-8")


def test_phase3_prompts_include_required_context():
    assert "thin or absent" in reflect_prompt([], [], {}, ["sq_001"], ["q1"])
    assert "Queries already asked" in reflect_prompt([], [], {}, ["sq_001"], ["q1"])
    assert "rabbit holes" in reflect_prompt([], [], {}, ["sq_001"], ["q1"])
    assert "finding indices" in narrative_prompt([], [], [])
    assert "Coverage" in narrative_prompt([], [], [])
