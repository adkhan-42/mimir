# Phase 2 Brief — The Linear Pass (`compile()`)

- **Status:** ready for implementation. Manager: k3. Read the phase 1 brief's preamble — the same rules
  apply (spec is source of truth, this brief pins looseness, stop-and-ask instead of improvising,
  no network, TDD).
- **Prerequisite:** phase 1 merged at `5d6808a`. The contract, ports, fakes, and `text.py` helpers
  exist and are tested. Do not modify phase-1 files except where this brief says so.
- **Phase goal (spec §9.2):** `compile()` runs `plan → retrieve → dedupe → screen → fetch → annotate →
  verify → map → assemble` exactly **once** and returns a valid `ResearchReport`. No loop, no reflect,
  no budget, no narrative — phases 3–4. The engine's output must always pass the phase-1 report
  validators: **a structurally valid report is the engine's own contract.**

---

## 1. Public surface

```python
# mimir/__init__.py gains one export:
def compile(
    topic: str | ResearchScope,
    *,
    retrievers: list[Retriever],          # ≥ 1 — ValueError if empty
    llm: LLMClient,
    verifier: Verifier | None = None,
    on_event: OnEvent | None = None,
) -> ResearchReport
```

- `str` topic ⇒ `ResearchScope(topic=topic)`. `budget=` and `narrative=` are **not** in this
  signature — they arrive in phase 3 as additive optional params.
- Nothing else new is exported at top level. Engine internals stay internal (`mimir.engine`).

## 2. Module layout (new)

```
src/mimir/engine/
    __init__.py        # empty
    pipeline.py        # compile() + the step functions
    dedupe.py          # ported merge helpers + dedupe()
    schemas.py         # LLM structured-output schemas (internal, NOT exported from mimir)
    prompts.py         # prompt builder functions (pure string functions)
tests/
    test_engine_dedupe.py
    test_engine_pipeline.py
    test_engine_events.py
    golden/report_phase2.json   # new; phase-1 golden stays untouched
```

## 3. The pipeline, step by step (pin-level detail)

Engine-assigned ids, deterministic: `sq_001…`, `src_001…`, `f_001…` (zero-padded, first-seen order).

### plan (LLM)
- Input: scope. If `scope.sub_questions` is seeded, plan keeps them **verbatim** and only generates
  queries; if empty, the LLM proposes sub-questions too.
- LLM output schema (`schemas.py`): `PlanOutput { sub_questions: list[str], queries: list[PlannedQuery] }`,
  `PlannedQuery { sub_question_index: int, text: str (min 1) }`. **All LLM outputs reference by index,
  never by id** — the engine resolves indices to engine-assigned ids, so the LLM can never mint a
  dangling reference. Engine rejects (ValueError) an out-of-range index — the LLM's mistake must not
  produce an invalid report.
- Engine assigns `sq_001…`; emits no event.

### retrieve
- Fan every planned query across **all** retrievers, **sequentially** (parallelism is a later
  optimization; behavior must not depend on it). A retriever raising ⇒ that call yields `[]` and the
  run continues (failure isolation; record nothing in v1 — the funnel's identified count simply
  reflects what came back).
- `SearchFilters`: `year_min/year_max` from `scope.recency_window`, `hints` from
  `scope.retriever_hints`, `limit` default.
- Emits `SourcesRetrieved(total=<items ever received>, new_this_iteration=<same — one iteration>)`.

### dedupe (`dedupe.py`)
Port from `/home/aadil/projects/research_proj/citations/src/citations/merge.py`: `normalize_doi`,
`_title_key`, `_surname_key`, `author_overlap` (floor 0.6), and the `same_work` guard logic. Adapt to
`RetrievedItem`; do **not** import from citations. Add URL normalization: lowercase, strip scheme,
strip leading `www.`, strip trailing slash.
- Merge key precedence: normalized DOI > normalized URL > title-key.
- **Title-key-only merges require the `same_work` guard**: equal title-key AND `author_overlap ≥ 0.6`
  when both sides have authors; if either side lacks authors, title-key match alone does NOT merge
  (fail closed — a false merge is worse than a duplicate).
- Merging unions `corroborating_retrievers` (from each item's `provenance`, first-seen order) and
  keeps the **best evidence text** (full_text > snippet) and richest metadata (prefer the record with
  a DOI, then first-seen).
- Output: `SourceRef`s (`src_001…`) + an internal map `source_id → EvidenceText { text: str,
  tier: Literal["full","snippet","none"], item: RetrievedItem, retriever: Retriever }` (the item +
  originating retriever are kept for the fetch step; first-seen retriever wins).
- Funnel: stage `identified` (count_in = items received, count_out = same), stage `deduped`
  (count_in = items, count_out = unique sources).

### screen
- Each source is associated with the sub-question(s) of the query(ies) that surfaced it. Keep the
  **first N sources per sub-question** in retrieval order — deterministic, LLM-free (relevance ranking
  is a documented future upgrade, not v1). N by depth: `shallow=3, standard=5, deep=8`.
- Funnel: stage `screened` (count_in = unique sources, count_out = survivors).

### fetch
- For each survivor with tier `snippet`/`none`, call its originating retriever's `fetch_text(item)`.
  Success ⇒ internal text record upgrades to `full` (SourceRef.text_tier is engine-internal state
  until assembly — set it at assemble time from the final record). Exceptions ⇒ keep current tier,
  continue (same failure isolation as retrieve).

### annotate (LLM)
- One LLM call per surviving source that has non-empty text. Output: `AnnotationOutput { findings:
  list[AnnotatedFinding] }`, `AnnotatedFinding { text, evidence_quote: str | None, confidence,
  sub_question_indices: list[int] }` (indices into the report's sub-question list).
- **Containment gate (spec §3):** every non-None `evidence_quote` goes through
  `quote_contained(quote, source_text)`. Fail ⇒ discard the quote, keep the finding as `unverified`
  with `evidence_quote=None`, emit `QuoteRejected(finding_text, reason="quote_not_in_source")`.
- Engine assigns `f_001…`, sets `source_ref_id`, initial `verification="unverified"`.
- Sources with empty text produce no findings (there is nothing to annotate).

### verify (only when `verifier` is not None)
- For each finding: look up its source's text. Empty text ⇒ skip, stays `unverified` (the phase-1
  contract pin — verify is never called without text).
- `verifier.verify(finding.text, source_text)` ⇒ `VerdictModel`. On success the finding takes the
  verdict and the **verifier's** `evidence_quote` (authoritative, replacing the LLM's).
- **Trust-but-verify the verifier:** containment-check the verifier's quote too. Fail ⇒ finding stays
  `unverified`, emit `QuoteRejected(finding_text, reason="verifier_quote_not_in_source")`. The
  verifier is consumer-supplied; Mimir's guarantee is about the *report*, so every quote is gated,
  whoever produced it.

### map (LLM)
- Input prompt includes, per sub-question, the **deterministic counts the engine computed** (finding
  count, verified count, text tiers) plus the findings themselves — coverage is judged from evidence,
  not vibes (spec §5).
- Output: `MapOutput { coverage: list[{ sub_question_index, strength, supporting_finding_indices }],
  contradictions: list[{ finding_index_a, finding_index_b, note }] }`, index-based, range-checked.
- **Engine mechanically enforces coverage rules after the LLM speaks, before assembly** (the report
  validators must never see a violation): `absent` ⇔ zero supporting findings (override either
  direction); when a verifier is active, cap `strong` → `thin` unless ≥1 supporting finding is
  `verified`.
- Emits `CoverageMapped({sq_id: strength})` and one `GapDetected(sq_id)` per thin/absent sub-question.

### assemble
- `unresolved_gaps` = ids of sub-questions whose coverage is `thin` or `absent` (required, honest).
- Funnel stage `resolved` (count_in = screened survivors, count_out = sources with ≥1 finding).
- `iterations_run=1`, `verifier=verifier.name if verifier else None`, `generated_at=datetime.now(UTC)`,
  `narrative=None`, `rabbit_holes=[]` (phase 3), `contradictions` from map.
- The assembled report must validate on first construction — no repair passes.

## 4. `prompts.py`

Pure functions returning strings. Unit-tested only for *content requirements* (cheap substring
asserts), not wording — wording is yours, manager reviews at PR. Requirements:
- **plan**: instructs the model to produce 3–7 sub-questions (when unseeded) and 1–3 focused queries
  per sub-question; states the topic, recency window, and hints verbatim.
- **annotate**: demands atomic claims, verbatim quotes copied exactly from the provided text, and
  warns that quotes not present in the text will be mechanically discarded (telling the model about
  the gate measurably reduces fabrication).
- **map**: presents the engine-computed counts alongside findings; instructs that contradictions are
  for genuine cross-source disagreement, and that coverage must follow the counts.

## 5. Test list (write first — all deterministic on fakes)

1. **Happy path, no verifier:** scripted retrievers + FakeLLM end-to-end ⇒ valid report; all findings
   `unverified`; `iterations_run=1`; funnel counts correct; gaps = thin/absent sq ids.
2. **Happy path, with FakeVerifier:** verified findings appear; `report.verifier == "fake-verifier"`;
   a `strong` coverage survives assembly (has a verified supporter).
3. **Containment:** annotate returns a fabricated quote ⇒ discarded, finding `unverified`,
   `QuoteRejected("quote_not_in_source")` emitted.
4. **Verifier containment:** FakeVerifier scripted with an out-of-text quote ⇒ finding `unverified`,
   `QuoteRejected("verifier_quote_not_in_source")`.
5. **Text-less source:** tier `none` ⇒ no annotate call, no verify call, no findings.
6. **fetch upgrade:** snippet-tier survivor whose retriever supplies `fetch_text` ⇒ annotated from the
   full text, final `text_tier="full"`.
7. **Dedupe:** same DOI via two retrievers ⇒ one SourceRef, both in `corroborating_retrievers`; URL
   variants (scheme/www/trailing-slash/case) merge; title-key + author overlap ≥0.6 merges; title-key
   with overlap <0.6 or missing authors does NOT merge; best text tier wins on merge.
8. **Screen:** >N items for a sub-question ⇒ exactly N survive, first-N in retrieval order, funnel
   `screened` counts right; depth changes N.
9. **Empty retrieval:** all retrievers return `[]` ⇒ still a valid report: zero findings, all coverage
   `absent`, all sub-questions in `unresolved_gaps`, funnel stages present with zero counts. (The
   honest empty report — do not skip this one.)
10. **Seeded scope:** `sub_questions` seeded ⇒ preserved verbatim in the report; plan LLM asked only
    for queries.
11. **Events:** a recorded `on_event` sink sees the expected types in order (`IterationStarted(1)` →
    `SourcesRetrieved` → `CoverageMapped` → `GapDetected`…, `QuoteRejected` where applicable). No
    `LoopStopped` in phase 2.
12. **Strong-cap:** verifier active, map LLM returns `strong` with zero verified supporters ⇒ report
    contains `thin` (engine capped it) and validates.
13. **Index safety:** LLM output with an out-of-range index ⇒ `ValueError`, no partial report.
14. **`compile(topic, retrievers=[])` ⇒ `ValueError`.**
15. **Golden:** the scripted happy-path run serializes to `tests/golden/report_phase2.json`
    (GOLDEN_OVERWRITE=1 regeneration, same pattern as phase 1; `generated_at` excluded or pinned —
    your choice, pin it in the test).

## 6. Acceptance criteria

- `uv run pytest` green (phase-1 suite untouched and still green), `ruff check` clean.
- Every engine-produced report passes the phase-1 validators on construction — by design, not by
  repair.
- `compile` importable from `mimir` top level; nothing else new exported.
- No network, no threads/async, no new dependencies.

## 7. Pinned answers

- `budget`/`narrative` params: absent from the signature until phase 3 (additive then, no churn).
- Retriever/verifier/fetch exceptions: caught, treated as empty/failed for that call, run continues.
  LLM exceptions: **propagate** (a dead LLM means no plan/annotate/map — nothing honest to emit).
  (ruling 2026-08-07: annotate + narrative tolerate StructuredOutputError —
  skip-and-count with events; plan/reflect/map still propagate)
- `SourcesRetrieved.new_this_iteration` == `total` in phase 2 (single iteration).
- Source↔sub-question association comes from the *query lineage*, not LLM judgment.
- `generated_at`: `datetime.now(timezone.utc)`; the golden test pins it during serialization.
- **Phase-2 review rulings (manager, post-implementation):**
  - `RetrievedItem.authors` is a first-class typed field, NOT `extra["authors"]` — `extra` stays
    genuinely uninterpreted by core (spec §3 amended). Dedupe reads the field directly.
  - `report.sources` = screened survivors only; screened-out records live on in funnel counts.
  - The golden file pins `generated_at`; runtime reports use real UTC.
