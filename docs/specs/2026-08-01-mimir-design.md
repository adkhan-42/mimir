# Mimir — Research Engine Design Spec

- **Status:** approved 2026-08-01 (brainstorm converged). Ready for plan → TDD build.
- **Repo:** `~/projects/mimir` (new, standalone). This document is the origin-of-record.
- **Name:** *Mimir* — the Norse keeper of knowledge and wisdom. The package, CLI, and namespace are all
  `mimir`.
- **Quality bar:** the final product has to be *mindblowing* — a genuine research agent, not a
  search-plus-LLM wrapper. Every design call below is judged against that bar.

---

## 1. What this is

**Mimir** is a standalone, installable Python **library** that takes a *topic* and compiles a **research
report** — **irrespective of what consumes it**. It is the single research capability shared across many
unrelated projects (academic papers, deal sourcing, PE/VC, agentic presentations, …) so that research is
built **once**, not re-implemented per project.

One entry point:

```python
import mimir

report = mimir.compile(
    topic,                         # str | ResearchScope
    retrievers=[...],              # ≥ 1, injected by the consumer
    llm=...,                       # required — planning / annotation / reflection
    verifier=None,                 # optional — findings default to "unverified"
    budget=None,
    narrative=False,               # opt-in narrative layer (§7)
    on_event=None,                 # optional progress/event callback (§4)
)   # -> ResearchReport
```

The library imports **nothing project-specific** — only its own contract + pydantic/stdlib. Everything
that touches the outside world (retrieval, the model, verification) enters through an injected **port**.
This is the same discipline the `citations` engine in `research_proj` already lives by (it consumes a
model through an injected `LLMClient` port rather than importing an `agents` package); Mimir applies that
move one level up.

### Non-goals (v1)
- Not a service — but **service-ready**. Mimir itself is a library each consumer imports, and it
  contains zero service concerns (no auth, billing, queues, tenancy). A hosted product (website, paid
  API) is planned as a *separate consumer layer* on top — just another front door (§7) that happens to
  add accounts and billing. The contract already anticipates it: JSON-round-trippable reports are
  queue-checkpointable, `on_event` streams progress to a browser as easily as to a terminal, and a
  budget-stopped run still emits an honest partial report.
- Not a retriever. Mimir **orchestrates** retrievers; it does not implement search providers itself. A
  real web retriever ships as an adapter to *prove* the engine (phase 4), but retrieval breadth is a
  consumer concern.
- Not a renderer of final consumer artifacts (papers, decks, memos). Mimir emits a structured report + an
  optional narrative layer; each consumer projects that into its own format.

---

## 2. Architecture at a glance

```
                        mimir  (this repo — a library)
                 compile(topic) → [ports] → ResearchReport
                        ▲              ▲               ▲
   consumer injects ────┘   Retriever ─┘   LLMClient ──┘   Verifier (optional)
   its own adapters
        │                      ▲                 ▲                ▲
 ┌──────┴───────┐     ┌────────┴────────┐  ┌─────┴─────┐   ┌──────┴───────┐
 │ research_proj│     │ CitationsRetr.  │  │ any LLM   │   │ citations'    │
 │ (paper)      │     │ (wraps local    │  │ (DeepSeek,│   │ verify_claim  │
 │ deal_sourcing│     │  citations eng.)│  │  Claude…) │   │ (opt.)        │
 │ presentation │     │ WebRetriever    │  └───────────┘   └──────────────┘
 └──────────────┘     │ FilingsRetr. …  │
   consumers          └─────────────────┘
                        adapters live in the CONSUMER, not in mimir
```

**Why Mimir depends on nothing from any consumer:** it owns a *neutral* contract. A retriever adapter
maps its native output (e.g. `citations.Source`) into Mimir's `RetrievedItem`. That mapping is the
consumer's job and lives in the consumer's codebase. Consequence: **research_proj can consume Mimir
without `citations` ever being extracted** — research_proj already has `citations` locally and just
writes a thin adapter. Extracting `citations` into its own dist is deferred until a *second* project
wants *scholarly* retrieval specifically.

**Reuse decision (recorded 2026-08-01):** Mimir does **not** import research_proj's `docmodel` — that
would invert the dependency rule, and the vocabularies differ load-bearingly (`Verdict` 4-state vs
tri-state, `text_tier` abstract vs snippet, scholarly `Source.type`/APA locators, content-addressed
corpus ids vs per-report ids). What Mimir *ports* (copies and generalizes): the `DocModelBase`/
`VersionedModel` base, the `ClaimCheck` positive-verdict-requires-evidence validator pattern (Mimir's
is stricter: plus containment), `Bibliography._source_ids_unique` (→ referential integrity), the
`ProvenanceLedger` accumulator pattern, and — the biggest concrete reuse — `citations/merge.py`'s
dedupe helpers (`normalize_doi`, title-key, surname `author_overlap`, `candidate_key`, `same_work`).

---

## 3. The contract (Mimir's `docmodel`)

All types are pydantic v2 models, `extra="forbid"`, JSON round-trippable (a report must serialize to disk
and back — long agentic runs are checkpointable and resumable). Top-level `ResearchReport` carries a
`schema_version`.

```
ResearchScope
    topic: str
    sub_questions: list[str] = []        # optional seed; Mimir expands if empty
    recency_window: (year_min?, year_max?) | None
    retriever_hints: dict = {}           # opaque, per-retriever (e.g. jurisdictions, source types)
    depth: Literal["shallow","standard","deep"] = "standard"   # maps to loop/budget defaults

RetrievedItem                            # what a Retriever returns (raw, pre-dedupe)
    title: str
    url: str | None
    doi: str | None
    snippet: str | None                  # short text returned by search
    full_text: str | None                # if the retriever fetched it
    source_type: str                     # free-form label from the retriever ("journal","web","filing"…)
    published: date | None
    authors: list[str] = []              # typed, first-class — dedupe's same_work guard reads it
    provenance: str                      # which retriever/provider produced it
    extra: dict = {}                     # retriever-specific passthrough (never interpreted by core)

SourceRef                                # a deduped, promoted RetrievedItem with a stable id
    # report.sources contains screened SURVIVORS only — "promoted" means survived screening;
    # screened-out records live on in the provenance funnel counts, not in the report
    id: str                              # engine-assigned, stable within a report
    title, url, doi, source_type, published, authors: list[str] = []
    corroborating_retrievers: list[str] = []   # ≥2 ⇒ independently corroborated
    text_tier: Literal["full","snippet","none"]

Finding                                  # one atomic claim extracted from a source
    id: str
    text: str                            # the claim, in Mimir's words
    source_ref_id: str                   # MUST point to a real SourceRef
    evidence_quote: str | None           # verbatim passage backing the claim
    verification: Literal["verified","refuted","unverified"]
    confidence: Literal["high","medium","low"]   # LLM's own calibration, advisory
    sub_question_ids: list[str] = []     # which sub-questions this bears on

Coverage                                 # per sub-question rollup
    sub_question_id: str
    strength: Literal["strong","thin","absent"]
    supporting_finding_ids: list[str]
    # strength is LLM-judged but count-grounded (§5): `absent` is mechanical (zero findings),
    # and `strong` requires ≥ 1 verified finding when a Verifier is active — enforced by validator.

Contradiction                            # A disagrees with B, across sources
    finding_a_id: str
    finding_b_id: str
    note: str                            # LLM explanation of the tension
    # both findings retain their own evidence_quotes

RabbitHole                               # an out-of-scope adjacent thread worth a deeper dive
    question: str                        # the suggested follow-up topic, phrased as a research question
    rationale: str                       # why it's interesting / how it connects
    sparked_by_finding_ids: list[str]    # ≥1 required — grounded in what the run actually found
    sparked_by_source_ids: list[str] = []
    # distinct from unresolved_gaps: gaps are IN-scope but unanswered; rabbit holes are OUT-of-scope
    # and never pursued. A rabbit hole is a pre-seeded ResearchScope — feedable straight into compile().

FunnelStage / Provenance                 # PRISMA-style audit: identified → deduped → screened → resolved
    per stage: name, count_in, count_out, note

ResearchReport (VersionedModel)
    scope: ResearchScope
    sub_questions: list[SubQuestion]     # {id, text}
    sources: list[SourceRef]
    findings: list[Finding]
    coverage: list[Coverage]
    contradictions: list[Contradiction]
    rabbit_holes: list[RabbitHole] = []  # out-of-scope adjacents, generated by reflect (phase 3+)
    provenance: list[FunnelStage]
    verifier: str | None = None          # name of the Verifier port used (None ⇒ all findings unverified)
    iterations_run: int
    unresolved_gaps: list[str]           # sub-questions still thin/absent when the loop stopped
    narrative: Narrative | None          # optional top layer (see §7)
    generated_at: datetime
```

### Contract invariants (enforced in the schema, not just discouraged)
- A `Finding` with `verification == "verified"` **must** have a non-empty `evidence_quote` and a
  `source_ref_id` resolving to a real `SourceRef`. A model validator rejects a "verified" finding with no
  quote. **Fabricated findings are structurally impossible**, not merely unlikely — this is the citations
  rule applied to research claims, and it is the reason the report is trustworthy.
- An `evidence_quote` must be **real text from the cited source**, not an LLM-paraphrased "quote". At
  annotate time Mimir mechanically checks the quote is a (whitespace/case/unicode-normalized) substring
  of the source text it was extracted from (full text when fetched, else the snippet). A quote that
  fails containment is discarded — the finding survives as `unverified` with `evidence_quote=None` and
  can never become `verified`. Without this check an LLM could invent a plausible-sounding quote and the
  schema would happily stamp it verified; with it, the last fabrication hole is closed.
- Every `source_ref_id` / `finding_id` / `sub_question_id` reference resolves within the report
  (referential integrity validators, mirroring `Bibliography._source_ids_unique`).
- `unresolved_gaps` is a **required, honestly-populated** field. A research tool that hides its blind
  spots isn't mindblowing, it's dangerous. If the loop stopped with thin/absent coverage, that is on the
  report's face.

---

## 4. Ports (the seams to the outside world)

Everything project- or provider-specific is injected. Mimir ships **fakes** for all three so its entire
test suite runs with no network and no model.

```python
class Retriever(Protocol):            # ≥ 1 required
    name: str
    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]: ...
    def fetch_text(self, item: RetrievedItem) -> str | None: ...   # optional full-text pull

class LLMClient(Protocol):            # required
    # structured calls for: plan (topic→sub_questions+queries), annotate (text→findings),
    # reflect (coverage/contradictions→follow-up queries), and (opt) narrative.
    def complete_structured(self, prompt, schema) -> BaseModel: ...

class Verifier(Protocol):             # optional
    def verify(self, claim: str, source_text: str) -> Verdict:   # → verdict + evidence_quote
        ...
```

- **Retriever** — consumers supply adapters. `research_proj` wraps its local `citations` engine
  (`citations.Source → RetrievedItem`); `deal_sourcing` / `presentation` supply web/filings/news
  adapters. Multiple retrievers per run are fanned in parallel and reconciled by `dedupe`.
- **LLMClient** — the *only* place the model enters. The LLM **plans, annotates, and reflects**. It
  **never** retrieves and **never** decides a verification verdict. Provider-agnostic.
- **Verifier** — optional. Absent ⇒ every finding is `unverified` (still a useful report). Present ⇒
  each finding gets `verified` / `refuted`. A consumer's one-line filter "drop `refuted`, keep the rest"
  works precisely because the tri-state distinguishes *checked-and-failed* from *never-checked* — a plain
  bool would conflate them and force no-verifier consumers to discard everything. `verify()` is only
  ever called with **non-empty source text** — a source with `text_tier == "none"` has nothing to check
  against, so its findings stay `unverified` (engine rule, phase 2). Empty `source_text` is a contract
  violation, not a verdict.

### Events (`on_event`)

`compile()` takes an optional `on_event: Callable[[MimirEvent], None]`. Events are plain, immutable
data — the consumer decides what to do with them (the CLI prints progress, an orchestrator forwards
them into its own logging, a web backend streams them over SSE). v1 event types:

    IterationStarted(iteration)                SourcesRetrieved(total, new_this_iteration)
    CoverageMapped(per-sub-question strengths) GapDetected(sub_question_id)
    QuoteRejected(finding_text, reason)        LoopStopped(reason: coverage|budget|convergence|max_iterations)
    AnnotationFailed(source_id, reason)        NarrativeFailed(reason)

Annotate/narrative tolerate StructuredOutputError — failed sources are skipped and counted via
AnnotationFailed/NarrativeFailed; plan/reflect/map still propagate (ruling 2026-08-07).

Every event is emitted at a moment where partial report state is coherent, so they double as checkpoint
hooks for long runs — and later, as resumable-job progress in the hosted product.

---

## 5. `compile()` — the agentic loop (the centerpiece)

A linear pass is a nice pipeline. The **reflect → re-query loop** is what makes Mimir a research *agent*:
MAP does not merely *report* gaps, it *feeds them back* as new, targeted queries. Mimir notices
"sub-question 3 is thin / these two sources disagree / no verified finding here yet" and **goes back and
researches more**, until coverage is satisfactory or the budget is spent.

```
plan     (LLM)  topic → sub_questions + seed queries per sub_question
loop while unsatisfied coverage AND budget remaining:   # contradictions never drive re-query (see below)
    retrieve   fan queries across all injected retrievers (parallel)
    dedupe     merge across retrievers by doi > url > normalized-title;
               union corroborating_retrievers (≥2 ⇒ corroborated)
    screen     keep best-N per sub_question (PRISMA funnel stage recorded)
    annotate   (LLM, from retrieved/fetched text) → Findings + verbatim evidence quotes
    verify     (Verifier port, if present) → set each Finding.verification
    map        (LLM) Coverage per sub_question + Contradictions across sources; coverage is
               judged from deterministic inputs supplied by core (finding/verified counts,
               text tiers), so the loop's stop condition is count-grounded and testable
    reflect    (LLM) for thin/absent sub_questions ONLY, generate targeted follow-up
               queries  ── feeds next iteration ──┐
               # reflect ALSO classifies: in-scope follow-ups → re-query; out-of-scope but
               # interesting adjacents → recorded as RabbitHoles (grounded in findings/sources)
    guard      stop if: coverage all ≥ target, OR budget spent, OR no new       │
               sources gained this iteration (convergence), OR max_iterations ──┘
assemble   ResearchReport; honestly record unresolved_gaps and iterations_run
narrate    (LLM, optional) render Narrative FROM the structured findings (§7)
```

### Loop-control details
- **Budget** — a per-run guard on LLM tokens *and* retriever calls *and* iterations (mirrors
  `research_proj`'s budget guard). Exceeding it stops the loop cleanly and emits a partial-but-honest
  report; it never crashes.
- **Convergence stop** — if an iteration adds no new sources, the loop halts even if coverage is still
  thin (recorded as an `unresolved_gap`). Prevents infinite spin on genuinely un-findable topics.
- **`depth`** (`shallow`/`standard`/`deep`) sets default `max_iterations` + `best-N` + budget, so a
  consumer dials ambition without micromanaging.
- **Contradictions are reported, not resolved.** A contradiction across sources is usually genuine
  disagreement in the literature, not a coverage gap — more retrieval rarely settles it and chasing it
  burns budget. Contradictions therefore never trigger reflect/re-query; they are recorded, carried into
  the report, and surface in the narrative. Reflect re-queries *only* for thin/absent coverage.
- **Coverage strength is count-grounded.** Core computes per-sub-question finding/verified counts and
  hands them to the map step; `absent` ⇔ zero supporting findings (mechanical, not LLM-judged), and a
  sub-question cannot be `strong` without ≥ 1 verified finding when a Verifier is active (validated
  against `report.verifier`). This keeps the loop's termination condition deterministic — and makes the
  §10 loop tests assertable without trusting LLM calibration.
- The loop is designed into the contract from day one but **built in phase 3** (see §9). Phases 1–2 run
  the body exactly once (linear pass); phase 3 wraps it in the `while` + `reflect` + `guard`. The report
  shape (`iterations_run`, `unresolved_gaps`) already anticipates the loop, so no schema churn later.

---

## 6. Invariants (non-negotiable)

Carried over deliberately from `research_proj`'s hard-won discipline, because they are the whole reason
the output is trustworthy:

1. **Verifiable findings.** A `verified` finding must trace to a real source + verbatim `evidence_quote`.
   No quote ⇒ cannot be `verified`. Enforced in the schema. The quote is additionally
   **containment-checked against the actual source text** — a quote the source never said is discarded.
2. **LLM out of retrieval and verification.** The model plans, annotates, and reflects. It never invents
   a source and never assigns a verdict. Retrieval and verification are ports with real implementations.
3. **Honest gaps.** The report states what it could not answer. `unresolved_gaps` is required and
   truthful.
4. **Provenance.** A PRISMA-style funnel records identified → deduped → screened → resolved, so the whole
   research process is auditable, not a black box.

---

## 7. Outputs: one engine, many front doors

Mimir works **standalone** (a human runs `mimir "topic"` and reads a briefing) and **as a chain
component** (an orchestrator calls `compile()` and consumes structured findings). This is achieved with
layers, not modes: there is no `standalone`/`chain` switch in the engine. `compile()` is identical for
both — pure, silent, side-effect-free — and standalone concerns live in thin, separately-importable
layers on top. **Mimir-the-engine has no idea whether it's standalone or embedded; that knowledge lives
exclusively at entry points.**

### The structured report (the primary output)

`compile()` returns the `ResearchReport` and nothing else. This is chain-native by construction: no
printing, no file writes, no narrative unless requested, everything injected, JSON round-trippable for
checkpointing. Pipeline consumers (research_proj) read `findings` / `sources` / `coverage` and ignore
everything else.

### The optional narrative layer

For a *standalone* deliverable, structured data alone can under-sell the work; for a *pipeline* consumer,
pre-written prose competes with the consumer's own writer (double-synthesis / telephone game). Resolution:
the narrative is an **opt-in top layer, rendered from the structured findings** (`narrative=True`):

```
Narrative
    executive_summary: str        # rendered FROM findings; every sentence backed by finding_ids
    per_theme_synthesis: list[...]
    finding_ids_cited: list[str]  # traceability — narrative claims map back to findings
```

- A standalone-report user (or `presentation_agent`) renders the narrative → a briefing doc.
- The `research_proj` paper writer **ignores** the narrative and consumes the structured findings, doing
  its own prose synthesis — no competition, no telephone game.
- The narrative is generated by the same `LLMClient` port, as the final step, and (like everything else)
  must cite `finding_ids` — narrative prose is not allowed to introduce claims absent from the findings.

### The reference Markdown renderer

`mimir.render.markdown(report) -> str` — a **deterministic, LLM-free projection** of the report: scope,
coverage table, findings grouped by sub-question (with verification status, evidence quotes, and source
links), contradictions, unresolved gaps, the provenance funnel, and the source list; the narrative's
executive summary sits at the top when present. It introduces no prose of its own. Chain consumers never
import it; it doubles as the golden-file fixture for report tests.

### Future projection: the report graph

A `ResearchReport` is already a latent graph — referential integrity means every edge exists in the
schema: `Finding → SourceRef` (grounds-in, with quote), `Finding → SubQuestion` (bears-on),
`Finding ↔ Finding` (contradicts), `SourceRef ↔ SourceRef` (corroborates). A graph projection is
therefore deterministic and LLM-free, exactly like the Markdown renderer, and lives outside the engine.
v1: structural edges only. Later: LLM-extracted entity/theme nodes for richer linking across a report —
or across many reports (the hosted product's knowledge layer). Kept out of core so the engine stays pure.

### Entry-point defaults

The same engine, different defaults per front door:

| concern  | library default (chain)         | CLI default (standalone)             |
|----------|---------------------------------|--------------------------------------|
| narrative | off — consumer writes its own  | on — humans want the exec summary    |
| output   | return object only              | writes `report.json` + `report.md`   |
| progress | silent (`on_event=None`)        | live progress via `on_event` → stderr |

### The hosted product (a future front door)

A paid website/API is a third front door: a separate service that imports `mimir`, supplies its own
retrievers (the phase-4 web retriever becomes the product's default retrieval), adds auth / billing /
job queues, and streams `on_event` to the browser. **None of that enters this repo.** What the engine
owes that future door — JSON checkpoints, event streaming, honest partial reports on budget-stop — is
already in the contract.

---

## 8. Consumer story

### research_proj (paper pipeline)
- Write `CitationsRetriever(Retriever)`: calls the local `citations` engine, maps `Source → RetrievedItem`
  (dois/urls/text_tier carry over). Inject `citations.verify_claim` as the `Verifier`.
- The orchestrator `research` node shrinks to: build adapter → `mimir.compile(topic, retrievers=[...],
  verifier=...)` → map `ResearchReport.findings/sources` into today's `SourceBrief[]`.
- The post-draft `verify` node is **unchanged** — verifying a *written draft's* claims can't move into
  research (the draft doesn't exist at research time). Mimir's verifier checks *findings*; the
  orchestrator's verify node checks *drafted prose*. Two different jobs, both keep citations' verifier.
- This is a **separate, small spec** authored later, back in research_proj — not part of the Mimir build.

### deal_sourcing_agent / presentation_agent
- Supply their own retrievers (web / filings / news). Likely no verifier initially ⇒ `unverified`
  reports, still useful. Consume `findings` + optionally render the `narrative`.

---

## 9. Build order (deliberately sequential; each phase shippable)

No time pressure — build slowly, each phase leaves the repo green and usable.

1. **Contract + ports + fakes.** All docmodel types with validators; `Retriever`/`LLMClient`/`Verifier`
   Protocols; fake implementations. Pure, fully unit-tested, no network/model.
2. **Linear pass.** `plan → retrieve → dedupe → screen → annotate → verify → map`, run **once**. First
   real `ResearchReport`s (against fakes, then a real LLM in a manual dry run).
3. **Agentic loop.** Wrap the body in `while` + `reflect` + `guard`; add the `Budget`. `iterations_run` /
   `unresolved_gaps` populated. This is the mindblowing phase.
4. **CLI + a real web retriever adapter.** `mimir "<topic>"` → writes `report.json` + `report.md`
   (narrative on by default, live progress via `on_event`; §7). The web retriever doubles as the future
   hosted product's default retrieval, so build it as a product asset, not a demo. Proves the engine
   end-to-end *outside* research_proj, on the open web.
5. **research_proj consumer wiring** (separate spec, back in research_proj). Adapter + node shrink + map
   to `SourceBrief`. research_proj gets the richer engine; nothing else in its pipeline changes.
6. **[deferred] Extract `citations` (+ its `docmodel` slice)** into an installable dist — only when a
   second project wants scholarly retrieval. Not on the critical path.
7. **[future] Hosted product** — website + paid API as a separate consumer layer (§7). Nothing lands in
   this repo; listed here so phases 1–4 keep the door open (events, checkpoints, honest partials, a
   product-grade web retriever).
8. **[deferred] Graph projection** — render the report as a link graph (§7); structural edges first,
   entity/theme nodes later. A consumer-side layer (likely the website's), not engine work — but the
   phase-1 contract's referential integrity is what makes it trivial, so don't weaken it.

---

## 10. Testing discipline (inherited from research_proj)

- No test touches the network or a provider SDK. Retrievers use recorded fixtures; the LLM is a
  hand-rolled fake with scripted structured outputs; the verifier is a fake.
- The whole agentic loop is tested deterministically on fakes — assert iteration count, gap-driven
  re-query, convergence stop, budget stop, and referential integrity of the emitted report.
- Golden-file tests for `ResearchReport` JSON round-trip.

---

## 11. Open questions deferred to the plan (not blockers)

- Exact `SearchFilters` shape (year range + free-form `retriever_hints` passthrough is the v1 sketch).
- Dedupe title-normalization threshold + author-overlap guard (port research_proj's DEF-3/DEF-44 logic).
- Narrative rendering prompt (phase 4+); keep it strictly finding-cited.
- Whether `SourceRef` gets a strength-of-evidence tier (research_proj DEF-75 analog) — likely v1.1.
- The distribution channel (private index vs. git-installable) for consumers to depend on `mimir`.
