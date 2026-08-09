# Phase 5 — Fail-Soft Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `compile()` survive every enumerated failure class — transient LLM errors, semantically-invalid LLM output, retriever outages — and always produce an honest report once planning succeeds.

**Architecture:** A two-error contract on the `LLMClient` port (`StructuredOutputError` for bad output, new `LLMCallError` for failed calls after adapter retries). Retry with backoff lives only in the pydantic-ai adapter. The engine applies a per-call-site fail-soft policy (skip-and-count for annotate/narrative, stop-with-partial-report for map/reflect, fatal for plan), surfaces retriever failures via events, and records `stop_reason` on the report. The CLI renders the new events, converts plan failure into a clean exit 1, and writes artifacts atomically.

**Tech Stack:** Python 3.13+, pydantic v2, pydantic-ai 2.25, httpx (already a transitive dep via pydantic-ai; imported directly by the tavily adapter), pytest.

Spec: [`docs/specs/2026-08-08-fail-soft-core-design.md`](../specs/2026-08-08-fail-soft-core-design.md)

## Global Constraints

- Additive-only public API changes: no port signature changes, no report fields removed or newly required, no breaking changes to `FakeLLM`/`FakeRetriever` constructor signatures (new kwargs only).
- No new runtime dependencies.
- TDD: write the failing test, watch it fail, implement, watch it pass — in every task.
- After each task: `uv run pytest` green for the touched test files and `uv run ruff check` clean, then commit.
- Style: match existing code — frozen event models with `ConfigDict(frozen=True)`, exact stderr message formats in the CLI progress handler, test helpers reused rather than duplicated.
- Events carry plain `str` fields only (they are pydantic models with `extra="forbid"`).

---

### Task 1: Error contract, new events, report `stop_reason`

**Files:**
- Modify: `src/mimir/ports.py` (add `LLMCallError`, document the two-error contract)
- Modify: `src/mimir/events.py` (add `SearchFailed`, `FetchFailed`, `InvalidLLMOutput`; extend `LoopStopped`)
- Modify: `src/mimir/report.py` (add `stop_reason` field)
- Modify: `src/mimir/__init__.py` (export new names)
- Test: `tests/conftest.py` (payloads), `tests/test_report.py` (default test)

**Interfaces:**
- Consumes: nothing from other tasks.
- Produces:
  - `mimir.ports.LLMCallError(Exception)` — raised by LLM adapters when the call itself fails after retries.
  - `mimir.events.SearchFailed(retriever: str, query: str, reason: str)`
  - `mimir.events.FetchFailed(source_id: str, reason: str)`
  - `mimir.events.InvalidLLMOutput(stage: Literal["plan", "annotate", "map", "reflect"], reason: str)`
  - `LoopStopped.reason` literal now includes `"error"`; new field `detail: str | None = None`.
  - `ResearchReport.stop_reason: str | None = None`.
  - All of the above plus `FetchFailed`, `SearchFailed`, `InvalidLLMOutput`, `LLMCallError` re-exported from `mimir`.

- [x] **Step 1: Write the failing tests**

In `tests/conftest.py`, add the new event imports to the existing `from mimir import (...)` block: `FetchFailed`, `InvalidLLMOutput`, `SearchFailed`. Then append these payloads to `valid_model_payloads` (right after the existing `(LoopStopped, {"reason": "coverage"})` entry):

```python
        (LoopStopped, {"reason": "error", "detail": "map failed: boom"}),
        (SearchFailed, {"retriever": "fake-retriever", "query": "q", "reason": "down"}),
        (FetchFailed, {"source_id": "src_001", "reason": "boom"}),
        (InvalidLLMOutput, {"stage": "map", "reason": "duplicate coverage for sq_001"}),
```

In `tests/test_report.py`, append:

```python
def test_stop_reason_defaults_to_none_for_legacy_reports(valid_report):
    assert valid_report.stop_reason is None
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_scope.py tests/test_report.py -x -q`
Expected: FAIL — `ImportError: cannot import name 'FetchFailed' from 'mimir'` (or a collection error naming the missing events).

- [x] **Step 3: Implement the contract, events, and report field**

`src/mimir/ports.py` — append after `StructuredOutputError`:

```python
class LLMCallError(Exception):
    """The LLM call itself failed after the adapter's retries (LLMCallError contract).

    Raised for rate limits, 5xx, network errors, auth failures, and context
    overflows — anything where the model never produced output to validate.
    Adapters retry transient causes internally first; this surfaces only after
    those retries are exhausted (or immediately for non-retryable causes).
    """
```

Also update the `LLMClient` protocol docstring — add above `class LLMClient`:

```python
@runtime_checkable
class LLMClient(Protocol):
    """Structured-output LLM port.

    Implementations must raise only two error types from complete_structured:
    StructuredOutputError (output failed schema validation after output retries)
    and LLMCallError (the call itself failed after the adapter's own retries).
    """
```

(Keep the existing `complete_structured` line unchanged.)

`src/mimir/events.py` — update `LoopStopped` and add the three new events before the `MimirEvent` union:

```python
class LoopStopped(DocModelBase):
    model_config = ConfigDict(frozen=True)

    reason: Literal["coverage", "budget", "convergence", "max_iterations", "error"]
    detail: str | None = None


class SearchFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    retriever: str
    query: str
    reason: str


class FetchFailed(DocModelBase):
    model_config = ConfigDict(frozen=True)

    source_id: str
    reason: str


class InvalidLLMOutput(DocModelBase):
    model_config = ConfigDict(frozen=True)

    stage: Literal["plan", "annotate", "map", "reflect"]
    reason: str
```

Extend the union:

```python
MimirEvent = (
    IterationStarted
    | SourcesRetrieved
    | CoverageMapped
    | GapDetected
    | QuoteRejected
    | LoopStopped
    | AnnotationFailed
    | NarrativeFailed
    | SearchFailed
    | FetchFailed
    | InvalidLLMOutput
)
```

`src/mimir/report.py` — add the field after `iterations_run`:

```python
    stop_reason: str | None = None
```

(`None` only for legacy JSON; `compile()` will always set it. Add that as a comment.)

`src/mimir/__init__.py` — add `LLMCallError` to the `.ports` import, add `FetchFailed`, `InvalidLLMOutput`, `SearchFailed` to the `.events` import, and add all four names to `__all__` (alphabetical within the existing groups: events next to the other events, `LLMCallError` next to `StructuredOutputError`).

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_scope.py tests/test_report.py -q`
Expected: PASS (the parametrized forbid-extra test now covers the new events; legacy-default test passes).

- [x] **Step 5: Commit**

```bash
git add src/mimir/ports.py src/mimir/events.py src/mimir/report.py src/mimir/__init__.py tests/conftest.py tests/test_report.py
git commit -m "feat: add LLMCallError contract, failure events, report stop_reason"
```

---

### Task 2: Adapter retry with backoff

**Files:**
- Modify: `src/mimir/adapters/pydantic_ai_llm.py`
- Test: `tests/test_adapters_pydantic_ai_llm.py`

**Interfaces:**
- Consumes: `mimir.ports.LLMCallError` (Task 1).
- Produces: `PydanticAILLM(model=None, output_retries=3, max_attempts=3, base_delay=1.0, sleep=time.sleep)`. Engine code (Tasks 4–5) relies on the guarantee that `complete_structured` raises only `StructuredOutputError` or `LLMCallError`.

- [x] **Step 1: Write the failing tests**

Append to `tests/test_adapters_pydantic_ai_llm.py` (the file already imports `pydantic_ai`, `pytest`, `PydanticAILLM`; add `import httpx` and `from mimir.ports import LLMCallError` to the imports):

```python
def test_16_transient_429_is_retried_then_succeeds(monkeypatch):
    attempts: list[int] = []
    sleeps: list[float] = []

    class StubResult:
        output = ScriptedOutput(answer="42", score=42)

    class FlakyAgent:
        def run_sync(self, prompt):
            attempts.append(1)
            if len(attempts) == 1:
                raise pydantic_ai.exceptions.ModelHTTPError(429, "openai:gpt-5", "rate limited")
            return StubResult()

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: FlakyAgent()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=sleeps.append)
    result = llm.complete_structured("prompt", ScriptedOutput)

    assert isinstance(result, ScriptedOutput)
    assert len(attempts) == 2
    assert sleeps == [1.0]


def test_17_exhausted_retries_raise_llm_call_error(monkeypatch):
    attempts: list[int] = []
    sleeps: list[float] = []

    class AlwaysDown:
        def run_sync(self, prompt):
            attempts.append(1)
            raise pydantic_ai.exceptions.ModelHTTPError(503, "openai:gpt-5", "unavailable")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: AlwaysDown()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=sleeps.append)
    with pytest.raises(LLMCallError, match="503"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 3
    assert sleeps == [1.0, 2.0]


def test_18_auth_error_is_not_retried(monkeypatch):
    attempts: list[int] = []

    class Unauthorized:
        def run_sync(self, prompt):
            attempts.append(1)
            raise pydantic_ai.exceptions.ModelHTTPError(401, "openai:gpt-5", "bad key")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: Unauthorized()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=3, base_delay=1.0, sleep=lambda s: None)
    with pytest.raises(LLMCallError, match="401"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 1


def test_19_transport_error_is_retried_then_raises_llm_call_error(monkeypatch):
    attempts: list[int] = []

    class NoNetwork:
        def run_sync(self, prompt):
            attempts.append(1)
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(
        pydantic_ai, "Agent", lambda model, output_type, retries=None: NoNetwork()
    )

    llm = PydanticAILLM(model="openai:gpt-5", max_attempts=2, base_delay=0.0, sleep=lambda s: None)
    with pytest.raises(LLMCallError, match="connection refused"):
        llm.complete_structured("prompt", ScriptedOutput)

    assert len(attempts) == 2
```

Also update the existing `test_13_non_validation_model_behavior_propagates` — under the new contract a non-validation `UnexpectedModelBehavior` (e.g. content filter) becomes an `LLMCallError`. Change its assertion to:

```python
    with pytest.raises(LLMCallError, match="content filtered"):
        llm.complete_structured("prompt", ScriptedOutput)
```

(`test_12_model_errors_propagate` stays as-is: a plain `RuntimeError` from the model is not part of the contract and still propagates raw.)

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_adapters_pydantic_ai_llm.py -q`
Expected: FAIL — `TypeError: PydanticAILLM.__init__() got an unexpected keyword argument 'max_attempts'`, and test_13 fails because `UnexpectedModelBehavior` still propagates.

- [x] **Step 3: Implement the retry loop**

Replace the contents of `src/mimir/adapters/pydantic_ai_llm.py` with:

```python
"""Provider-agnostic LLM client backed by pydantic-ai.

The model string (e.g. "anthropic:claude-sonnet-4-5", "openai:gpt-5") is
resolved by pydantic-ai, which also owns provider authentication via its own
env-var chain (ANTHROPIC_API_KEY, OPENAI_API_KEY, ...) — Mimir never touches
provider keys. One Agent is built per call (cheap); caching per schema is a
later optimization.

Two failure contracts (see mimir.ports):

- Malformed structured output is retried by pydantic-ai (output_retries,
  default 3); when those retries exhaust on a schema-validation failure the
  error surfaces as StructuredOutputError.
- Call failures (rate limits, 5xx, network) are retried here with exponential
  backoff (max_attempts, base_delay); on exhaustion — or immediately for
  non-retryable causes like auth — the error surfaces as LLMCallError.
"""

import os
import time
from collections.abc import Callable

import httpx
import pydantic_ai
from pydantic import ValidationError

from ..base import DocModelBase
from ..ports import LLMCallError, StructuredOutputError

_RETRYABLE_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}
_MAX_DELAY_SECONDS = 30.0


def _is_validation_failure(exc: BaseException) -> bool:
    """True when the exception cause chain contains a pydantic ValidationError."""
    while exc is not None:
        if isinstance(exc, ValidationError):
            return True
        exc = exc.__cause__
    return False


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, pydantic_ai.exceptions.ModelHTTPError):
        return exc.status_code in _RETRYABLE_STATUSES
    return isinstance(exc, httpx.TransportError)


class PydanticAILLM:
    def __init__(
        self,
        model: str | None = None,
        output_retries: int = 3,
        max_attempts: int = 3,
        base_delay: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        resolved = model if model is not None else os.environ.get("MIMIR_MODEL")
        if resolved is None:
            raise ValueError(
                "no model configured: pass model=... or set the MIMIR_MODEL environment variable"
            )
        self._model = resolved
        self._output_retries = output_retries
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._sleep = sleep

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        agent = pydantic_ai.Agent(
            self._model, output_type=schema, retries={"output": self._output_retries}
        )
        for attempt in range(self._max_attempts):
            try:
                return agent.run_sync(prompt).output
            except pydantic_ai.exceptions.UnexpectedModelBehavior as exc:
                if _is_validation_failure(exc):
                    raise StructuredOutputError(str(exc)) from exc
                raise LLMCallError(str(exc)) from exc
            except (pydantic_ai.exceptions.ModelAPIError, httpx.HTTPError) as exc:
                if _is_retryable(exc) and attempt + 1 < self._max_attempts:
                    self._sleep(min(self._base_delay * 2**attempt, _MAX_DELAY_SECONDS))
                    continue
                raise LLMCallError(str(exc)) from exc
        raise AssertionError("unreachable: retry loop always returns or raises")
```

Note: `ModelHTTPError` is a subclass of `ModelAPIError`, and both are caught by the second handler; `UnexpectedModelBehavior` is a sibling under `AgentRunError`, so handler order is safe.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_adapters_pydantic_ai_llm.py -q`
Expected: PASS (all 13 tests, including the updated test_13).

- [x] **Step 5: Commit**

```bash
git add src/mimir/adapters/pydantic_ai_llm.py tests/test_adapters_pydantic_ai_llm.py
git commit -m "feat: retry transient LLM call failures with backoff in pydantic-ai adapter"
```

---

### Task 3: Fakes model real failure modes

**Files:**
- Modify: `src/mimir/fakes/llm.py` (any scripted exception, not just `StructuredOutputError`)
- Modify: `src/mimir/fakes/retriever.py` (scripted `search`/`fetch_text` failures)
- Test: `tests/test_fakes.py` (new)

**Interfaces:**
- Consumes: `LLMCallError` (Task 1).
- Produces:
  - `FakeLLM(scripted: dict[type[DocModelBase], list[DocModelBase | BaseException]])` — an exception instance in the queue is raised when reached.
  - `FakeRetriever(name, responses, texts={}, search_errors={}, fetch_errors={})` — `search_errors` keyed by query text, `fetch_errors` keyed by `item.title`; the mapped exception is raised. Tasks 4–6 rely on both.

- [x] **Step 1: Write the failing tests**

Create `tests/test_fakes.py`:

```python
import pytest

from mimir import FakeLLM, FakeRetriever, RetrievedItem, SearchFilters
from mimir.engine.schemas import PlanOutput
from mimir.ports import LLMCallError


def test_fake_llm_raises_scripted_exception():
    llm = FakeLLM({PlanOutput: [LLMCallError("boom")]})

    with pytest.raises(LLMCallError, match="boom"):
        llm.complete_structured("prompt", PlanOutput)


def test_fake_retriever_raises_scripted_search_error():
    retriever = FakeRetriever("fake", {}, search_errors={"q": RuntimeError("down")})

    with pytest.raises(RuntimeError, match="down"):
        retriever.search("q", SearchFilters())

    assert retriever.calls == [("q", SearchFilters())]


def test_fake_retriever_raises_scripted_fetch_error():
    retriever = FakeRetriever("fake", {}, fetch_errors={"Source": RuntimeError("fetch down")})
    item = RetrievedItem(
        title="Source",
        url=None,
        doi=None,
        snippet=None,
        full_text=None,
        source_type="web",
        published=None,
        provenance="fake",
    )

    with pytest.raises(RuntimeError, match="fetch down"):
        retriever.fetch_text(item)
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_fakes.py -q`
Expected: FAIL — `TypeError: FakeRetriever.__init__() got an unexpected keyword argument 'search_errors'`; the FakeLLM test fails its `pytest.raises` because the fake raises `AssertionError` ("Scripted response is not an instance of PlanOutput") instead of `LLMCallError`.

- [x] **Step 3: Implement the fake upgrades**

`src/mimir/fakes/llm.py` — widen the scripted type and raise any exception:

```python
from ..base import DocModelBase


class FakeLLM:
    def __init__(
        self, scripted: dict[type[DocModelBase], list[DocModelBase | BaseException]]
    ) -> None:
        self.scripted = {schema: list(responses) for schema, responses in scripted.items()}
        self.calls: list[tuple[str, type[DocModelBase]]] = []

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T:
        self.calls.append((prompt, schema))
        if schema not in self.scripted:
            raise AssertionError(f"Unknown schema: {schema.__name__}")
        if not self.scripted[schema]:
            raise AssertionError(f"Scripted queue exhausted for schema: {schema.__name__}")
        response = self.scripted[schema].pop(0)
        if isinstance(response, BaseException):
            raise response
        if not isinstance(response, schema):
            raise AssertionError(f"Scripted response is not an instance of {schema.__name__}")
        return response
```

(The `from ..ports import StructuredOutputError` import is dropped — no longer referenced.)

`src/mimir/fakes/retriever.py`:

```python
from ..items import RetrievedItem
from ..scope import SearchFilters


class FakeRetriever:
    def __init__(
        self,
        name: str,
        responses: dict[str, list[RetrievedItem]],
        texts: dict[str, str] = {},
        search_errors: dict[str, Exception] = {},
        fetch_errors: dict[str, Exception] = {},
    ) -> None:
        self.name = name
        self.responses = responses
        self.texts = texts
        self.search_errors = search_errors
        self.fetch_errors = fetch_errors
        self.calls: list[tuple[str, SearchFilters]] = []

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]:
        self.calls.append((query, filters))
        if query in self.search_errors:
            raise self.search_errors[query]
        return self.responses.get(query, [])

    def fetch_text(self, item: RetrievedItem) -> str | None:
        if item.title in self.fetch_errors:
            raise self.fetch_errors[item.title]
        return self.texts.get(item.title)
```

(The mutable-default `{}` matches the existing `texts` style — deliberately unchanged.)

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_fakes.py -q`
Expected: PASS (3 tests). Also run the full suite to confirm the widened fake signatures break nothing: `uv run pytest -q` — Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add src/mimir/fakes/llm.py src/mimir/fakes/retriever.py tests/test_fakes.py
git commit -m "test: let fakes model LLM call errors and retriever failures"
```

---

### Task 4: Engine — annotate/narrative tolerance, retriever-failure honesty

**Files:**
- Modify: `src/mimir/engine/pipeline.py`
- Test: `tests/test_engine_pipeline.py`

**Interfaces:**
- Consumes: `LLMCallError`, `SearchFailed`, `FetchFailed`, `LoopStopped(detail=...)`, `ResearchReport.stop_reason` (Task 1); `FakeRetriever(search_errors=..., fetch_errors=...)` (Task 3).
- Produces:
  - `_fetch(survivor_ids, evidence, processed_ids, on_event) -> int` — new `on_event` parameter (Task 5's call sites reuse this signature).
  - `compile()` sets `report.stop_reason` on every return path; an iteration where every search raised stops with `stop_reason="error"` and `LoopStopped(reason="error", detail=...)` before the map call.

- [x] **Step 1: Write the failing tests**

In `tests/test_engine_pipeline.py`, extend the `from mimir.events import ...` line to:

```python
from mimir.events import (
    AnnotationFailed,
    FetchFailed,
    InvalidLLMOutput,
    LoopStopped,
    NarrativeFailed,
    SearchFailed,
)
```

and add `LLMCallError` to the `from mimir.ports import ...` line. Then append:

```python
def test_annotate_llm_call_error_skips_source_and_emits_event():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [LLMCallError("rate limited")],
            MapOutput: [mapped(supporters=[])],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.findings == []
    assert [event for event in events if isinstance(event, AnnotationFailed)] == [
        AnnotationFailed(source_id="src_001", reason="rate limited")
    ]
    assert report.stop_reason == "convergence"


def test_narrative_llm_call_error_emits_event_and_returns_null_narrative():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped()],
            NarrativeOutput: [LLMCallError("overloaded")],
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
        NarrativeFailed(reason="overloaded")
    ]


def test_all_searches_failing_stops_with_error_not_convergence():
    events = []
    llm = FakeLLM({PlanOutput: [plan()]})
    retriever = FakeRetriever(
        "fake-retriever", {}, search_errors={"query": RuntimeError("tavily down")}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.stop_reason == "error"
    assert report.findings == []
    assert report.unresolved_gaps == ["sq_001"]
    assert report.model_validate(report.model_dump()) == report
    assert [event for event in events if isinstance(event, SearchFailed)] == [
        SearchFailed(retriever="fake-retriever", query="query", reason="tavily down")
    ]
    assert [event for event in events if isinstance(event, LoopStopped)] == [
        LoopStopped(reason="error", detail="all 1 retriever searches failed this iteration")
    ]


def test_partial_search_failure_continues_normally():
    events = []
    llm = scripted_llm(annotation_output=annotation())
    failing = FakeRetriever("failing", {}, search_errors={"query": RuntimeError("down")})
    healthy = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[failing, healthy], llm=llm, on_event=events.append)

    assert report.stop_reason == "convergence"
    assert len(report.findings) == 1
    assert [event for event in events if isinstance(event, SearchFailed)] == [
        SearchFailed(retriever="failing", query="query", reason="down")
    ]


def test_fetch_failure_emits_event_and_keeps_snippet_tier():
    events = []
    llm = scripted_llm(annotation_output=annotation(quote="Snippet evidence."))
    retriever = FakeRetriever(
        "fake-retriever",
        {"query": [item(snippet="Snippet evidence.")]},
        fetch_errors={"Source": RuntimeError("fetch down")},
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.stop_reason == "convergence"
    assert len(report.findings) == 1
    assert [event for event in events if isinstance(event, FetchFailed)] == [
        FetchFailed(source_id="src_001", reason="fetch down")
    ]
    assert report.sources[0].text_tier == "snippet"
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_engine_pipeline.py -q`
Expected: FAIL — the annotate/narrative tests fail because `LLMCallError` propagates out of `compile()`; the search tests fail because no `SearchFailed` event exists and `stop_reason` is `None` (the field exists but is never set); the fetch test fails on the missing event.

- [x] **Step 3: Implement the engine changes**

All in `src/mimir/engine/pipeline.py`.

a) Imports — add `FetchFailed`, `SearchFailed` to the events import and `LLMCallError` to the ports import. (`InvalidLLMOutput` is imported too — Task 5 uses it; import it now to keep one import block.)

b) `_fetch` — add the `on_event` parameter and emit on failure:

```python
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
```

c) Search loop in `compile()` — count failures and emit events; replace the current `for question_id, query in iteration_queries:` block with:

```python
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
```

d) All-fail stop — immediately after the `SourcesRetrieved` emit, add:

```python
        if searches_run and search_failures == searches_run:
            stop_reason = "error"
            stop_detail = f"all {search_failures} retriever searches failed this iteration"
            break
```

e) State variables — near `stop_reason = ""` add:

```python
    stop_detail: str | None = None
```

f) `_fetch` call site — pass `on_event`:

```python
        retriever_calls += _fetch(survivor_ids, result.evidence, processed_ids, on_event)
```

g) Annotate — widen the tolerated errors in `_annotate_survivors`:

```python
        except (StructuredOutputError, LLMCallError) as exc:
            _emit(on_event, AnnotationFailed(source_id=source_id, reason=str(exc)))
            continue
```

h) Narrative — same widening in the narrative block:

```python
        except (StructuredOutputError, LLMCallError) as exc:
            _emit(on_event, NarrativeFailed(reason=str(exc)))
```

i) `LoopStopped` emit — carry the detail:

```python
    _emit(on_event, LoopStopped(reason=stop_reason, detail=stop_detail))
```

j) Report assembly — set `stop_reason` and make `unresolved_gaps` honest when no map ever ran. Replace the `unresolved_gaps = ...` assignment with:

```python
    if coverage:
        unresolved_gaps = [
            item.sub_question_id for item in coverage if item.strength in {"thin", "absent"}
        ]
    else:
        # Map never ran (error stop): every question is honestly unresolved.
        unresolved_gaps = [question.id for question in sub_questions]
```

and add `stop_reason=stop_reason,` to the `ResearchReport(...)` call (after `iterations_run=iteration,`).

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_engine_pipeline.py -q`
Expected: PASS, including the five new tests. Note `test_out_of_range_llm_index_raises_value_error_without_a_report` still passes here — the plan-index change lands in Task 5.

- [x] **Step 5: Commit**

```bash
git add src/mimir/engine/pipeline.py tests/test_engine_pipeline.py
git commit -m "feat: tolerate LLM call errors in annotate/narrative, surface retriever failures"
```

---

### Task 5: Engine — map/reflect fail-soft + semantic skip-and-count

**Files:**
- Modify: `src/mimir/engine/pipeline.py`
- Test: `tests/test_engine_pipeline.py`

**Interfaces:**
- Consumes: everything from Tasks 1–4.
- Produces:
  - `_build_coverage(mapped, findings, sub_questions, verifier, on_event) -> tuple[list[Coverage], list[Contradiction]]` — new `on_event` parameter; never raises on bad LLM indices.
  - `_index` helper is deleted (no remaining callers).
  - `compile()` docstring documents the new contract.

- [x] **Step 1: Write the failing tests**

In `tests/test_engine_pipeline.py`, add `MapContradiction` and `ReflectFollowUp` to the `from mimir.engine.schemas import (...)` block. Then append:

```python
def test_map_llm_call_error_stops_with_error_and_partial_report():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [LLMCallError("rate limited")],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.stop_reason == "error"
    assert report.coverage == []
    assert len(report.findings) == 1
    assert report.unresolved_gaps == ["sq_001"]
    assert report.model_validate(report.model_dump()) == report
    stops = [event for event in events if isinstance(event, LoopStopped)]
    assert stops == [LoopStopped(reason="error", detail="map failed: rate limited")]


def test_reflect_llm_call_error_stops_with_error_keeping_coverage():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped(supporters=[0])],
            ReflectOutput: [LLMCallError("context overflow")],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.stop_reason == "error"
    assert report.coverage[0].strength == "thin"
    assert len(report.findings) == 1
    assert report.unresolved_gaps == ["sq_001"]
    stops = [event for event in events if isinstance(event, LoopStopped)]
    assert stops == [LoopStopped(reason="error", detail="reflect failed: context overflow")]


def test_annotate_bad_finding_index_drops_finding_keeps_others():
    events = []
    mixed = AnnotationOutput(
        findings=[
            AnnotatedFinding(
                text="Bad claim.",
                evidence_quote=None,
                confidence="low",
                sub_question_indices=[9],
            ),
            AnnotatedFinding(
                text="The evidence supports the claim.",
                evidence_quote="Evidence supports the claim.",
                confidence="high",
                sub_question_indices=[0],
            ),
        ]
    )
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [mixed],
            MapOutput: [mapped(supporters=[0])],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert [finding.text for finding in report.findings] == ["The evidence supports the claim."]
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(
            stage="annotate", reason="sub-question index out of range in finding: Bad claim."
        )
    ]


def test_map_duplicate_coverage_keeps_first_and_emits_event():
    events = []
    duplicate = MapOutput(
        coverage=[
            MapCoverage(sub_question_index=0, strength="thin", supporting_finding_indices=[0]),
            MapCoverage(sub_question_index=0, strength="strong", supporting_finding_indices=[0]),
        ],
        contradictions=[],
    )
    llm = scripted_llm(annotation_output=annotation(), map_output=duplicate)
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.coverage[0].strength == "thin"
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(stage="map", reason="duplicate coverage for sq_001")
    ]


def test_map_bad_supporter_index_dropped_entry_kept():
    events = []
    sloppy = MapOutput(
        coverage=[
            MapCoverage(
                sub_question_index=0, strength="thin", supporting_finding_indices=[0, 4, 0]
            )
        ],
        contradictions=[],
    )
    llm = scripted_llm(annotation_output=annotation(), map_output=sloppy)
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.coverage[0].supporting_finding_ids == ["f_001"]
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(stage="map", reason="finding index out of range: 4")
    ]


def test_map_self_contradiction_skipped_with_event():
    events = []
    self_pair = MapOutput(
        coverage=[
            MapCoverage(sub_question_index=0, strength="thin", supporting_finding_indices=[0])
        ],
        contradictions=[MapContradiction(finding_index_a=0, finding_index_b=0, note="self")],
    )
    llm = scripted_llm(annotation_output=annotation(), map_output=self_pair)
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.contradictions == []
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(
            stage="map", reason="contradiction references the same finding twice: 0"
        )
    ]


def test_reflect_bad_follow_up_index_skipped_valid_one_reruns():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [plan()],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped(supporters=[]), mapped(supporters=[])],
            ReflectOutput: [
                ReflectOutput(
                    follow_ups=[
                        ReflectFollowUp(sub_question_index=7, text="bad follow-up"),
                        ReflectFollowUp(sub_question_index=0, text="follow-up query"),
                    ],
                    rabbit_holes=[],
                )
            ],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert report.iterations_run == 2
    assert [query for query, _ in retriever.calls] == ["query", "follow-up query"]
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(stage="reflect", reason="sub-question index out of range: 7")
    ]
```

Also **replace** the existing `test_out_of_range_llm_index_raises_value_error_without_a_report` (including its `pytest.mark.parametrize` decorator) with:

```python
def test_out_of_range_plan_query_index_is_skipped_with_event():
    events = []
    llm = FakeLLM(
        {
            PlanOutput: [
                PlanOutput(
                    sub_questions=["Question"],
                    queries=[
                        PlannedQuery(sub_question_index=1, text="bad query"),
                        PlannedQuery(sub_question_index=0, text="query"),
                    ],
                )
            ],
            AnnotationOutput: [annotation()],
            MapOutput: [mapped()],
            ReflectOutput: [ReflectOutput(follow_ups=[], rabbit_holes=[])],
        }
    )
    retriever = FakeRetriever(
        "fake-retriever", {"query": [item(full_text="Evidence supports the claim.")]}
    )

    report = compile("Topic", retrievers=[retriever], llm=llm, on_event=events.append)

    assert len(report.findings) == 1
    assert [event for event in events if isinstance(event, InvalidLLMOutput)] == [
        InvalidLLMOutput(stage="plan", reason="sub-question index out of range: 1")
    ]
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_engine_pipeline.py -q`
Expected: FAIL — map/reflect tests fail with `LLMCallError` propagating; the semantic tests fail with `ValueError` (or missing events); the replaced plan test fails with `ValueError: sub-question index out of range: 1`.

- [x] **Step 3: Implement the engine changes**

All in `src/mimir/engine/pipeline.py`.

a) **Delete the `_index` helper** — after this task it has no callers.

b) Plan query loop — replace the `for query in planned.queries:` body:

```python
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
```

c) Annotate finding loop in `_annotate_survivors` — replace the `for annotated in annotation.findings:` body's index resolution:

```python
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
```

(rest of the loop body — quote check, `Finding(...)` construction — unchanged.)

d) `_build_coverage` — new signature and skip-and-count body:

```python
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
```

e) Map call site — wrap and pass `on_event`:

```python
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
```

f) Reflect call site — wrap:

```python
            try:
                reflected = counting_llm.complete_structured(
                    reflect_prompt(sub_questions, findings, counts, gaps, sorted(ledger)),
                    ReflectOutput,
                )
            except (StructuredOutputError, LLMCallError) as exc:
                stop_reason = "error"
                stop_detail = f"reflect failed: {exc}"
                break
```

g) Reflect follow-up loop — skip bad indices:

```python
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
```

h) `compile()` docstring — replace with:

```python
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
```

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_engine_pipeline.py tests/test_engine_loop.py -q`
Expected: PASS — including the eight new/replaced tests and all pre-existing engine tests.

- [x] **Step 5: Commit**

```bash
git add src/mimir/engine/pipeline.py tests/test_engine_pipeline.py
git commit -m "feat: fail-soft map/reflect and skip-and-count invalid LLM output"
```

---

### Task 6: CLI — clean errors, new events, atomic writes

**Files:**
- Modify: `src/mimir/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `LLMCallError`, `SearchFailed`, `FetchFailed`, `InvalidLLMOutput`, `LoopStopped.detail` (Task 1); engine behavior (Tasks 4–5); fakes (Task 3).
- Produces:
  - `main()` returns 1 with a one-line stderr message on plan-time `LLMCallError`; returns 130 on `KeyboardInterrupt`.
  - `_write_atomic(path: Path, content: str) -> None` — temp-sibling write + replace.

- [x] **Step 1: Write the failing tests**

In `tests/test_cli.py`, add `LLMCallError` to the `from mimir.ports import ...` line. Append:

```python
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
```

Note for test_25: narrative is on by default but skipped because `findings` is empty, so no `NarrativeOutput` scripting is needed. Note for test_27: `_rejected_quote_retriever()` serves query `"q1"`; the good query `(0, "q1")` drives a normal one-question run.

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_cli.py -q`
Expected: FAIL — test_23/24 fail because `LLMCallError`/`KeyboardInterrupt` propagate as tracebacks; test_25 fails on the missing stderr lines and `stop_reason is None` in the JSON; test_26 fails because the directory listing is fine but… (it actually passes only after `_write_atomic` exists — before that it passes too, so its real gate is Step 4 combined with the implementation; treat it as a regression guard); test_27 fails on the missing warning line.

- [x] **Step 3: Implement the CLI changes**

All in `src/mimir/cli.py`.

a) Module docstring — replace the second and third sentences with:

```python
"""Command-line front door: `mimir "<topic>"` → report.json + report.md.

Progress goes to stderr so stdout carries only the two written paths. The
engine tolerates mid-run LLM/retriever failures (partial report with
stop_reason="error"); a plan-time LLMCallError exits 1 with a one-line
message. Artifacts are written atomically (temp file + replace).
No verifier in v1: reports are honestly unverified.
"""
```

b) Imports — add `FetchFailed`, `InvalidLLMOutput`, `SearchFailed` to the events import and `LLMCallError` to the ports import.

c) Progress handler — extend `LoopStopped` rendering and add the new events:

```python
        elif isinstance(event, LoopStopped):
            detail = f" ({event.detail})" if event.detail else ""
            print(f"stopped: {event.reason}{detail}", file=sys.stderr)
        elif isinstance(event, SearchFailed):
            print(f"search failed: {event.retriever} ({event.reason})", file=sys.stderr)
        elif isinstance(event, FetchFailed):
            print(f"fetch failed: {event.source_id} ({event.reason})", file=sys.stderr)
        elif isinstance(event, InvalidLLMOutput):
            print(f"invalid llm output: {event.stage} ({event.reason})", file=sys.stderr)
```

d) `_write_atomic` helper — module level, above `main`:

```python
def _write_atomic(path: Path, content: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)
```

e) `main()` — wrap `compile` and use atomic writes:

```python
    try:
        report = compile(
            ResearchScope(topic=args.topic, depth=args.depth),
            retrievers=retrievers,
            llm=llm,
            narrative=not args.no_narrative,
            on_event=_progress(verbose=args.verbose),
        )
    except LLMCallError as exc:
        print(f"error: LLM call failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted — no report written", file=sys.stderr)
        return 130

    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    _write_atomic(json_path, report.model_dump_json(indent=2))
    _write_atomic(md_path, markdown(report))
    print(json_path)
    print(md_path)
    return 0
```

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py -q`
Expected: PASS (all pre-existing CLI tests plus the five new ones; `EXPECTED_HAPPY_PROGRESS` is unchanged because `detail` is `None` on the happy path).

- [x] **Step 5: Commit**

```bash
git add src/mimir/cli.py tests/test_cli.py
git commit -m "feat: clean CLI errors, failure-event progress lines, atomic report writes"
```

---

### Task 7: Goldens, docs, full verification

**Files:**
- Modify: `tests/golden/report_phase2.json`, `tests/golden/report_phase3.json` (regenerated — `stop_reason` added)
- Modify: `README.md` (status line)
- Verify: `tests/golden/report_v1.json` stays byte-identical (it pins legacy-JSON compatibility — the new field defaults to `None`)

- [x] **Step 1: Regenerate the goldens**

Run: `GOLDEN_OVERWRITE=1 uv run pytest tests/test_engine_pipeline.py tests/test_engine_loop.py -q`
Expected: PASS (golden tests overwrite instead of comparing).

- [x] **Step 2: Inspect the golden diff**

Run: `git diff tests/golden/`
Expected: the only change in each JSON golden is an added `"stop_reason":"convergence"` (or `"coverage"` — whatever the scenario's loop stop was). `report_v1.json` and `report_phase4.md` must not appear in the diff. If `report_v1.json` changed, restore it with `git checkout -- tests/golden/report_v1.json` — it must keep proving legacy reports without `stop_reason` still validate.

- [x] **Step 3: Update the README status line**

In `README.md`, replace the `Status:` line with:

```markdown
Status: **phases 1–5 merged** — contract, linear pass, agentic loop, CLI + live web retriever,
and the fail-soft core (transient LLM errors, invalid output, and retriever outages now
degrade to honest partial reports instead of losing the run). Named for the Norse keeper of knowledge.
```

- [x] **Step 4: Run the full suite and linter**

Run: `rtk test uv run pytest` and `uv run ruff check`
Expected: both green. If any untouched test fails, the failure is a real regression from an earlier task — fix it before committing.

- [x] **Step 5: Commit**

```bash
git add tests/golden/ README.md
git commit -m "test: regenerate goldens for report stop_reason; docs: phase 5 status"
```

---

## Self-review notes (plan author)

- **Spec coverage:** adapter retry (§2 spec → Task 2), per-call-site policy (§3 → Tasks 4–5), semantic skip-and-count (§3 → Task 5), retriever honesty (§3 → Task 4), report field (§4 → Tasks 1+4), events (§5 → Tasks 1+4+6), CLI (§6 → Task 6), fakes (§7 → Task 3), testing matrix (spec "Testing" → per-task steps), compatibility (goldens → Task 7).
- **Deliberately out of scope per spec:** checkpoint/resume, budget semantics, verifier-exception events, quote minimum length, prompt-injection guards, dedupe merges, size caps, `--out` validation, Markdown escaping.
- **Known behavioral test updates:** `test_13_non_validation_model_behavior_propagates` (Task 2) and `test_out_of_range_llm_index_raises_value_error_without_a_report` (Task 5) are *replaced*, not deleted — their old expectations contradict the new contract.
