from mimir import FakeLLM, FakeRetriever, RetrievedItem, compile
from mimir.engine.schemas import (
    MapCoverage,
    MapOutput,
    PlannedQuery,
    PlanOutput,
    ReflectOutput,
)


def test_pipeline_events_are_emitted_in_linear_pass_order():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [
                PlanOutput(
                    sub_questions=["What happened?"],
                    queries=[PlannedQuery(sub_question_index=0, text="query")],
                )
            ],
            MapOutput: [
                MapOutput(
                    coverage=[
                        MapCoverage(
                            sub_question_index=0,
                            strength="absent",
                            supporting_finding_indices=[],
                        )
                    ],
                    contradictions=[],
                )
            ],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    item = RetrievedItem(
        title="No text",
        url=None,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="fake-retriever",
    )

    compile(
        "Topic",
        retrievers=[FakeRetriever("fake-retriever", {"query": [item]})],
        llm=llm,
        on_event=events.append,
    )

    assert [type(event).__name__ for event in events] == [
        "IterationStarted",
        "SourcesRetrieved",
        "CoverageMapped",
        "GapDetected",
        "LoopStopped",
    ]
    assert events[1].total == events[1].new_this_iteration == 1
    assert events[-1].reason == "convergence"
