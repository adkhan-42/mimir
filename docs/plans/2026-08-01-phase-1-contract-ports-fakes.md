# Phase 1 Brief — Contract + Ports + Fakes

- **Status:** ready for implementation. Manager: k3. Implementer: works from this brief; design calls
  are already made — anything not pinned here that feels like a design decision, stop and ask.
- **Source of truth:** `docs/specs/2026-08-01-mimir-design.md` (commit `ed38df6`+). Read §1–§4, §6, §10
  before writing code. This brief pins everything the spec deliberately left loose.
- **Phase goal (spec §9.1):** all docmodel types with validators; `Retriever`/`LLMClient`/`Verifier`
  Protocols; fakes for all three. Pure, fully unit-tested, no network, no model, no pipeline logic.

---

## 1. Hard rules (from spec §6/§10 — violations are build-stoppers)

1. No test touches the network or a provider SDK. No imports beyond `pydantic` + stdlib in `src/mimir`.
2. TDD: write the test list (§6 below) first, then implement to green.
3. The LLM port is the only place a model could ever enter — phase 1 ships no engine code at all, so
   this phase's job is making the *contract* enforce the invariants.
4. Do **not** build: `compile()`, dedupe/merge logic, any pipeline step, the CLI, the Markdown
   renderer, narrative generation. Phases 2–4.
5. Mimir imports nothing consumer-specific. Do not add `docmodel`/`citations` as dependencies — the
   reuse decision is *port patterns, not import packages* (spec §2, reuse decision).

## 2. Scaffold (fixed — match research_proj conventions, but a single standalone package)

- `pyproject.toml`: name `mimir`, `requires-python = ">=3.12"`, `dependencies = ["pydantic>=2.7"]`,
  hatchling build backend, src layout. Dev deps: `pytest>=8.0`, `ruff`.
- Layout:

```
pyproject.toml
src/mimir/
    __init__.py          # re-exports the public contract (see §5)
    base.py
    scope.py
    items.py
    findings.py
    report.py
    events.py
    ports.py
    text.py              # quote-normalization helper (§4)
    fakes/
        __init__.py
        retriever.py
        llm.py
        verifier.py
tests/
    conftest.py          # shared fixtures + make_valid_report() factory
    test_scope.py
    test_items.py
    test_findings.py
    test_report.py
    test_events.py
    test_ports.py
    test_fakes.py
    test_text.py
    test_golden_roundtrip.py
    golden/report_v1.json
```

## 3. Types — exact pins (spec §3/§4, looseness resolved)

All models: pydantic v2, `extra="forbid"`, `validate_assignment=True` via `base.py` (ported from
research_proj `docmodel/base.py` — 10 lines, copy the pattern, not the file):

```python
SCHEMA_VERSION = "0.1.0"
class DocModelBase(BaseModel):  model_config = ConfigDict(extra="forbid", validate_assignment=True)
class VersionedModel(DocModelBase):  schema_version: str = SCHEMA_VERSION
```

### `scope.py`
- `RecencyWindow(DocModelBase)`: `year_min: int | None`, `year_max: int | None`; validator:
  both set ⇒ `year_min <= year_max`.
- `ResearchScope(DocModelBase)`: `topic: str` (min_length 1, stripped), `sub_questions: list[str] = []`,
  `recency_window: RecencyWindow | None = None`, `retriever_hints: dict = {}`,
  `depth: Literal["shallow","standard","deep"] = "standard"`.
- `SearchFilters(DocModelBase)` — **pinned now** (spec §11 deferred it; the port needs it):
  `year_min: int | None = None`, `year_max: int | None = None`,
  `limit: int = Field(default=10, ge=1, le=50)`, `hints: dict = {}` (opaque per-retriever passthrough,
  populated from `ResearchScope.retriever_hints`; core never interprets). Same year-order validator.

### `items.py`
- `RetrievedItem(DocModelBase)`: `title: str` (min 1), `url: str | None`, `doi: str | None`,
  `snippet: str | None`, `full_text: str | None`, `source_type: str` (free-form, min 1),
  `published: date | None`, `authors: list[str] = []` (first-class — core's dedupe reads it),
  `provenance: str` (min 1 — which retriever produced it),
  `extra: dict = {}` (never interpreted by core).
- `SourceRef(DocModelBase)`: `id: str` (min 1), `title` (min 1), `url`, `doi`, `source_type`,
  `published`, `authors: list[str] = []`, `corroborating_retrievers: list[str] = []`,
  `text_tier: Literal["full","snippet","none"]`.

### `findings.py`
- `SubQuestion(DocModelBase)`: `id: str` (min 1), `text: str` (min 1).
- `Verification = Literal["verified","refuted","unverified"]` (type alias, not a model).
- `Finding(DocModelBase)`: `id`, `text` (min 1), `source_ref_id: str`, `evidence_quote: str | None`,
  `verification: Verification`, `confidence: Literal["high","medium","low"]`,
  `sub_question_ids: list[str] = []`.
  - Model validator (port of `ClaimCheck._positive_verdicts_require_evidence`, stricter):
    `verification == "verified"` ⇒ `evidence_quote` non-empty **and** `sub_question_ids` non-empty
    (a verified finding must bear on at least one question — keeps coverage honest). `refuted` requires
    an `evidence_quote` too (you can't refute without showing what you checked).
- `Coverage(DocModelBase)`: `sub_question_id`, `strength: Literal["strong","thin","absent"]`,
  `supporting_finding_ids: list[str]`.
  - Model validator: `strength == "absent"` ⇔ `supporting_finding_ids` empty (both directions).
    (`strong` ⇒ ≥1 verified finding is a *report-level* rule — needs `report.verifier`; see report.py.)
- `Contradiction(DocModelBase)`: `finding_a_id`, `finding_b_id`, `note: str` (min 1); validator: a ≠ b.
- `RabbitHole(DocModelBase)`: `question: str` (min 1), `rationale: str` (min 1),
  `sparked_by_finding_ids: list[str]` (min 1 — grounded like everything else),
  `sparked_by_source_ids: list[str] = []`. (Generation is phase 3; the type ships now so the report
  schema doesn't churn.)
- `ThemeSynthesis(DocModelBase)`: `theme: str` (min 1), `text: str` (min 1),
  `finding_ids: list[str]` (min 1).
- `Narrative(DocModelBase)`: `executive_summary: str` (min 1),
  `per_theme_synthesis: list[ThemeSynthesis] = []`, `finding_ids_cited: list[str]` (min 1 —
  a narrative that cites nothing is invalid).

### `report.py`
- `FunnelStage(DocModelBase)`: `name: str` (min 1), `count_in: int` (ge 0), `count_out: int` (ge 0),
  `note: str | None = None`; validator: `count_out <= count_in`.
- `ResearchReport(VersionedModel)`: all fields per spec §3, **plus** `verifier: str | None = None`
  and pinned: `unresolved_gaps: list[str]` contains **sub-question ids** (not free text).
- Report-level validators (port of `Bibliography._source_ids_unique`, extended — one validator each,
  named `_sources_unique`, etc.):
  1. `sources.id`, `findings.id`, `sub_questions.id` each unique.
  2. Every `finding.source_ref_id` resolves in `sources`; every `finding.sub_question_ids` entry
     resolves in `sub_questions`.
  3. Every `coverage.sub_question_id` resolves; every `coverage.supporting_finding_ids` entry resolves.
  4. Every contradiction's finding ids resolve.
  5. Every `narrative.finding_ids_cited` entry and every `ThemeSynthesis.finding_ids` entry resolves.
  5b. Every rabbit hole's `sparked_by_finding_ids` / `sparked_by_source_ids` entries resolve.
  6. Every `unresolved_gaps` entry resolves to a sub-question id.
  7. **Verifier consistency:** `verifier is None` ⇒ no finding may be `verified` or `refuted`
     (nothing was checked). `verifier` set ⇒ report *may* contain all three states.
  8. **Count-grounded strong coverage:** `verifier` set ⇒ a `Coverage` with `strength == "strong"` must
     have ≥1 `verified` finding among its `supporting_finding_ids`. (No rule when `verifier is None` —
     unverified-only reports can't satisfy it.)
  9. `iterations_run: int = Field(ge=1)`.

### `events.py`
Frozen pydantic models (`model_config = ConfigDict(frozen=True)`), plus a union alias:

```python
class IterationStarted(DocModelBase):  iteration: int
class SourcesRetrieved(DocModelBase):  total: int; new_this_iteration: int
class CoverageMapped(DocModelBase):    strengths: dict[str, str]   # sub_question_id -> strength
class GapDetected(DocModelBase):       sub_question_id: str
class QuoteRejected(DocModelBase):     finding_text: str; reason: str
class LoopStopped(DocModelBase):       reason: Literal["coverage","budget","convergence","max_iterations"]
MimirEvent = IterationStarted | SourcesRetrieved | CoverageMapped | GapDetected | QuoteRejected | LoopStopped
```

### `ports.py`
Three Protocols (structural, `typing.Protocol`) — signatures pinned:

```python
class Retriever(Protocol):
    name: str
    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]: ...
    def fetch_text(self, item: RetrievedItem) -> str | None: ...   # None = no full text available

class LLMClient(Protocol):
    def complete_structured[T](self, prompt: str, schema: type[T]) -> T: ...  # T: DocModelBase

class Verifier(Protocol):
    name: str
    def verify(self, claim: str, source_text: str) -> VerdictModel: ...
```

- `VerdictModel(DocModelBase)`: `verdict: Literal["verified","refuted"]` (the verifier only decides
  checked outcomes; "never checked" is expressed by *absence* of a verifier, never returned),
  `evidence_quote: str` (min 1 — required for both verdicts, mirroring the Finding rule).
- `on_event` type alias: `OnEvent = Callable[[MimirEvent], None]`. (The `compile()` signature itself
  is phase 2 — this phase only exports the alias.)

### `text.py`
- `normalize_text(s: str) -> str` — NFKC, case-folded, all whitespace runs collapsed to single spaces.
- `quote_contained(quote: str, source_text: str) -> bool` — `normalize_text(quote) in
  normalize_text(source_text)`. This is the annotate-time containment check (spec §3); the *engine*
  calls it in phase 2, this phase ships + tests the helper.

## 4. Fakes (`src/mimir/fakes/`) — deterministic, no network, importable by consumers' tests too

- `FakeRetriever(name, responses: dict[str, list[RetrievedItem]], texts: dict[str, str] = {})`:
  `search()` returns scripted items for the exact query (unknown query ⇒ `[]`), records every
  `(query, filters)` call in `.calls`; `fetch_text()` looks up `texts[item.title]`, default `None`.
- `FakeLLM(scripted: dict[type, list[DocModelBase]])`: `complete_structured(prompt, schema)` pops the
  next scripted instance for that schema type; validates it's an instance of `schema`; **raises
  `AssertionError` on empty queue or unknown schema** (a fake that improvises defeats determinism).
  Records `(prompt, schema)` calls for assertions.
- `FakeVerifier(verdicts: dict[str, VerdictModel] = {}, name="fake-verifier")`: `verify()` returns the
  scripted verdict for the claim text; default = `verified` with `evidence_quote` set to the first
  200 chars of `source_text` (deterministic, always containment-valid). **Raises `ValueError` when
  `source_text` is empty or normalizes (§3 `text.py`) to empty** — verifying a claim against no text is
  a contract violation (§8), and the fake fails loudly rather than improvising.

## 5. Public API (`src/mimir/__init__.py`)

Re-export every contract type, the three Protocols, `OnEvent`, `MimirEvent` + event models, the three
fakes, `normalize_text`/`quote_contained`, `SCHEMA_VERSION`. No engine symbols — there is no engine yet.

## 6. Test list (write these first — every one, no substitutions)

**Scope/items/findings (pure schema):**
1. `extra="forbid"` rejects unknown fields on every model (parametrized over all types).
2. `RecencyWindow`/`SearchFilters`: `year_min > year_max` raises.
3. `Finding`: `verified` without quote raises; `verified` without `sub_question_ids` raises; `refuted`
   without quote raises; `unverified` without quote is fine.
4. `Coverage`: `absent` with supporting ids raises; `thin`/`strong` with empty ids raises.
5. `Contradiction` with a == b raises. `FunnelStage` with count_out > count_in raises.
6. `Narrative` with empty `finding_ids_cited` raises.

**Report referential integrity (use `make_valid_report()` factory in conftest, then break one thing
per test):**
7. Valid report passes (the factory output — this is also the golden-file source).
8. Duplicate source ids / finding ids / sub-question ids each raise.
9. Dangling `source_ref_id`, dangling `finding.sub_question_ids` entry, dangling coverage refs,
   dangling contradiction refs, dangling narrative refs, dangling `unresolved_gaps` entry — each raises.
   Also: a rabbit hole with a dangling `sparked_by` id raises; `sparked_by_finding_ids` empty raises.
10. `verifier=None` report containing a `verified` finding raises.
11. `verifier` set + `strong` coverage whose supporting findings are all unverified raises; same with
    one verified finding passes.

**Events/ports/fakes/text:**
12. Event models are frozen (assignment raises) and JSON-serializable.
13. Structural typing: each fake satisfies its Protocol without inheriting it (`isinstance` via
    `runtime_checkable`, or just call the methods through a port-typed parameter).
14. `FakeLLM` raises on unscripted schema and on exhausted queue; returns scripted instances in order.
15. `FakeRetriever` returns `[]` for unknown queries and records calls.
16. `quote_contained`: exact quote, quote with different casing/whitespace/unicode (e.g. curly quotes
    vs straight — pin behavior via NFKC), quote absent from text, empty quote **and whitespace-only
    quote both return `False`** — the gate fails closed: an empty quote is never valid evidence (§8).
16b. `FakeVerifier.verify` raises `ValueError` on empty and on whitespace-only `source_text` (default
    path); scripted verdicts are returned exactly as scripted regardless.

**Golden round-trip:**
17. `make_valid_report()` → `model_dump_json()` → `ResearchReport.model_validate_json()` → equal to
    original; the JSON string matches `tests/golden/report_v1.json` byte-for-byte (regenerate via a
    `GOLDEN_OVERWRITE=1` env flag, never by hand-editing).

## 7. Acceptance criteria

- `uv run pytest` green; `ruff check` clean; no dependency beyond pydantic in `src/mimir`.
- Every validator above has at least one negative test.
- `import mimir` exposes exactly the §5 surface.
- The golden file exists and round-trips.

## 8. Pinned answers to questions the implementer would otherwise have to guess

- `unresolved_gaps` = sub-question **ids**, not prose. (The Markdown renderer will resolve them to text.)
- `Narrative.per_theme_synthesis` = `list[ThemeSynthesis]` with per-theme `finding_ids`.
- `SearchFilters` = year_min/year_max/limit/hints (§3). No `peer_reviewed_only` — that's scholarly,
  belongs in `hints`.
- The verifier never returns "unverified" — it returns checked verdicts only; "not checked" is the
  *absence* of a verifier.
- The Verifier is only ever called with **non-empty source text**. Empty/whitespace `source_text` is a
  contract violation (fakes raise `ValueError`); findings on text-less (`text_tier="none"`) sources stay
  `unverified` — that's an engine rule for phase 2, not something the port papers over.
- `quote_contained` **fails closed on empty quotes**: an empty or whitespace-normalizing-to-empty
  `quote` returns `False`, even though pure substring semantics would say `"" in text` is `True`. The
  function's only consumer is the annotate-time evidence gate, where an empty quote is never valid
  evidence; the gate must not wave through the one input that should always fail.
- Events are frozen pydantic models, not dataclasses — one schema system everywhere.
- Dedupe helpers from `citations/merge.py` are **phase 2** — do not port them now.
