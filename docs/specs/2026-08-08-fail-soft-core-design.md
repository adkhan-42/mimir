# Fail-Soft Core — Design Spec

Date: 2026-08-08
Status: approved (brainstorming complete, pre-plan)
Parent spec: [2026-08-01-mimir-design.md](2026-08-01-mimir-design.md)

## Problem

A robustness audit (two parallel codebase surveys, 2026-08-08) found that Mimir's
engine tolerates exactly one failure class — `StructuredOutputError` — and treats
everything else as fatal:

1. **Transient LLM transport errors kill the run.** A single 429/5xx/network error
   at any call site (annotate, map, reflect, narrative) propagates out of
   `compile()`; the CLI prints a traceback and writes nothing. The adapter retries
   only schema-validation failures.
2. **Schema-valid but semantically-invalid LLM output kills the run.** Out-of-range
   indices, duplicate coverage entries, and self-contradiction pairs raise uncaught
   `ValueError` at plan, annotate, map, and reflect time (`pipeline.py` `_index`,
   `_build_coverage`).
3. **Retriever failures are silent and dishonest.** Search/fetch exceptions are
   swallowed into empty results with no event; the loop then stops with
   `stop_reason="convergence"` — a rate-limited Tavily produces an exit-0 report
   indistinguishable from "nothing exists on this topic".
4. **Output is all-or-nothing.** The CLI writes no artifact until `compile()`
   returns; a failure at minute 9 of a deep run discards all work, and a crash
   mid-write can leave a half-written or mismatched `report.json`/`report.md` pair.

## Scope

In scope (theme 1 of the audit, "don't lose work"):

- LLM error contract + adapter retry with backoff.
- Engine per-call-site fail-soft policy; `compile()` always returns a report once
  planning succeeds.
- Skip-and-count for semantically-invalid LLM output, with events.
- Retriever-failure events and honest stop reasons.
- Report `stop_reason` field; CLI clean-error handling and atomic writes.
- Fake upgrades + tests for all of the above.

Explicitly out of scope (deferred to later phases):

- Checkpoint/resume (`--resume`, per-iteration state persistence).
- Budget overshoot semantics and `Budget` input validation.
- Verifier exception visibility; trustworthiness fixes (quote minimum length,
  finding-text grounding, prompt-injection guards, dedupe false-merges).
- Size caps on prompts/snippets; `--out` validation; Markdown escaping.

## Design

### 1. LLM error contract (`ports.py`)

New exception:

```python
class LLMCallError(Exception):
    """The LLM call itself failed after the adapter's retries (LLMClient contract)."""
```

The `LLMClient` port now documents a two-error contract:

- `StructuredOutputError` — the model answered, but its output failed schema
  validation after output-retries.
- `LLMCallError` — the call itself failed: rate limit, 5xx, network, auth,
  context overflow. Raised after the adapter's own retries are exhausted, or
  immediately for non-retryable errors (e.g. 401/403).

Both are part of the port contract so future adapters honor the same behavior.

### 2. Adapter retry (`adapters/pydantic_ai_llm.py`)

`PydanticAILLM` gains a bounded retry loop around `agent.run_sync`:

- Retryable: pydantic-ai `ModelHTTPError` with status in
  {408, 409, 425, 429, 500, 502, 503, 504}, and transport-level errors
  (httpx transport errors propagated by pydantic-ai).
- Backoff: exponential with jitter — `base_delay * 2**attempt`, capped.
  Defaults: 3 attempts, 1 s base delay; both configurable via constructor
  (`max_attempts`, `base_delay`).
- On exhaustion, or immediately for non-retryable failures: raise
  `LLMCallError(str(exc)) from exc`.
- The existing validation-failure → `StructuredOutputError` mapping is unchanged
  and takes precedence (it is not retried by this loop; `output_retries` already
  covers it).

The engine never retries; retry policy lives only in the adapter, which is the
only place that knows provider semantics.

### 3. Engine per-call-site policy (`engine/pipeline.py`)

New `compile()` contract: **once planning succeeds, `compile()` always returns a
`ResearchReport`.** Failures become data — events, stop reasons, report fields.

| Call site  | On `LLMCallError` / `StructuredOutputError` |
|------------|----------------------------------------------|
| plan       | Fatal — nothing exists to report. Raises `LLMCallError`; CLI renders a clean one-line error, exit 1. |
| annotate   | Skip-and-count per source (existing behavior, extended from `StructuredOutputError` to both contract errors); `AnnotationFailed` event. |
| map        | Stop the loop with `stop_reason="error"`; compile a partial report from current state (coverage from the prior iteration, empty on the first). |
| reflect    | Stop the loop with `stop_reason="error"`; partial report. This iteration's coverage is already computed, so the partial is nearly complete. |
| narrative  | Skip-and-count (existing, extended to both errors); `NarrativeFailed` event. |

Semantic-validity fixes (currently uncaught `ValueError`):

- Bad index at **plan** (query), **annotate** (finding), **reflect** (follow-up):
  skip that entry, keep the rest.
- Bad index / duplicate coverage / self-contradiction pair at **map**: skip that
  entry, keep the rest. (Supporter-index lists also get deduped while here.)
- Every skip emits `InvalidLLMOutput(stage, reason)` — nothing is dropped
  silently.

Retriever-failure honesty:

- Search failures stay fail-open (`items = []`) but emit
  `SearchFailed(retriever, query, reason)`; fetch failures emit
  `FetchFailed(source_id, reason)`.
- If an iteration ran ≥1 search call and **every** search failed, the loop stops
  with `stop_reason="error"` — never `convergence`. Partial failure (at least one
  search succeeded) continues normally.

Deliberate non-goal: the safety net catches only the two contract exceptions at
known call sites. Unexpected engine bugs (`KeyError`, etc.) still raise — an
engine that converts its own bugs into partial reports would hide regressions
from the test suite.

### 4. Report (`report.py`)

One additive field:

```python
stop_reason: str | None = None  # "coverage" | "convergence" | "budget" | "max_iterations" | "error"
```

`None` exists only for deserializing legacy reports; `compile()` always sets it.
Golden files are regenerated.

### 5. Events (`events.py`)

All frozen, consistent with existing events:

- `SearchFailed(retriever: str, query: str, reason: str)`
- `FetchFailed(source_id: str, reason: str)`
- `InvalidLLMOutput(stage: str, reason: str)` — stage ∈
  {"plan", "annotate", "map", "reflect"}.
- `LoopStopped.reason` literal gains `"error"`; new optional field
  `detail: str | None = None` carries the error message.

`MimirEvent` union extended accordingly.

### 6. CLI (`cli.py`)

- Plan-time `LLMCallError` → one-line stderr message, exit 1, no traceback.
- `KeyboardInterrupt` → one-line message, exit 130.
- Progress handler renders the new events; failure events are always shown (not
  gated behind `--verbose`) — visibility is the point.
- Atomic writes: each artifact is written to a temp sibling in the same
  directory and renamed over the target, so a crash mid-write cannot leave a
  half-written file or destroy the previous run's output.

### 7. Fakes (`fakes/`)

- `FakeLLM`: can raise a scripted `LLMCallError` (or arbitrary exception) at a
  chosen call, alongside the existing output queue.
- `FakeRetriever`: scripted failures for `search` / `fetch_text`.

These unlock engine-policy tests that are currently impossible to write.

## Testing

- **Adapter** (`test_adapters_pydantic_ai_llm.py`): transient 429 retried then
  succeeds; exhaustion raises `LLMCallError`; 401 raises immediately without
  retry; validation failure still maps to `StructuredOutputError` (existing
  tests keep passing).
- **Engine** (`test_engine_pipeline.py`, `test_engine_loop.py`): each call-site
  policy per the table; partial report on map/reflect failure has
  `stop_reason="error"`, valid internal references, and honest coverage; bad
  indices at every site skip-with-event instead of raising; all-searches-fail →
  `stop_reason="error"` plus `SearchFailed` events; partial retriever failure →
  normal continuation.
- **CLI** (`test_cli.py`): plan failure → exit 1 with clean message and no
  artifacts; interrupt → exit 130; new events rendered; atomic write leaves no
  stray temp file.
- **Golden**: regenerated for the new `stop_reason` field.

## Compatibility

Everything is additive to public contracts: no port signature changes, no report
fields removed or newly required, existing tests pass unmodified except golden
files. Consumers injecting their own `LLMClient` are unaffected if they never
raise `LLMCallError` — their exceptions keep propagating as before (plan site)
or being caught only where they already were. Consumers *should* adopt the
two-error contract to get fail-soft behavior; the port docstring will say so.

## Acceptance criteria

- A deep run that hits a transient 429 mid-run retries and completes.
- A run whose LLM persistently 429s at map/reflect time still writes a valid
  partial `report.json` + `report.md` with `stop_reason="error"`, exit 0.
- A run with all searches failing stops with `stop_reason="error"` and visible
  `SearchFailed` progress lines — never a silent "converged" empty report.
- Malformed-index LLM output at any site never raises; each skip emits
  `InvalidLLMOutput`.
- `uv run pytest` and `uv run ruff check` green.
