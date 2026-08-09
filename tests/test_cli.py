from mimir import FakeLLM, FakeRetriever, ResearchReport, RetrievedItem
from mimir.cli import main
from mimir.engine.schemas import (
    AnnotatedFinding,
    AnnotationOutput,
    MapCoverage,
    MapOutput,
    NarrativeOutput,
    NarrativeTheme,
    PlannedQuery,
    PlanOutput,
    ReflectOutput,
)
from mimir.ports import LLMCallError, StructuredOutputError

EXPECTED_HAPPY_PROGRESS = [
    "── iteration 1",
    "retrieved 2 new (2 total)",
    "coverage: sq_001: strong, sq_002: strong",
    "stopped: coverage",
]


def _item(title: str, full_text: str) -> RetrievedItem:
    return RetrievedItem(
        title=title,
        url=f"https://example.test/{title.lower().replace(' ', '-')}",
        doi=None,
        snippet=None,
        full_text=full_text,
        source_type="web",
        published=None,
        provenance="fake-retriever",
    )


def _plan(questions: list[str], queries: list[tuple[int, str]]) -> PlanOutput:
    return PlanOutput(
        sub_questions=questions,
        queries=[PlannedQuery(sub_question_index=index, text=text) for index, text in queries],
    )


def _annotation(text: str, quote: str, indices: list[int]) -> AnnotationOutput:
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


def _mapped(entries: list[tuple[int, str, list[int]]]) -> MapOutput:
    return MapOutput(
        coverage=[
            MapCoverage(
                sub_question_index=index,
                strength=strength,
                supporting_finding_indices=supporters,
            )
            for index, strength, supporters in entries
        ],
        contradictions=[],
    )


def _happy_retriever() -> FakeRetriever:
    return FakeRetriever(
        "fake-retriever",
        {
            "q1": [_item("Alpha source", "Alpha evidence for Q1.")],
            "q2": [_item("Beta source", "Beta evidence for Q2.")],
        },
    )


def _happy_llm() -> FakeLLM:
    return FakeLLM(
        {
            PlanOutput: [_plan(["What is Q1?", "What is Q2?"], [(0, "q1"), (1, "q2")])],
            AnnotationOutput: [
                _annotation("Alpha claim", "Alpha evidence for Q1.", [0]),
                _annotation("Beta claim", "Beta evidence for Q2.", [1]),
            ],
            MapOutput: [_mapped([(0, "strong", [0]), (1, "strong", [1])])],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="Both questions are answered.",
                    per_theme_synthesis=[
                        NarrativeTheme(theme="Answers", text="Answered.", finding_indices=[0, 1])
                    ],
                )
            ],
        }
    )


def _rejected_quote_retriever() -> FakeRetriever:
    return FakeRetriever(
        "fake-retriever",
        {"q1": [_item("Alpha source", "Alpha evidence for Q1.")]},
    )


def _rejected_quote_llm() -> FakeLLM:
    return FakeLLM(
        {
            PlanOutput: [_plan(["Q1?"], [(0, "q1")])],
            AnnotationOutput: [
                _annotation("Alpha claim", "This quote is not in the source.", [0])
            ],
            MapOutput: [_mapped([(0, "strong", [0])])],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="Summary.",
                    per_theme_synthesis=[
                        NarrativeTheme(theme="Theme", text="Answered.", finding_indices=[0])
                    ],
                )
            ],
        }
    )


def _annotation_failing_llm() -> FakeLLM:
    return FakeLLM(
        {
            PlanOutput: [_plan(["What is Q1?"], [(0, "q1")])],
            AnnotationOutput: [StructuredOutputError("bad output")],
            MapOutput: [_mapped([(0, "absent", [])])],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )


def _narrative_failing_llm() -> FakeLLM:
    return FakeLLM(
        {
            PlanOutput: [_plan(["What is Q1?"], [(0, "q1")])],
            AnnotationOutput: [_annotation("Alpha claim", "Alpha evidence for Q1.", [0])],
            MapOutput: [_mapped([(0, "strong", [0])])],
            NarrativeOutput: [StructuredOutputError("bad output")],
        }
    )


def test_13_happy_path_writes_report_files_with_narrative_on(tmp_path, capsys):
    out = tmp_path / "out"

    rc = main(["Topic", "--out", str(out)], retrievers=[_happy_retriever()], llm=_happy_llm())

    assert rc == 0
    assert (out / "report.json").exists()
    assert (out / "report.md").exists()
    report = ResearchReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert report.narrative is not None
    assert "## Summary" in (out / "report.md").read_text(encoding="utf-8")
    stdout = capsys.readouterr().out
    assert str(out / "report.json") in stdout
    assert str(out / "report.md") in stdout


def test_14_no_narrative_writes_null_narrative(tmp_path):
    out = tmp_path / "out"

    rc = main(
        ["Topic", "--no-narrative", "--out", str(out)],
        retrievers=[_happy_retriever()],
        llm=_happy_llm(),
    )

    assert rc == 0
    report = ResearchReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert report.narrative is None
    assert "## Summary" not in (out / "report.md").read_text(encoding="utf-8")


def test_15_progress_lines_hit_stderr_in_order(tmp_path, capsys):
    rc = main(
        ["Topic", "--out", str(tmp_path / "out")],
        retrievers=[_happy_retriever()],
        llm=_happy_llm(),
    )

    assert rc == 0
    lines = capsys.readouterr().err.splitlines()
    assert lines == EXPECTED_HAPPY_PROGRESS


def test_16_verbose_adds_quote_rejected_lines(tmp_path, capsys):
    plain = main(
        ["Topic", "--out", str(tmp_path / "plain")],
        retrievers=[_rejected_quote_retriever()],
        llm=_rejected_quote_llm(),
    )
    assert plain == 0
    plain_lines = capsys.readouterr().err.splitlines()
    assert "quote rejected" not in "\n".join(plain_lines)

    verbose = main(
        ["Topic", "--verbose", "--out", str(tmp_path / "verbose")],
        retrievers=[_rejected_quote_retriever()],
        llm=_rejected_quote_llm(),
    )
    assert verbose == 0
    verbose_lines = capsys.readouterr().err.splitlines()
    assert "quote rejected: Alpha claim (quote_not_in_source)" in verbose_lines
    assert verbose_lines.index("quote rejected: Alpha claim (quote_not_in_source)") < (
        verbose_lines.index("stopped: coverage")
    )


def test_17_annotation_failure_prints_warning_and_still_writes_report(tmp_path, capsys):
    out = tmp_path / "out"

    rc = main(
        ["Topic", "--out", str(out)],
        retrievers=[_rejected_quote_retriever()],
        llm=_annotation_failing_llm(),
    )

    assert rc == 0
    assert (out / "report.json").exists()
    assert "annotation failed: src_001 (bad output)" in capsys.readouterr().err


def test_18_narrative_failure_prints_warning_and_writes_null_narrative(tmp_path, capsys):
    out = tmp_path / "out"

    rc = main(
        ["Topic", "--out", str(out)],
        retrievers=[_rejected_quote_retriever()],
        llm=_narrative_failing_llm(),
    )

    assert rc == 0
    report = ResearchReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert report.narrative is None
    assert "narrative failed: (bad output)" in capsys.readouterr().err


def test_19_missing_config_returns_2_with_clean_message_and_no_files(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("MIMIR_MODEL", raising=False)
    # Keep this test hermetic: a real .env in the repo root would otherwise
    # re-populate the credentials load_dotenv() restores inside main().
    monkeypatch.setattr("mimir.cli.load_dotenv", lambda *args, **kwargs: None)
    out = tmp_path / "out"

    rc = main(["Topic", "--out", str(out)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "TAVILY_API_KEY" in err
    assert "Traceback" not in err
    assert not out.exists()

    monkeypatch.setenv("TAVILY_API_KEY", "")
    rc = main(["Topic", "--out", str(out)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "TAVILY_API_KEY" in err
    assert "Traceback" not in err
    assert not out.exists()

    rc = main(["Topic", "--out", str(out)], retrievers=[_happy_retriever()])
    assert rc == 2
    err = capsys.readouterr().err
    assert "MIMIR_MODEL" in err
    assert "Traceback" not in err
    assert not out.exists()


def test_20_written_report_json_round_trips(tmp_path):
    out = tmp_path / "out"

    rc = main(["Topic", "--out", str(out)], retrievers=[_happy_retriever()], llm=_happy_llm())

    assert rc == 0
    report = ResearchReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert report.scope.topic == "Topic"
    assert report.findings
    assert report.coverage


def test_21_load_dotenv_called_when_main_runs(tmp_path, monkeypatch):
    calls = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr("mimir.cli.load_dotenv", recorder)

    rc = main(
        ["Topic", "--out", str(tmp_path / "out")],
        retrievers=[_happy_retriever()],
        llm=_happy_llm(),
    )

    assert rc == 0
    assert calls == [((), {})]


def test_22_load_dotenv_runs_before_credential_check(tmp_path, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("MIMIR_MODEL", raising=False)
    calls = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr("mimir.cli.load_dotenv", recorder)

    rc = main(["Topic", "--out", str(tmp_path / "out")])

    assert rc == 2
    assert calls == [((), {})]


def test_23_plan_llm_call_error_returns_1_clean_message_no_files(tmp_path, capsys):
    out = tmp_path / "out"
    llm = FakeLLM({PlanOutput: [LLMCallError("rate limited")]})

    rc = main(["Topic", "--out", str(out)], retrievers=[_happy_retriever()], llm=llm)

    assert rc == 1
    err = capsys.readouterr().err
    assert "error: LLM call failed: rate limited" in err
    assert "Traceback" not in err
    assert not (out / "report.json").exists()


def test_24_keyboard_interrupt_returns_130(tmp_path, capsys):
    llm = FakeLLM({PlanOutput: [KeyboardInterrupt()]})

    rc = main(["Topic", "--out", str(tmp_path / "out")], retrievers=[_happy_retriever()], llm=llm)

    assert rc == 130
    assert "interrupted" in capsys.readouterr().err


def test_25_search_failure_prints_warning_and_writes_error_stop_report(tmp_path, capsys):
    out = tmp_path / "out"
    retriever = FakeRetriever(
        "fake-retriever", {}, search_errors={"q1": RuntimeError("tavily down")}
    )
    llm = FakeLLM({PlanOutput: [_plan(["Q1?"], [(0, "q1")])]})

    rc = main(["Topic", "--out", str(out)], retrievers=[retriever], llm=llm)

    assert rc == 0
    err = capsys.readouterr().err
    assert "search failed: fake-retriever (tavily down)" in err
    assert "stopped: error (all 1 retriever searches failed this iteration)" in err
    report = ResearchReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert report.stop_reason == "error"


def test_26_atomic_write_leaves_no_tmp_files(tmp_path):
    out = tmp_path / "out"

    rc = main(["Topic", "--out", str(out)], retrievers=[_happy_retriever()], llm=_happy_llm())

    assert rc == 0
    assert sorted(path.name for path in out.iterdir()) == ["report.json", "report.md"]


def test_27_invalid_llm_output_prints_warning(tmp_path, capsys):
    llm = FakeLLM(
        {
            PlanOutput: [_plan(["Q1?"], [(3, "bad"), (0, "q1")])],
            AnnotationOutput: [_annotation("Alpha claim", "Alpha evidence for Q1.", [0])],
            MapOutput: [_mapped([(0, "strong", [0])])],
            NarrativeOutput: [
                NarrativeOutput(
                    executive_summary="Summary.",
                    per_theme_synthesis=[
                        NarrativeTheme(theme="Theme", text="Answered.", finding_indices=[0])
                    ],
                )
            ],
        }
    )

    rc = main(
        ["Topic", "--out", str(tmp_path / "out")],
        retrievers=[_rejected_quote_retriever()],
        llm=llm,
    )

    assert rc == 0
    assert (
        "invalid llm output: plan (sub-question index out of range: 3)"
        in capsys.readouterr().err
    )
