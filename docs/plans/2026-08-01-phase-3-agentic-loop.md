# Phase 3 Brief — The Agentic Loop (reflect + guard + Budget + narrative)

- **Status:** ready for implementation. Manager: k3. Same working agreement as phases 1–2 (spec is
  source of truth, this brief pins looseness, stop-and-ask, no network, TDD).
- **Prerequisite:** phase 2 merged at `65690e4`. The linear pass works end-to-end on fakes.
- **Phase goal (spec §9.3 — the mindblowing phase):** wrap the phase-2 body in `while` + `reflect` +
  `guard`; add `Budget`; `iterations_run` / `unresolved_gaps` become honest products of a real loop;
  rabbit holes get generated; the optional narrative layer lands. This is what turns Mimir from a
  pipeline into a research *agent*.

---

## 1. Public surface (additive only — no phase-2 breakage)

```python
# mimir/__init__.py gains:
class Budget(DocModelBase):            # new file: src/mimir/budget.py
    max_iterations: int | None = None  # None = use depth default
    max_llm_calls: int | None = None   # None = unlimited; counts complete_structured calls
    max_retriever_calls: int | None = None  # None = unlimited; counts search + fetch calls

def compile(
    topic: str | ResearchScope,
    *,
    retrievers: list[Retriever],
    llm: LLMClient,
    verifier: Verifier | None = None,
    budget: Budget | None = None,      # NEW — None ⇒ defaults from scope.depth
    narrative: bool = False,           # NEW — opt-in narrative layer (spec §7)
    on_event: OnEvent | None = None,
) -> ResearchReport
```

- Depth defaults: `max_iterations` = **shallow 1, standard 3, deep 6** (best-N stays 3/5/8 from
  phase 2). An explicit `Budget` overrides depth defaults entirely. Call budgets default unlimited.
- **Budget counts calls, not tokens** (spec §5 amended): the `LLMClient` port returns bare models —
  there is no usage channel to count tokens through, and adding one would break the phase-1 port.
  Calls are the deterministic, testable proxy. Token accounting is a documented future extension.
- **Iterations are atomic.** Budget is checked at iteration *boundaries* (and `max_iterations` is the
  loop count itself). A budget that runs out mid-iteration lets the iteration finish; the loop then
  stops and assembles from coherent state. No half-annotated reports, ever.

## 2. Loop semantics (pin-level)

```
resolve budget from depth; plan ONCE (sub-question ids are fixed for the whole run —
re-planning per iteration would shift every reference)
query ledger := normalized seed queries from plan
state: sources (incremental dedupe), findings, annotated-source ids, verified-finding ids,
       per-source lineage, rabbit holes, call counters
iteration := 0
loop:
    iteration += 1                                  # max_iterations is enforced here
    emit IterationStarted(iteration)
    retrieve   only queries not in the ledger (fan across retrievers; failures ⇒ empty)
    dedupe     INCREMENTAL — merge new items into the existing source set (§3)
    screen     re-run globally over all sources (lineage grows across iterations)
    fetch      new survivors lacking full text
    annotate   NEW survivors only (never re-annotate — §4)
    verify     NEW findings only (verify-once)
    map        re-run globally over ALL findings (coverage may strengthen; contradictions accumulate)
    enforce    mechanical coverage rules, exactly as phase 2
    emit CoverageMapped + GapDetected per thin/absent sq
    reflect    (skip if this is the last allowed iteration) thin/absent sq ONLY →
               follow-up queries + rabbit holes (§5)
    guard — stop, emit LoopStopped(reason), when the FIRST of these holds:
        "coverage"        no thin/absent sub-questions remain
        "convergence"     no new sources this iteration, OR reflect produced no follow-ups,
                          OR every follow-up is already in the query ledger
        "budget"          max_llm_calls or max_retriever_calls reached (checked at boundary)
        "max_iterations"  iteration == max_iterations
    otherwise: new queries := fresh follow-ups, added to the ledger
assemble (§6); narrate if narrative=True (§7)
```

- **Convergence on "no new sources"** means: this iteration's dedupe added zero new `SourceRef` ids.
- **Empty retrieval on iteration 1** stays the phase-2 honest-empty report (loop stops on convergence).
- `SourcesRetrieved` event: `total` = cumulative items ever received, `new_this_iteration` = this
  iteration's receipts.

## 3. Incremental dedupe (refactor of `engine/dedupe.py`)

- Introduce a stateful `Deduper` (keeps the merged records across iterations): `add(batch) ->
  list[str]` returns the ids of **newly created** sources. Existing `src_NNN` ids never change; new
  sources get the next ids in sequence. Cross-iteration merges union `corroborating_retrievers` and
  lineage, and may upgrade an existing source's evidence tier — but see §4: upgraded evidence only
  matters for sources not yet annotated.
- Keep the pure `dedupe()` function working (thin wrapper over a fresh `Deduper`) so phase-2 tests
  are untouched.

## 4. Permanence rules (what may never change mid-run)

- **Findings are write-once.** Once annotated, a source is never re-annotated; once verified, a
  finding is never re-verified. The LLM call counters and FakeLLM queues must be able to prove this.
- **Referential integrity over screen churn:** survivors are recomputed globally each iteration, so a
  source can be displaced by better ones. A displaced source that HAS findings stays in
  `report.sources` — final `sources` = final survivors ∪ any source with findings. (Without this, a
  displaced source's findings dangle. Non-negotiable.)

## 5. reflect (LLM) + rabbit holes

- `schemas.py` gains `ReflectOutput { follow_ups: list[{sub_question_index, text}],
  rabbit_holes: list[{question, rationale, sparked_by_finding_indices}] }` — index-based, as always.
- Prompt (`reflect_prompt`): presents each thin/absent sub-question with its counts and existing
  findings, plus the normalized queries already asked (so the model doesn't repeat itself); instructs:
  targeted follow-ups ONLY for thin/absent questions; out-of-scope-but-interesting adjacents go to
  rabbit holes, each grounded in ≥1 finding index.
- **Rabbit holes:** engine resolves finding indices → `sparked_by_finding_ids`, and derives
  `sparked_by_source_ids` from those findings' `source_ref_id`s (deduped). Accumulate across
  iterations; dedupe by normalized question text (casefold + whitespace-collapse). An out-of-range
  sparked_by index ⇒ **drop that hole** (garnish, not load-bearing — unlike findings, which raise).
- reflect runs on fakes via the same FakeLLM; no reflect call happens when the loop is about to stop
  (i.e. after a final-iteration map, reflect is skipped — don't burn a call for nothing).

## 6. assemble (multi-iteration)

- `iterations_run` = actual count. `unresolved_gaps` from final coverage (empty when stopped by
  "coverage"). `rabbit_holes` as accumulated. Funnel: same 4 stages, counts cumulative across the
  whole run (`identified`.count_in = all items ever received; `resolved` = sources with ≥1 finding).
- Everything else as phase 2 — the assembled report validates on first construction.

## 7. narrative (opt-in, final step)

- `schemas.py` gains `NarrativeOutput { executive_summary, per_theme_synthesis: list[{theme, text,
  finding_indices}] }`. One LLM call after the loop, only when `narrative=True` and findings exist.
- Engine resolves indices → `finding_ids` per theme; `finding_ids_cited` = union across summary +
  themes. **Narrative prompt requires every sentence to be backed by finding indices** (content
  requirement, spec §7).
- Fail-soft for this optional layer: empty `finding_indices` everywhere, or out-of-range indices that
  resolve to nothing ⇒ `report.narrative = None` (never an invalid Narrative, never a crash).
  Out-of-range indices within an otherwise-cited narrative are dropped silently.
- `narrative=False` (default): no LLM call, `narrative=None`.

## 8. Prompts (content requirements — wording yours, reviewed at PR)

- `reflect_prompt`: includes per-sq strength + counts, finding texts with indices, queries already
  asked; demands follow-ups only for thin/absent; demands grounded rabbit holes; index-based output.
- `narrative_prompt`: includes findings (text, verification, source, quote) with indices and the
  coverage table; demands every claim trace to finding indices; forbids introducing absent claims.

## 9. Test list (write first — all deterministic on fakes)

1. **Two-iteration strengthening:** iteration 1 leaves sq_002 thin → reflect follow-up → iteration 2
   finds sources, coverage → strong ⇒ `LoopStopped("coverage")`, `iterations_run=2`, gaps empty.
2. **Convergence (no new sources):** reflect follow-up returns only already-seen items ⇒
   `LoopStopped("convergence")`.
3. **Query ledger:** reflect repeats an already-asked query ⇒ not re-executed (assert retriever call
   log) ⇒ convergence stop.
4. **Empty reflect:** no follow-ups ⇒ convergence stop, no extra retriever calls.
5. **max_iterations:** persistent thin coverage, `max_iterations=2` ⇒ stops at 2,
   `LoopStopped("max_iterations")`, honest non-empty `unresolved_gaps`.
6. **Call budget:** tiny `max_llm_calls` ⇒ `LoopStopped("budget")`, partial report still validates.
7. **Atomicity:** budget exceeded mid-iteration ⇒ iteration completes; stop happens at the boundary.
8. **Depth defaults:** `shallow` ⇒ exactly 1 iteration and NO reflect call; `standard` ⇒ ≤3.
9. **Stable ids:** iteration-1 `src_`/`f_`/`sq_` ids unchanged after iteration 2; new ids continue
   the sequence.
10. **Cross-iteration dedupe:** same DOI arrives in iteration 2 ⇒ merged, `corroborating_retrievers`
    unioned, no new SourceRef.
11. **No re-annotation + displaced-source integrity:** a source annotated in iteration 1 is not
    re-annotated in iteration 2 (FakeLLM queue proves it); if displaced from screen, it still appears
    in `report.sources` and its findings resolve.
12. **Verify-once:** `verifier` call count == number of NEW findings across the run.
13. **Rabbit holes:** grounded hole ⇒ resolved finding + source ids in report; duplicate questions
    across iterations deduped; out-of-range sparked_by index ⇒ hole dropped, run unaffected.
14. **Narrative:** `narrative=True` ⇒ one post-loop LLM call, cited ids resolve; narrative citing
    nothing ⇒ `narrative=None`; default ⇒ no call, `None`.
15. **Events:** full two-iteration sequence asserted in order, incl. cumulative `SourcesRetrieved`
    and final `LoopStopped` with the right reason.
16. **Phase-2 preservation:** with reflect scripted to empty follow-ups, the run is exactly one
    iteration and the report matches the phase-2 golden (except fields the loop legitimately adds).
17. **Golden:** scripted two-iteration run ⇒ `tests/golden/report_phase3.json` (GOLDEN_OVERWRITE=1,
    `generated_at` pinned as before).

## 10. Acceptance criteria

- `uv run pytest` green (phases 1–2 untouched and green), `ruff check` clean.
- `Budget` and the new `compile` params are the only top-level export additions.
- No threads/async/new dependencies. LLM exceptions still propagate; retriever/verifier/fetch
  exceptions still fail-soft per call. (ruling 2026-08-07: annotate + narrative tolerate
  StructuredOutputError — skip-and-count with events; plan/reflect/map still propagate)
- The guard can never spin: every stop reason is reachable and tested.

## 11. Pinned answers

- Budget counts **calls**, not tokens (port has no usage channel; adding one breaks phase 1).
- Iterations are **atomic**; budget is enforced at boundaries.
- Plan runs **once**; sq ids are fixed for the run.
- Findings are write-once (no re-annotation, verify-once).
- `report.sources` = final survivors ∪ sources-with-findings.
- Rabbit-hole grounding failures drop the hole; finding/coverage index failures still raise.
- reflect is skipped when the loop is about to stop.
- **Phase-2 test reconciliation (review ruling, 2026-08-05):** acceptance's "phases 1–2 untouched and
  green" means *assertions and reports* unchanged, not zero edits to fixtures. Exactly two mechanical
  edits are permitted: (a) FakeLLM scripts in phase-2 tests gain a trailing empty `ReflectOutput`
  (no follow-ups, no rabbit holes) wherever the loop would now call reflect — the empty reflect
  triggers the convergence stop, so the run stays at exactly one iteration and every report,
  including the phase-2 golden, is byte-identical; (b) the expected event list in
  `test_engine_events.py` gains a trailing `LoopStopped("convergence")`. No other phase-1/2 test
  changes; the engine is NOT to be bent (no reflect suppression, no opt-in loop) to keep fixtures
  untouched.
