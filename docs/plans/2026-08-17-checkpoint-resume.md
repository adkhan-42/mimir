# Checkpoint/Resume Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make an interrupted or error-stopped Mimir run resumable: the engine snapshots full state after plan and at each continuing iteration, and `mimir --resume` continues from `<out>/checkpoint.json`.

**Architecture:** A `Checkpoint` docmodel captures complete engine state at iteration boundaries. The engine stays I/O-pure: it hands checkpoints out via an `on_checkpoint` callback and accepts one back via a `resume` parameter. The CLI owns the file — atomic writes per iteration, deletion on finished runs, clean exit-2 errors on bad resume input. Live retriever references serialize as names and are re-attached on resume, degrading with a `FetchFailed` warning when absent.

**Tech Stack:** Python 3.13+, pydantic v2, pytest. No new dependencies.

Spec: [`docs/specs/2026-08-17-checkpoint-resume-design.md`](../specs/2026-08-17-checkpoint-resume-design.md)

## Global Constraints

- Additive-only public API changes: no port signature changes, no report fields touched, `compile()` gains keyword-only optional params only, fakes unchanged.
- No new runtime dependencies.
- TDD: write the failing test, watch it fail, implement, watch it pass — in every task.
- After each task: `uv run pytest` green for the touched test files and `uv run ruff check` clean, then commit.
- Style: match existing code — docmodels with `ConfigDict(frozen=True)` where the neighboring models freeze, exact stderr message formats in the CLI, test helpers defined per test file (matching the existing `test_cli.py` pattern).
- Checkpoint JSON is written only via the CLI's existing `_write_atomic`.
- Sorted serialization for all set-derived checkpoint fields (deterministic output).

---

### Task 1: Checkpoint docmodels, `OnCheckpoint` alias, exports

**Files:**
- Create: `src/mimir/checkpoint.py`
- Modify: `src/mimir/ports.py` (add `OnCheckpoint`)
- Modify: `src/mimir/__init__.py` (export `Checkpoint`, `SourceCheckpoint`, `OnCheckpoint`)
- Test: `tests/conftest.py` (payloads), `tests/test_checkpoint.py` (new)

**Interfaces:**
- Consumes: nothing from other tasks.
- Produces:
  - `mimir.checkpoint.SourceCheckpoint` and `mimir.checkpoint.Checkpoint` (fields below) — Tasks 2–5 rely on these exact field names.
  - `mimir.ports.OnCheckpoint = Callable[[Checkpoint], None]` — Task 3.
  - All three names re-exported from `mimir`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_checkpoint.py`:

```python
import pytest

from mimir import Checkpoint, FakeLLM, FakeRetriever, RetrievedItem, compile
from mimir.engine.schemas import (
    AnnotatedFinding,
    AnnotationOutput,
    MapCoverage,
    MapOutput,
    PlannedQuery,
    PlanOutput,
    ReflectFollowUp,
    ReflectOutput,
)
from mimir.events import FetchFailed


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


def plan(*, query: str = "query") -> PlanOutput:
    return PlanOutput(
        sub_questions=["What does the evidence show?"],
        queries=[PlannedQuery(sub_question_index=0, text=query)],
    )


def annotation(*, quote: str = "Evidence supports the claim.") -> AnnotationOutput:
    return AnnotationOutput(
        findings=[
            AnnotatedFinding(
                text="The evidence supports the claim.",
                evidence_quote=quote,
                confidence="high",
                sub_question_indices=[0],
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


def follow_up_reflect() -> ReflectOutput:
    return ReflectOutput(
        follow_ups=[ReflectFollowUp(sub_question_index=0, text="follow-up query")],
        rabbit_holes=[],
    )


def two_iteration_llm() -> FakeLLM:
    return FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation(), annotation(quote="Follow-up evidence.")],
            MapOutput: [mapped(supporters=[0]), mapped(strength="strong", supporters=[0, 1])],
            ReflectOutput: [follow_up_reflect()],
        }
    )


def two_iteration_retriever() -> FakeRetriever:
    return FakeRetriever(
        "fake-retriever",
        {
            "query": [item(full_text="Evidence supports the claim.")],
            "follow-up query": [item("Other", full_text="Follow-up evidence.")],
        },
    )


def test_checkpoint_json_round_trip():
    checkpoints: list[Checkpoint] = []
    compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=two_iteration_llm(),
        on_checkpoint=checkpoints.append,
    )

    assert checkpoints
    for checkpoint in checkpoints:
        assert Checkpoint.model_validate_json(checkpoint.model_dump_json()) == checkpoint
```

(The engine helpers above look unused in this test — Tasks 3 and 4 append the tests that use them. `on_checkpoint` does not exist yet, which is also what makes this test fail in Task 1: the immediate failure is `ImportError: cannot import name 'Checkpoint' from 'mimir'`.)

In `tests/conftest.py`, add `Checkpoint` and `SourceCheckpoint` to the `from mimir import (...)` block (alphabetical: `Checkpoint` after `Contradiction`... keep the existing grouping order — insert `Checkpoint` right after the opening, matching where it sorts; `SourceCheckpoint` next to `SourceRef`). Then append these payloads to `valid_model_payloads` (after the `(ResearchReport, ...)` entry):

```python
        (
            SourceCheckpoint,
            {
                "source_id": "src_001",
                "item": {
                    "title": "Item",
                    "url": None,
                    "doi": None,
                    "snippet": None,
                    "full_text": None,
                    "source_type": "web",
                    "published": None,
                    "provenance": "fake",
                },
                "evidence_text": "",
                "evidence_tier": "none",
                "retriever_name": "fake-retriever",
                "corroborating": ["fake-retriever"],
                "lineage": ["sq_001"],
            },
        ),
        (
            Checkpoint,
            {
                "scope": {"topic": "A topic"},
                "narrative": False,
                "iteration": 0,
                "sub_questions": [{"id": "sq_001", "text": "Question?"}],
                "pending": [["sq_001", "query"]],
                "ledger": ["query"],
                "sources": [],
                "findings": [],
                "processed_ids": [],
                "rabbit_holes": [],
                "seen_rabbit_questions": [],
                "contradictions": [],
                "seen_contradiction_pairs": [],
                "coverage": [],
                "survivor_ids": [],
                "total_received": 0,
                "retriever_calls": 0,
                "llm_calls": 1,
            },
        ),
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_checkpoint.py tests/test_scope.py -q`
Expected: FAIL — `ImportError: cannot import name 'Checkpoint' from 'mimir'`.

- [ ] **Step 3: Implement the models, alias, and exports**

Create `src/mimir/checkpoint.py`:

```python
"""Serializable engine state at an iteration boundary (checkpoint/resume spec).

The engine hands these out via the OnCheckpoint callback after plan and at
each continuing iteration; the CLI persists them and hands one back via
compile(resume=...). Set-derived fields are sorted for deterministic output.
The live retriever reference of each source is serialized as retriever_name
and re-attached on resume.
"""

from typing import Literal

from pydantic import ConfigDict

from .base import DocModelBase
from .findings import Contradiction, Coverage, Finding, RabbitHole, SubQuestion
from .items import RetrievedItem
from .scope import ResearchScope


class SourceCheckpoint(DocModelBase):
    """One deduped source, serialized. The live retriever ref becomes a name."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    item: RetrievedItem
    evidence_text: str
    evidence_tier: Literal["full", "snippet", "none"]
    retriever_name: str
    corroborating: list[str]
    lineage: list[str]  # question ids; sorted for deterministic output


class Checkpoint(DocModelBase):
    """Full engine state at an iteration boundary."""

    model_config = ConfigDict(frozen=True)

    version: int = 1  # plain int so unknown versions parse, then get rejected cleanly
    scope: ResearchScope
    narrative: bool
    iteration: int  # last completed iteration; 0 = plan done, loop not started
    sub_questions: list[SubQuestion]
    pending: list[tuple[str, str]]  # (question_id, query) queued for next iteration
    ledger: list[str]  # normalized queries already used; sorted
    sources: list[SourceCheckpoint]
    findings: list[Finding]
    processed_ids: list[str]  # sorted
    rabbit_holes: list[RabbitHole]
    seen_rabbit_questions: list[str]  # sorted
    contradictions: list[Contradiction]
    seen_contradiction_pairs: list[tuple[str, str]]  # sorted
    coverage: list[Coverage]
    survivor_ids: list[str]
    total_received: int
    retriever_calls: int
    llm_calls: int
```

`src/mimir/ports.py` — add `from .checkpoint import Checkpoint` to the import block (after `.base`), then append at the end of the file:

```python
OnCheckpoint = Callable[[Checkpoint], None]
```

`src/mimir/__init__.py` — add `from .checkpoint import Checkpoint, SourceCheckpoint` after the `.base` import; add `OnCheckpoint` to the `.ports` import; add `"Checkpoint"` (after `"Budget"`), `"SourceCheckpoint"` (after `"SourceRef"`), and `"OnCheckpoint"` (after `"OnEvent"`) to `__all__`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_checkpoint.py tests/test_scope.py -q`
Expected: PASS — round-trip passes (a real run emits checkpoints via Task 3… **no**: Task 3 is not done yet, so `compile()` does not accept `on_checkpoint` and this test still fails with `TypeError: compile() got an unexpected keyword argument 'on_checkpoint'`). **Keep the test failing here; it is gated by Task 3.** The conftest payloads make `tests/test_scope.py` pass now — that is Task 1's gate.

Run: `uv run pytest tests/test_scope.py -q`
Expected: PASS (the parametrized forbid-extra/round-trip test now covers the two new models).

- [ ] **Step 5: Commit**

```bash
git add src/mimir/checkpoint.py src/mimir/ports.py src/mimir/__init__.py tests/conftest.py tests/test_checkpoint.py
git commit -m "feat: add Checkpoint docmodels and OnCheckpoint alias"
```

---

### Task 2: Deduper export/restore

**Files:**
- Modify: `src/mimir/engine/dedupe.py`
- Test: `tests/test_engine_dedupe.py`

**Interfaces:**
- Consumes: `mimir.checkpoint.SourceCheckpoint` (Task 1).
- Produces:
  - `Deduper.export() -> list[SourceCheckpoint]` — one entry per merged record, in creation order.
  - `Deduper.restore(records: list[SourceCheckpoint], retrievers: dict[str, Retriever]) -> None` — rebuilds merged records; a `retriever_name` absent from `retrievers` restores with a `None` fetch ref.
  - `EvidenceText.retriever` widened to `Retriever | None`. Task 3's `_fetch` guard and Task 4's resume path rely on all of the above.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_engine_dedupe.py` (extend the imports: `from mimir import FakeRetriever, RetrievedItem, SourceCheckpoint` and `from mimir.engine.dedupe import Deduper, dedupe`):

```python
def test_export_restore_round_trip_preserves_ids_evidence_and_lineage():
    one = FakeRetriever("one", {})
    two = FakeRetriever("two", {})
    deduper = Deduper()
    deduper.add(
        [
            (item("Alpha", full_text="alpha text"), one, {"sq_001"}),
            (item("Beta", snippet="beta snippet", provenance="two"), two, {"sq_002"}),
        ]
    )

    records = deduper.export()

    restored = Deduper()
    restored.restore(records, {"one": one, "two": two})
    result = restored.result()

    assert [source.id for source in result.sources] == ["src_001", "src_002"]
    assert result.evidence["src_001"].text == "alpha text"
    assert result.evidence["src_001"].tier == "full"
    assert result.evidence["src_001"].retriever is one
    assert result.evidence["src_002"].tier == "snippet"
    assert result.lineage["src_002"] == {"sq_002"}
    new_ids = restored.add([(item("Gamma"), one, {"sq_001"})])
    assert new_ids == ["src_003"]


def test_restore_with_missing_retriever_restores_record_with_null_fetch_ref():
    record = SourceCheckpoint(
        source_id="src_001",
        item=item("Alpha", full_text="alpha text"),
        evidence_text="alpha text",
        evidence_tier="full",
        retriever_name="gone",
        corroborating=["gone"],
        lineage=["sq_001"],
    )

    restored = Deduper()
    restored.restore([record], {})
    result = restored.result()

    assert [source.id for source in result.sources] == ["src_001"]
    assert result.evidence["src_001"].retriever is None
    assert result.evidence["src_001"].text == "alpha text"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_engine_dedupe.py -q`
Expected: FAIL — `AttributeError: 'Deduper' object has no attribute 'export'`.

- [ ] **Step 3: Implement export/restore**

`src/mimir/engine/dedupe.py` — three edits.

a) Imports — add `from ..checkpoint import SourceCheckpoint` after the existing imports.

b) Widen the evidence retriever type:

```python
@dataclass
class EvidenceText:
    text: str
    tier: Literal["full", "snippet", "none"]
    item: RetrievedItem
    retriever: Retriever | None
```

c) Add the two methods to `Deduper`, after `add`:

```python
    def export(self) -> list[SourceCheckpoint]:
        """Serialize merged records in creation order (preserves src_NNN ids)."""
        return [
            SourceCheckpoint(
                source_id=record.source_id,
                item=record.item,
                evidence_text=record.evidence.text,
                evidence_tier=record.evidence.tier,
                retriever_name=record.evidence.retriever.name
                if record.evidence.retriever is not None
                else "",
                corroborating=list(record.retrievers),
                lineage=sorted(record.lineage),
            )
            for record in self._records
        ]

    def restore(
        self, records: list[SourceCheckpoint], retrievers: dict[str, Retriever]
    ) -> None:
        """Rebuild merged records, re-attaching fetch refs by retriever name.

        A retriever_name absent from `retrievers` restores with a None fetch
        ref: the record keeps its evidence but can never be tier-upgraded.
        """
        self._records = [
            _MergedItem(
                source_id=record.source_id,
                item=record.item,
                evidence=EvidenceText(
                    text=record.evidence_text,
                    tier=record.evidence_tier,
                    item=record.item,
                    retriever=retrievers.get(record.retriever_name),
                ),
                retrievers=list(record.corroborating),
                lineage=set(record.lineage),
            )
            for record in records
        ]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_engine_dedupe.py -q`
Expected: PASS (all pre-existing dedupe tests plus the two new ones). Also run `uv run pytest -q` — the widened `EvidenceText.retriever` type must break nothing.

- [ ] **Step 5: Commit**

```bash
git add src/mimir/engine/dedupe.py tests/test_engine_dedupe.py
git commit -m "feat: add Deduper export/restore for checkpoint serialization"
```

---

### Task 3: Engine snapshot emission

**Files:**
- Modify: `src/mimir/engine/pipeline.py`
- Test: `tests/test_checkpoint.py`

**Interfaces:**
- Consumes: `Checkpoint`, `OnCheckpoint` (Task 1); `Deduper.export()` (Task 2).
- Produces:
  - `compile(..., on_checkpoint: OnCheckpoint | None = None)` — Task 4 adds the sibling `resume` param; Task 5's CLI passes the callback.
  - `_snapshot(**kwargs) -> Checkpoint` — module-level helper; Task 4's resume branch restores exactly the fields it serializes.
  - `_fetch` skips evidence records whose `retriever` is `None`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_checkpoint.py`:

```python
def test_checkpoint_emitted_after_plan_and_at_each_continuation():
    checkpoints: list[Checkpoint] = []

    report = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=two_iteration_llm(),
        on_checkpoint=checkpoints.append,
    )

    assert report.stop_reason == "coverage"
    assert [checkpoint.iteration for checkpoint in checkpoints] == [0, 1]

    post_plan, end_iter1 = checkpoints
    assert post_plan.pending == [("sq_001", "query")]
    assert post_plan.ledger == ["query"]
    assert post_plan.findings == []
    assert post_plan.sources == []
    assert post_plan.llm_calls == 1
    assert post_plan.retriever_calls == 0
    assert post_plan.scope.topic == "Topic"
    assert post_plan.narrative is False

    assert end_iter1.pending == [("sq_001", "follow-up query")]
    assert end_iter1.ledger == ["follow-up query", "query"]
    assert [finding.id for finding in end_iter1.findings] == ["f_001"]
    assert [source.source_id for source in end_iter1.sources] == ["src_001"]
    assert end_iter1.llm_calls == 4  # plan + annotate + map + reflect
    assert end_iter1.retriever_calls == 2  # one search + one fetch
    assert end_iter1.total_received == 1


def test_no_checkpoint_emitted_on_stop_iterations():
    checkpoints: list[Checkpoint] = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped(strength="strong", supporters=[0])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile(
        "Topic", retrievers=[retriever], llm=llm, on_checkpoint=checkpoints.append
    )

    assert report.stop_reason == "coverage"
    assert [checkpoint.iteration for checkpoint in checkpoints] == [0]
```

Also fix the Task 1 round-trip test's gate: it already passes `on_checkpoint` and now runs for real — no edit needed, it just starts passing.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_checkpoint.py -q`
Expected: FAIL — `TypeError: compile() got an unexpected keyword argument 'on_checkpoint'`.

- [ ] **Step 3: Implement snapshot emission**

All in `src/mimir/engine/pipeline.py`.

a) Imports — add `from ..checkpoint import Checkpoint` (with the other `..` imports) and `OnCheckpoint` to the `..ports` import line.

b) `_snapshot` helper — module level, after `_resolve_budget`:

```python
def _snapshot(
    *,
    scope: ResearchScope,
    narrative: bool,
    iteration: int,
    sub_questions: list[SubQuestion],
    pending: list[tuple[str, str]],
    ledger: set[str],
    deduper: Deduper,
    findings: list[Finding],
    processed_ids: set[str],
    rabbit_holes: list[RabbitHole],
    seen_rabbit_questions: set[str],
    contradictions: list[Contradiction],
    seen_contradiction_pairs: set[tuple[str, str]],
    coverage: list[Coverage],
    survivor_ids: list[str],
    total_received: int,
    retriever_calls: int,
    llm_calls: int,
) -> Checkpoint:
    """Assemble a Checkpoint from live engine state (sets serialized sorted)."""
    return Checkpoint(
        scope=scope,
        narrative=narrative,
        iteration=iteration,
        sub_questions=sub_questions,
        pending=pending,
        ledger=sorted(ledger),
        sources=deduper.export(),
        findings=findings,
        processed_ids=sorted(processed_ids),
        rabbit_holes=rabbit_holes,
        seen_rabbit_questions=sorted(seen_rabbit_questions),
        contradictions=contradictions,
        seen_contradiction_pairs=sorted(seen_contradiction_pairs),
        coverage=coverage,
        survivor_ids=survivor_ids,
        total_received=total_received,
        retriever_calls=retriever_calls,
        llm_calls=llm_calls,
    )
```

c) `compile()` signature — add the parameter at the end:

```python
    on_checkpoint: OnCheckpoint | None = None,
```

d) `_fetch` — skip records with a null fetch ref (restored checkpoints can carry them; Task 4 produces them). Add right after the `record.tier == "full"` check:

```python
        if record.retriever is None:
            continue
```

e) Post-plan emission — immediately before the `while True:` line, after all state variables are initialized:

```python
    if on_checkpoint is not None:
        on_checkpoint(
            _snapshot(
                scope=scope,
                narrative=narrative,
                iteration=0,
                sub_questions=sub_questions,
                pending=pending,
                ledger=ledger,
                deduper=deduper,
                findings=findings,
                processed_ids=processed_ids,
                rabbit_holes=rabbit_holes,
                seen_rabbit_questions=seen_rabbit_questions,
                contradictions=contradictions,
                seen_contradiction_pairs=seen_contradiction_pairs,
                coverage=coverage,
                survivor_ids=survivor_ids,
                total_received=total_received,
                retriever_calls=retriever_calls,
                llm_calls=counting_llm.calls,
            )
        )
```

f) Continuation emission — in the `if fresh:` branch, after `pending.extend(fresh)` and before `continue`:

```python
            if fresh:
                pending.extend(fresh)
                if on_checkpoint is not None:
                    on_checkpoint(
                        _snapshot(
                            scope=scope,
                            narrative=narrative,
                            iteration=iteration,
                            sub_questions=sub_questions,
                            pending=pending,
                            ledger=ledger,
                            deduper=deduper,
                            findings=findings,
                            processed_ids=processed_ids,
                            rabbit_holes=rabbit_holes,
                            seen_rabbit_questions=seen_rabbit_questions,
                            contradictions=contradictions,
                            seen_contradiction_pairs=seen_contradiction_pairs,
                            coverage=coverage,
                            survivor_ids=survivor_ids,
                            total_received=total_received,
                            retriever_calls=retriever_calls,
                            llm_calls=counting_llm.calls,
                        )
                    )
                continue
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_checkpoint.py -q && uv run pytest -q`
Expected: PASS — all three checkpoint tests, and the full suite stays green (no behavior change when `on_checkpoint` is `None`).

- [ ] **Step 5: Commit**

```bash
git add src/mimir/engine/pipeline.py tests/test_checkpoint.py
git commit -m "feat: emit engine state checkpoints after plan and at each continuation"
```

---

### Task 4: Engine resume

**Files:**
- Modify: `src/mimir/engine/pipeline.py`
- Test: `tests/test_checkpoint.py`

**Interfaces:**
- Consumes: everything from Tasks 1–3.
- Produces:
  - `compile(..., resume: Checkpoint | None = None)` — resume skips plan, restores state, re-enters the loop at `resume.iteration + 1`. Raises `ValueError` on version/scope mismatch. Task 5's CLI relies on all of it.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_checkpoint.py` (add `Budget` to the `mimir` import):

```python
def test_interrupted_then_resumed_run_matches_uninterrupted_run():
    baseline = compile(
        "Topic", retrievers=[two_iteration_retriever()], llm=two_iteration_llm()
    )

    checkpoints: list[Checkpoint] = []
    interrupted_llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation(), annotation(quote="Follow-up evidence.")],
            MapOutput: [mapped(supporters=[0]), KeyboardInterrupt()],
            ReflectOutput: [follow_up_reflect()],
        }
    )
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[two_iteration_retriever()],
            llm=interrupted_llm,
            on_checkpoint=checkpoints.append,
        )
    assert [checkpoint.iteration for checkpoint in checkpoints] == [0, 1]

    resume_llm = FakeLLM(
        {
            AnnotationOutput: [annotation(quote="Follow-up evidence.")],
            MapOutput: [mapped(strength="strong", supporters=[0, 1])],
        }
    )
    resumed = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=resume_llm,
        resume=checkpoints[-1],
    )

    assert resumed.model_dump(exclude={"generated_at"}) == baseline.model_dump(
        exclude={"generated_at"}
    )
    assert all(schema is not PlanOutput for _, schema in resume_llm.calls)


def test_resume_from_post_plan_checkpoint_completes_run():
    checkpoints: list[Checkpoint] = []
    interrupted_llm = FakeLLM(
        {PlanOutput: [plan()], AnnotationOutput: [KeyboardInterrupt()]}
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[retriever],
            llm=interrupted_llm,
            on_checkpoint=checkpoints.append,
        )
    assert [checkpoint.iteration for checkpoint in checkpoints] == [0]

    resume_llm = FakeLLM(
        {
            AnnotationOutput: [annotation()],
            MapOutput: [mapped(strength="strong", supporters=[0])],
        }
    )
    report = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=resume_llm,
        resume=checkpoints[0],
    )

    assert report.iterations_run == 1
    assert report.stop_reason == "coverage"
    assert len(report.findings) == 1


def test_resume_scope_mismatch_raises_value_error():
    checkpoints: list[Checkpoint] = []
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    compile(
        "Topic",
        retrievers=[retriever],
        llm=FakeLLM({PlanOutput: [plan()], AnnotationOutput: [KeyboardInterrupt()]}),
        on_checkpoint=checkpoints.append,
    ) if False else None
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[retriever],
            llm=FakeLLM({PlanOutput: [plan()], AnnotationOutput: [KeyboardInterrupt()]}),
            on_checkpoint=checkpoints.append,
        )

    with pytest.raises(ValueError, match="scope"):
        compile(
            "Other topic",
            retrievers=[retriever],
            llm=FakeLLM({}),
            resume=checkpoints[0],
        )


def test_resume_unknown_version_raises_value_error():
    checkpoints: list[Checkpoint] = []
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[retriever],
            llm=FakeLLM({PlanOutput: [plan()], AnnotationOutput: [KeyboardInterrupt()]}),
            on_checkpoint=checkpoints.append,
        )
    forged = checkpoints[0].model_copy(update={"version": 2})

    with pytest.raises(ValueError, match="version"):
        compile("Topic", retrievers=[retriever], llm=FakeLLM({}), resume=forged)


def test_resume_with_missing_retriever_degrades_with_fetch_failed_warning():
    checkpoints: list[Checkpoint] = []
    gone = FakeRetriever(
        "gone",
        {
            "query": [item(full_text="Evidence supports the claim.")],
            "follow-up query": [item("Other", full_text="Follow-up evidence.")],
        },
    )
    interrupted_llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation(), KeyboardInterrupt()],
            MapOutput: [mapped(supporters=[0])],
            ReflectOutput: [follow_up_reflect()],
        }
    )
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[gone],
            llm=interrupted_llm,
            on_checkpoint=checkpoints.append,
        )

    events = []
    healthy = FakeRetriever(
        "healthy", {"follow-up query": [item("Other", full_text="Follow-up evidence.")]}
    )
    resume_llm = FakeLLM(
        {
            AnnotationOutput: [annotation(quote="Follow-up evidence.")],
            MapOutput: [mapped(strength="strong", supporters=[0, 1])],
        }
    )
    report = compile(
        "Topic",
        retrievers=[healthy],
        llm=resume_llm,
        resume=checkpoints[-1],
        on_event=events.append,
    )

    assert report.stop_reason == "coverage"
    assert report.sources[0].text_tier == "full"  # kept from checkpoint; no re-fetch
    assert report.model_validate(report.model_dump()) == report
    assert [event for event in events if isinstance(event, FetchFailed)] == [
        FetchFailed(source_id="src_001", reason="retriever 'gone' unavailable on resume")
    ]


def test_resume_seeds_counters_so_budget_applies_to_accumulated_calls():
    checkpoints: list[Checkpoint] = []
    interrupted_llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation(), KeyboardInterrupt()],
            MapOutput: [mapped(supporters=[0])],
            ReflectOutput: [follow_up_reflect()],
        }
    )
    with pytest.raises(KeyboardInterrupt):
        compile(
            "Topic",
            retrievers=[two_iteration_retriever()],
            llm=interrupted_llm,
            on_checkpoint=checkpoints.append,
        )
    assert checkpoints[-1].llm_calls == 4

    resume_llm = FakeLLM(
        {
            AnnotationOutput: [annotation(quote="Follow-up evidence.")],
            MapOutput: [mapped(supporters=[0, 1])],
        }
    )
    report = compile(
        "Topic",
        retrievers=[two_iteration_retriever()],
        llm=resume_llm,
        resume=checkpoints[-1],
        budget=Budget(max_llm_calls=5),
    )

    # 4 seeded + annotate + map = 6 >= 5 → budget stop before reflect.
    assert report.stop_reason == "budget"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_checkpoint.py -q`
Expected: FAIL — `TypeError: compile() got an unexpected keyword argument 'resume'`.

- [ ] **Step 3: Implement the resume path**

All in `src/mimir/engine/pipeline.py`.

a) `compile()` signature — add after `on_checkpoint`:

```python
    resume: Checkpoint | None = None,
```

b) Docstring — append a paragraph:

```python
    With on_checkpoint, engine state is emitted after plan and at each
    continuing iteration (never on stop paths, so a resume redoes at most one
    iteration). With resume, planning is skipped, state is restored from the
    checkpoint (narrative comes from the checkpoint; the narrative argument is
    ignored), and the loop re-enters at resume.iteration + 1. Budget, if
    passed, applies against the checkpoint's accumulated counters.
```

c) Guards — right after the `max_iterations, ... = _resolve_budget(...)` line:

```python
    if resume is not None:
        if resume.version != 1:
            raise ValueError(f"unsupported checkpoint version: {resume.version}")
        if scope != resume.scope:
            raise ValueError("scope does not match checkpoint scope")
        narrative = resume.narrative
```

d) Split plan/init from restore. Move `filters = _search_filters(scope)` above the branch, then wrap the existing plan-through-state-init block in `if resume is None:` and add the restore branch. The full replacement for the region from `planned = counting_llm.complete_structured(...)` through the state-variable block (ending at `stop_detail: str | None = None`) is:

```python
    filters = _search_filters(scope)
    if resume is None:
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
        if on_checkpoint is not None:
            on_checkpoint(
                _snapshot(
                    scope=scope,
                    narrative=narrative,
                    iteration=0,
                    sub_questions=sub_questions,
                    pending=pending,
                    ledger=ledger,
                    deduper=deduper,
                    findings=findings,
                    processed_ids=processed_ids,
                    rabbit_holes=rabbit_holes,
                    seen_rabbit_questions=seen_rabbit_questions,
                    contradictions=contradictions,
                    seen_contradiction_pairs=seen_contradiction_pairs,
                    coverage=coverage,
                    survivor_ids=survivor_ids,
                    total_received=total_received,
                    retriever_calls=retriever_calls,
                    llm_calls=counting_llm.calls,
                )
            )
    else:
        sub_questions = list(resume.sub_questions)
        pending = list(resume.pending)
        ledger = set(resume.ledger)
        deduper = Deduper()
        retrievers_by_name = {retriever.name: retriever for retriever in retrievers}
        deduper.restore(resume.sources, retrievers_by_name)
        for source in resume.sources:
            if source.retriever_name not in retrievers_by_name:
                _emit(
                    on_event,
                    FetchFailed(
                        source_id=source.source_id,
                        reason=(
                            f"retriever '{source.retriever_name}' unavailable on resume"
                        ),
                    ),
                )
        result = deduper.result()
        findings = list(resume.findings)
        processed_ids = set(resume.processed_ids)
        rabbit_holes = list(resume.rabbit_holes)
        seen_rabbit_questions = set(resume.seen_rabbit_questions)
        contradictions = list(resume.contradictions)
        seen_contradiction_pairs = {
            tuple(pair) for pair in resume.seen_contradiction_pairs
        }
        coverage = list(resume.coverage)
        total_received = resume.total_received
        retriever_calls = resume.retriever_calls
        counting_llm.calls = resume.llm_calls
        iteration = resume.iteration
        survivor_ids = list(resume.survivor_ids)
        stop_reason = ""
        stop_detail = None
```

(This moves the Task 3 post-plan emission inside the `resume is None` branch — a resumed run's state already equals the loaded checkpoint, so re-emitting would be redundant.)

e) Remove the now-duplicated `filters = _search_filters(scope)` line from its old position (it moved above the branch in (d)).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_checkpoint.py -q && uv run pytest -q`
Expected: PASS — the six new resume tests and the whole suite.

- [ ] **Step 5: Commit**

```bash
git add src/mimir/engine/pipeline.py tests/test_checkpoint.py
git commit -m "feat: resume compile() from a checkpoint, skipping plan"
```

---
