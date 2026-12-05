# Checkpoint/Resume — Design Spec

Date: 2026-08-17
Status: approved (brainstorming complete, pre-plan)
Parent spec: [2026-08-01-mimir-design.md](2026-08-01-mimir-design.md)
Follows: [2026-08-08-fail-soft-core-design.md](2026-08-08-fail-soft-core-design.md) (deferred item: "checkpoint/resume")

## Problem

Phase 5 made failures *honest* — a run that hits an error stops with a partial
report and a truthful `stop_reason`. It did not make them *recoverable*:

1. **Interrupts discard everything.** `KeyboardInterrupt` at minute 9 of a deep
   run exits 130 with no artifacts; the only recourse is a full redo from zero.
2. **Error stops can't be continued.** A transient map/reflect `LLMCallError`
   produces a partial report, but retrying means paying for the whole run again
   even though the completed iterations were fine.

## Scope

In scope:

- A `Checkpoint` docmodel capturing full engine state at iteration boundaries.
- Engine snapshot emission via an `on_checkpoint` callback (engine stays
  I/O-pure); resume via a `resume` parameter on `compile()`.
- CLI `--resume` reading `<out>/checkpoint.json`; checkpoint lifecycle rules
  (kept on error/interrupt, deleted on finished runs).
- Retriever re-attach by name on resume, with degrade-and-warn when a
  checkpointed retriever is absent.

Explicitly out of scope (deferred):

- Mid-iteration (per-stage) checkpoints. Resume re-runs at most one full
  iteration; the state machine that finer granularity requires is not worth it.
- Resuming a *finished* run to extend it (e.g. resume with a bigger budget).
  Finished runs delete their checkpoint.
- Multiple or versioned checkpoint files per run; run-to-run checkpoint history.
- Budget overshoot semantics and `Budget` input validation (still deferred from
  phase 5).

## Design

### 1. Checkpoint model (`src/mimir/checkpoint.py`, new)

Two frozen docmodels (`ConfigDict(frozen=True)`, `extra="forbid"`), matching
the events style:

```python
class SourceCheckpoint(DocModelBase):
    """One deduped source, serialized. The live retriever ref becomes a name."""

    source_id: str
    item: RetrievedItem
    evidence_text: str
    evidence_tier: Literal["full", "snippet", "none"]
    retriever_name: str
    corroborating: list[str]
    lineage: list[str]  # question ids; sorted for deterministic output


class Checkpoint(DocModelBase):
    """Full engine state at an iteration boundary."""

    version: int = 1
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

`version` is the forward-compat hook: it is a plain `int` (not a `Literal`) so
that a checkpoint with an unknown version *can* be parsed and then rejected
with a clean error, never a best-effort guess.

`Checkpoint` and `SourceCheckpoint` are re-exported from `mimir`.

### 2. Ports (`src/mimir/ports.py`)

One new type alias next to `OnEvent`:

```python
OnCheckpoint = Callable[[Checkpoint], None]
```

(Imported from `.checkpoint`; no protocol — it's a plain callback like `OnEvent`.)

### 3. Deduper export/restore (`src/mimir/engine/dedupe.py`)

The deduper's merged records are the one piece of engine state the pipeline
doesn't already hold as plain data. `Deduper` gains two public methods so the
pipeline never reaches into `_records`:

- `export() -> list[SourceCheckpoint]` — one entry per merged record, in
  creation order (this preserves `src_NNN` id assignment on restore).
- `restore(records: list[SourceCheckpoint], retrievers: dict[str, Retriever])`
  — rebuilds merged records, re-attaching each record's fetch reference by
  looking up `retriever_name` in `retrievers`. A name absent from the dict
  means the retriever is unavailable on resume: the record is restored
  normally but its fetch ref is `None`, so it can never receive a tier
  upgrade.

### 4. Engine snapshot and resume (`src/mimir/engine/pipeline.py`)

`compile()` gains two keyword-only params, both defaulting to `None`:

```python
def compile(
    topic: str | ResearchScope,
    *,
    retrievers: list[Retriever],
    llm: LLMClient,
    verifier: Verifier | None = None,
    budget: Budget | None = None,
    narrative: bool = False,
    on_event: OnEvent | None = None,
    on_checkpoint: OnCheckpoint | None = None,
    resume: Checkpoint | None = None,
) -> ResearchReport:
```

**Snapshot points** (two, both call `on_checkpoint` only if provided):

1. *After plan* — state with `iteration=0`, planned queries in `pending`,
   everything else empty. An interrupt during iteration 1 is still resumable.
2. *At the loop's single continuation point* — after reflect yields fresh
   follow-ups, just before `continue`. Break paths (stop decisions and error
   stops) do **not** snapshot. Consequence: a resume re-runs at most one full
   iteration, which is exactly the right retry semantics for transient
   mid-iteration failures.

The docstring gains a paragraph: with `on_checkpoint`, state is emitted after
plan and at each continuing iteration; with `resume`, planning is skipped and
the loop re-enters at `resume.iteration + 1`.

**Resume path:**

- `resume.scope` must equal the scope derived from `topic` (after the
  `str → ResearchScope` wrap); mismatch raises `ValueError`. The CLI always
  passes the checkpoint's own scope, so only direct API users can trip this.
- `narrative` comes from the checkpoint (`resume.narrative`), not the argument;
  document that the argument is ignored on resume. (The CLI likewise takes it
  from the checkpoint.)
- Plan is skipped entirely; `sub_questions`, `pending`, `ledger`, deduper
  records, findings, processed sets, coverage, counters, and `survivor_ids`
  are all restored from the checkpoint. `_CountingLLM.calls` is seeded from
  `llm_calls` so budget enforcement continues across the resume.
- The loop re-enters at `iteration + 1` and runs normally from there. `budget`,
  if passed, applies against the accumulated counters.
- **Missing retrievers:** while restoring, any `retriever_name` not present
  among the injected `retrievers` resolves to `None` (see §3). One
  `FetchFailed(source_id=..., reason="retriever '<name>' unavailable on resume")`
  is emitted per affected source at restore time — reusing the existing event
  and CLI rendering rather than adding a type. `_fetch` already guards on
  record state; it is extended to skip records whose fetch ref is `None`.
- `version` other than 1 raises `ValueError` (defense in depth; the CLI also
  validates on load).

**Determinism requirement:** finding ids (`f_NNN`) and source ids (`src_NNN`)
are position-derived, so a resumed run that redoes one interrupted iteration
regenerates the same ids the uninterrupted run would have produced. This is
what makes the golden property test (§6) meaningful.

### 5. CLI (`src/mimir/cli.py`)

- New flag: `--resume` (store_true). The `topic` positional becomes optional
  (`nargs="?"`); required unless `--resume` is given.
- **Fresh runs:** the CLI builds an `on_checkpoint` closure that writes
  `<out>/checkpoint.json` via the existing `_write_atomic`, on every run. A
  fresh (non-`--resume`) run also deletes any existing `checkpoint.json` at
  startup, so a stale checkpoint from an older crashed run never masquerades
  as resumable state for the new one.
- **Resume runs:** load `<out>/checkpoint.json`; on missing file, invalid
  JSON, validation failure, or unknown version, print
  `error: cannot resume: <reason>` to stderr and return 2 (same class as the
  existing config errors). If a topic was also passed and its scope differs
  from the checkpoint's, print `error: topic does not match checkpoint` and
  return 2. Otherwise call `compile(checkpoint.scope, ..., resume=checkpoint,
  narrative=checkpoint.narrative)` and print
  `resumed from iteration N (M LLM calls, K retriever calls so far)` to stderr.
- **Lifecycle rule:** when `compile()` returns with `stop_reason != "error"`
  the run is finished — delete `checkpoint.json` (`missing_ok=True`). When
  `stop_reason == "error"` keep it, and print
  `resume with: mimir --resume --out <dir>` to stderr after the stop line.
- **Interrupt:** the `KeyboardInterrupt` handler's message becomes
  `interrupted — resume with: mimir --resume --out <dir>`; exit code stays 130.
  The last checkpoint is already on disk (per-iteration writes), so the handler
  does no extra work.
- Module docstring updated to mention checkpoint/resume.

### 6. Testing

New `tests/test_checkpoint.py`:

- **Golden property (the money test):** an uninterrupted run and an
  interrupted-then-resumed run produce identical reports except `generated_at`.
  Drive it with `FakeLLM` scripted to raise `KeyboardInterrupt` at a mid-run
  call; capture checkpoints in an in-memory list via `on_checkpoint`; resume
  from the captured checkpoint with the remaining script. Assert report
  equality and that the resumed run made no plan call.
- Interrupt during iteration 1 → resume from the post-plan (`iteration=0`)
  checkpoint still completes correctly.
- Scope mismatch on resume raises `ValueError`.
- Missing retriever on resume: `FetchFailed` emitted with the
  `unavailable on resume` reason, affected source keeps its tier, run
  completes with an honest report.
- `Checkpoint` JSON round-trip (`model_validate_json(model_dump_json())`),
  and unknown-version rejection.

`tests/test_cli.py` additions:

- Resume happy path: seed a real `<out>/checkpoint.json` (written by a first
  `main()` call that errors out), then `main(["--resume", "--out", ...])`
  completes and prints the `resumed from iteration` line.
- Missing and corrupt checkpoint files → exit 2 with the clean
  `cannot resume` message, no traceback.
- Conflicting topic with `--resume` → exit 2.
- After a successful run, `checkpoint.json` is gone; after an error-stop run,
  it exists and stderr contains the `resume with:` hint.
- Interrupt message includes the resume hint; exit still 130.

No report schema changes, so existing goldens are untouched. Full suite and
`ruff check` green before commit.

### Compatibility

- Additive-only: two new optional params on `compile()`, new module, new
  exports, new CLI flag. No existing signatures narrowed, no report fields
  changed, fakes unchanged.
- `FakeLLM` already supports scripting arbitrary exceptions (phase 5), which
  the interrupt tests reuse — no fake changes needed.
