# Phase 4 Brief — CLI + Real Web Retriever (Tavily) + Markdown renderer + provider-agnostic LLM

- **Status:** ready for implementation. Manager: k3. Same working agreement as phases 1–3 (spec is
  source of truth, this brief pins looseness, stop-and-ask, **no network in the test suite**, TDD).
- **Prerequisite:** phase 3 merged at `101eb12`. The agentic loop works end-to-end on fakes.
- **Phase goal (spec §9.4):** `mimir "<topic>"` → writes `report.json` + `report.md` (narrative on by
  default, live progress via `on_event`; §7), powered by a real web retriever adapter built as a
  product asset. Proves the engine end-to-end on the open web, outside research_proj.

---

## 1. Layout (all additive — engine, ports, and phases 1–3 untouched)

```
src/mimir/
    render/__init__.py          # re-exports markdown()
    render/markdown.py          # deterministic renderer — CORE, stdlib only (spec §7)
    adapters/__init__.py        # empty — no eager imports (see §6 import guard)
    adapters/tavily.py          # TavilyRetriever(Retriever)        [cli extra]
    adapters/pydantic_ai_llm.py # PydanticAILLM(LLMClient)          [cli extra]
    cli.py                      # argparse entry point              [cli extra]
scripts/smoke_live.py           # manual live end-to-end run — NOT collected by pytest
```

`mimir/__init__.py` is **unchanged**. The renderer is reached as `from mimir.render import markdown`
(callable `markdown(report) -> str`, per spec §7). Adapters and CLI are imported explicitly; nothing
in core imports them.

### pyproject.toml

```toml
[project.optional-dependencies]
cli = ["httpx>=0.27", "trafilatura>=1.12", "pydantic-ai>=1.0"]

[project.scripts]
mimir = "mimir.cli:main"
```

Core `dependencies` stays `["pydantic>=2.7"]`. No Tavily SDK — the search call is a thin httpx POST.
Dev/test group gains nothing: all new tests run on fixtures, `httpx.MockTransport`, and
pydantic-ai's `TestModel`/`FunctionModel` — but the dev group needs the cli extra installed to run
them (`uv sync --extra cli`).

## 2. Markdown renderer (`render/markdown.py`)

- **Deterministic, LLM-free, stdlib-only.** Introduces no prose of its own (spec §7). Pure function
  of the report: same report ⇒ byte-identical output. Doubles as the golden fixture for report
  projections.
- Section order (pinned):
  1. `# ` title from `scope.topic`; a metadata line: `generated_at` (ISO), depth, iterations,
     verifier (or "none").
  2. `## Summary` — `narrative.executive_summary` when present; section omitted entirely when
     `narrative is None`. Per-theme synthesis renders as `### <theme>` subsections.
  3. `## Coverage` — table: sub-question id | question | strength | # supporting findings.
  4. `## Findings` — grouped by sub-question (report order); each finding: text, then a line with
     verification + confidence, then the `evidence_quote` as a blockquote when present, then a
     source link `[src_NNN](url)` (bare `src_NNN` when url is None).
  5. `## Contradictions` — pairs of finding ids + note; omitted when empty.
  6. `## Unresolved gaps` — bullet list of sub-question texts; omitted when empty.
  7. `## Rabbit holes` — question + rationale; omitted when empty.
  8. `## Provenance` — funnel table: stage | in | out | note.
  9. `## Sources` — numbered list: id, linked title, authors (comma-joined when present), published
     date when present, text tier, corroborating retrievers.
- Findings referencing a sub-question render under it; findings with no `sub_question_ids` render
  under an `### Ungrouped` heading. Every finding renders exactly once.
- Markdown escaping: none beyond prefixing — content is emitted verbatim (a research briefing, not
  untrusted HTML; do not invent an escaping layer).

## 3. TavilyRetriever (`adapters/tavily.py`)

```python
class TavilyRetriever:
    name = "tavily"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.Client | None = None,   # injectable — tests pass MockTransport
        search_depth: str = "basic",
        max_text_chars: int = 20_000,
    ) -> None: ...

    def search(self, query: str, filters: SearchFilters) -> list[RetrievedItem]: ...
    def fetch_text(self, item: RetrievedItem) -> str | None: ...
```

- **search:** POST `https://api.tavily.com/search`, header `Authorization: Bearer <api_key>`,
  JSON body `{query, search_depth, max_results: filters.limit, ...}`. `filters.year_min/year_max`
  map to `start_date: "YYYY-01-01"` / `end_date: "YYYY-12-31"` (omitted when None). `filters.hints`
  is a passthrough merged into the body (documented keys win over derived values — consumer
  override hatch, spec §11 sketch).
- **Response → RetrievedItem** (per `results[]` entry): `title`, `url`, `snippet=content`,
  `full_text=None` (fetched lazily by the engine via `fetch_text`), `doi=None`,
  `source_type="web"`, `authors=[]`, `provenance="tavily"`, `published` parsed from the result's
  published-date field when present and parseable, else `None` (exact field name verified against
  the live API at implementation; parser must tolerate it missing).
- **fetch_text:** GET `item.url` with the same client (20s timeout, a plain `mimir/<version>` UA),
  extract with `trafilatura.extract(...)` using library defaults. Returns `None` when: url is None,
  content-type is not HTML (e.g. PDF), extraction returns None/blank. Truncate at `max_text_chars`
  (head) so annotate prompts can't be blown up by a huge page.
- **Errors raise.** Non-2xx, timeouts, connection errors, and malformed JSON all propagate — the
  engine already treats retriever/fetch exceptions fail-soft per call (phase-2 rule). No retries,
  no backoff, no rate-limit handling in v1 (Tavily 429 surfaces as a failed call; the loop moves on
  and the report stays honest).

## 4. PydanticAILLM (`adapters/pydantic_ai_llm.py`)

```python
class PydanticAILLM:
    def __init__(self, model: str | None = None) -> None: ...
    # model string e.g. "anthropic:claude-sonnet-4-5", "openai:gpt-5";
    # falls back to $MIMIR_MODEL; neither ⇒ ValueError at construction.

    def complete_structured[T: DocModelBase](self, prompt: str, schema: type[T]) -> T: ...
```

- One `pydantic_ai.Agent(self._model, output_type=schema)` per call, `run_sync(prompt).output`
  returned. (Cheap Agents; caching per-schema is a later optimization, not v1.)
- Provider auth is pydantic-ai's own env-var chain (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, …) —
  Mimir never touches provider keys.
- **Errors propagate** (LLM exceptions always propagate — phase-1 rule, unchanged).
  (ruling 2026-08-07: annotate + narrative tolerate StructuredOutputError —
  skip-and-count with events; plan/reflect/map still propagate)

## 5. CLI (`cli.py`, stdlib argparse)

```
mimir "<topic>" [--depth {shallow,standard,deep}]  # default: standard
                [--model STR]                      # default: $MIMIR_MODEL
                [--out DIR]                        # default: cwd
                [--no-narrative]                   # narrative on by default (spec §7 CLI defaults)
                [--verbose]                        # include QuoteRejected progress lines
```

- `main(argv: list[str] | None = None, *, retrievers=None, llm=None) -> int` — the optional
  overrides are the **test seam**: tests inject fakes; production builds `TavilyRetriever` +
  `PydanticAILLM` from env/flags.
- Config: `TAVILY_API_KEY` required (unless retrievers injected); model from `--model` or
  `$MIMIR_MODEL`. Missing config ⇒ clean stderr message, exit code **2**, no traceback.
- Run: `compile(scope, retrievers=[...], llm=..., narrative=not args.no_narrative,
  on_event=progress)`. **No verifier in v1 CLI** (`verifier=None`) — reports are honestly
  `unverified`; a real verifier is a future front-door concern.
- Progress → stderr: `IterationStarted` → `── iteration N`; `SourcesRetrieved` →
  `retrieved X new (Y total)`; `CoverageMapped` → one line, `sq: strength` pairs; `GapDetected` →
  `gap: sq_NNN`; `LoopStopped` → `stopped: <reason>`; `QuoteRejected` → only with `--verbose`.
- Output: `<out>/report.json` (`report.model_dump_json(indent=2)`) and `<out>/report.md`
  (`render.markdown(report)`); prints both paths to stdout on success. Engine exceptions propagate
  (exit 1, traceback) — research failures are not papered over.
  (ruling 2026-08-07: annotate + narrative tolerate StructuredOutputError —
  skip-and-count with events; plan/reflect/map still propagate)

## 6. Import guard (core stays clean)

`import mimir` must not import `httpx`, `trafilatura`, or `pydantic_ai` — chain consumers
(research_proj) install core only. Enforced by layout (no eager imports in `adapters/__init__.py`,
`mimir/__init__.py` untouched) and pinned by test 17.

## 7. Test list (write first — all deterministic, no network)

**Renderer**
1. **Golden:** `ResearchReport.model_validate_json(tests/golden/report_phase3.json)` → render ⇒
   `tests/golden/report_phase4.md` (GOLDEN_OVERWRITE=1 pattern as before).
2. `narrative=None` report ⇒ no Summary section, output still valid.
3. Honest-empty report (zero findings, gaps present) renders without crashing.

**TavilyRetriever (httpx.MockTransport)**
4. Fixture response JSON ⇒ correct `RetrievedItem` mapping (incl. missing/parseable published date).
5. `filters` mapping: limit, year range → start/end date, hints passthrough into request body.
6. Non-2xx / timeout / malformed JSON ⇒ raises (engine fail-soft relies on this).
7. Empty `results` ⇒ `[]`.
8. `fetch_text`: HTML fixture ⇒ extracted text; blank extraction ⇒ `None`; non-HTML content-type ⇒
   `None`; >`max_text_chars` page ⇒ truncated.
9. `isinstance(TavilyRetriever(...), Retriever)` — runtime-checkable protocol conformance.

**PydanticAILLM (pydantic-ai `TestModel`/`FunctionModel` — no network)**
10. `complete_structured` returns a validated schema instance from a scripted model.
11. Model resolution: ctor arg beats `$MIMIR_MODEL`; neither ⇒ `ValueError`.
12. Model errors propagate out of `complete_structured`.
    (ruling 2026-08-07: annotate + narrative tolerate StructuredOutputError —
    skip-and-count with events; plan/reflect/map still propagate)

**CLI (fakes injected via the test seam, `tmp_path`)**
13. Happy path: writes `report.json` + `report.md`; narrative on by default; `--no-narrative` ⇒
    `report.json` has `narrative: null`.
14. Progress lines hit stderr in order (capsys); `--verbose` adds QuoteRejected lines.
15. Missing `TAVILY_API_KEY` / model ⇒ exit 2, clean message, no files written.
16. Round-trip: written `report.json` passes `ResearchReport.model_validate_json`.

**Guards**
17. `import mimir` leaves `httpx` / `trafilatura` / `pydantic_ai` / `mimir.adapters` out of
    `sys.modules`.
18. Phases 1–3 test suites run **untouched and green** — no fixture edits permitted this phase.

## 8. Acceptance criteria

- `uv run pytest` green (phases 1–3 untouched), `uv run ruff check` clean.
- Core deps unchanged (`pydantic` only); everything new behind the `cli` extra.
- `mimir "<topic>"` runs live end-to-end (manual verification with real keys via
  `scripts/smoke_live.py`; result eyeballed, not committed).
- README gains a short CLI usage section (install `--extra cli`, env vars, example).

## 9. Pinned answers

- Search provider: **Tavily** (thin httpx POST, no SDK).
- Full text: **httpx + trafilatura**, local extraction, `None` on failure, 20k-char cap.
- LLM: **provider-agnostic via pydantic-ai**; model string from `--model` / `$MIMIR_MODEL`; provider
  keys stay in pydantic-ai's env chain.
- CLI: **stdlib argparse**; narrative on by default; progress to stderr; `report.json` + `report.md`.
- Packaging: **single `cli` optional extra**; core stays pydantic-only; `mimir/__init__.py`
  unchanged.
- No verifier, no retries, no rate-limit handling in v1 — the engine's fail-soft rules carry the
  run, and the report stays honest about what it couldn't get.
- The spec's "narrative rendering prompt (phase 4+)" deferral (§11) is already discharged — the
  narrative layer and its prompt landed in phase 3; phase 4 only defaults it on at the CLI.
