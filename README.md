# Mimir

**A provider-agnostic research engine for Python.** Give it a topic; it plans the research,
searches across the retrievers you plug in, extracts atomic findings backed by verbatim evidence,
chases coverage gaps and contradictions in an agentic loop, and compiles a structured, honest
**research report** — including what it *couldn't* find.

Named for the Norse keeper of knowledge.

```bash
mimir "solid-state battery commercialization 2026" --depth deep
```

## Why Mimir

Most "research agents" are a search call wrapped in an LLM summary. Mimir is built the other way
around: the LLM plans, annotates, and reflects — but it never retrieves, and it never decides
whether a claim is verified.

- **Trustworthy by construction.** Every `Finding` must point to a real `SourceRef` and carry a
  verbatim `evidence_quote` that is checked for containment in the source text. Quotes that don't
  appear in the source are rejected, not trusted.
- **Agentic.** A plan → retrieve → dedupe → annotate → map coverage → reflect → re-query loop runs
  until every sub-question is covered or the budget is spent.
- **Honest output.** Reports record per-sub-question coverage (`strong` / `thin` / `absent`),
  contradictions between sources, unresolved gaps, a provenance funnel (how many sources were
  found, deduped, screened out), and a `stop_reason`.
- **Fail-soft.** Transient LLM errors, invalid structured output, and retriever outages degrade to
  an honest partial report instead of losing the run.
- **Library, not a service.** Everything that touches the outside world is an injected port.
  Mimir's core depends only on `pydantic`.

## Architecture

```
            your code
                │
                ▼
   mimir.compile(topic, retrievers=[…], llm=…, verifier=…)
                │
   ┌────────────┼──────────────────┬──────────────────┐
   ▼            ▼                  ▼                  ▼
 Retriever   LLMClient          Verifier          on_event
 (≥1, req.)  (required)         (optional)        (progress stream)
 web, papers, any model with    checks a claim    IterationStarted,
 filings, …  structured output  against source    GapDetected, …
                │
                ▼
          ResearchReport  (pydantic, JSON round-trippable)
```

| Port | Contract |
|------|----------|
| `Retriever` | `name`, `search(query, filters) -> list[RetrievedItem]`, `fetch_text(item) -> str \| None` |
| `LLMClient` | `complete_structured(prompt, schema) -> schema` (raises `StructuredOutputError` / `LLMCallError`) |
| `Verifier`  | `name`, `verify(claim, source_text) -> VerdictModel` |

Sources found by multiple retrievers are merged, and a source returned by two or more independent
retrievers is marked as corroborated.

## Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/adkhan-42/mimir && cd mimir
uv sync                 # core library only (pydantic)
uv sync --extra cli     # + CLI, Tavily web retriever, HTML extraction, pydantic-ai LLM adapter
```

## CLI

Set the environment (a `.env` file in the working directory is loaded automatically):

| Variable | Purpose |
|----------|---------|
| `TAVILY_API_KEY` | [Tavily](https://tavily.com) search API key |
| `MIMIR_MODEL` | pydantic-ai model string, e.g. `openai:gpt-5`, `anthropic:claude-sonnet-4-5` |
| provider key | whatever your model provider needs, e.g. `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` |

```bash
mimir "quantum batteries 2026" --depth standard
```

Writes `report.json` (the full structured `ResearchReport`) and `report.md` (a Markdown briefing).
Progress goes to stderr; the two output paths are printed to stdout.

| Option | Description |
|--------|-------------|
| `--depth {shallow,standard,deep}` | loop depth: max 1 / 3 / 6 iterations |
| `--model STR` | override `MIMIR_MODEL` |
| `--out DIR` | output directory (default: current directory) |
| `--no-narrative` | skip the prose narrative layer |
| `--verbose` | more progress detail |

## Library

```python
import mimir
from mimir.adapters.tavily import TavilyRetriever
from mimir.adapters.pydantic_ai_llm import PydanticAILLM

scope = mimir.ResearchScope(
    topic="Grid-scale sodium-ion storage",
    sub_questions=["Who is deploying it?", "How does cost compare to LFP?"],  # optional
    depth="standard",
)

report = mimir.compile(
    scope,
    retrievers=[TavilyRetriever(api_key="tvly-…")],
    llm=PydanticAILLM("anthropic:claude-sonnet-4-5"),
    budget=mimir.Budget(max_iterations=4, max_llm_calls=200),  # optional
    narrative=True,
    on_event=lambda e: print(type(e).__name__),
)

for f in report.findings:
    print(f.verification, f.text, "—", f.evidence_quote)
print("stopped because:", report.stop_reason)
print("gaps:", report.unresolved_gaps)

open("report.json", "w").write(report.model_dump_json(indent=2))
```

Bring your own sources by implementing the `Retriever` protocol — e.g. a scholarly search, a
filings database, or an internal document store — and pass several at once to fan out every
query across them.

### Testing without network

`mimir.FakeRetriever`, `mimir.FakeLLM`, and `mimir.FakeVerifier` are scripted test doubles for
exercising the engine deterministically.

## Development

```bash
uv sync --extra cli
uv run pytest
uv run ruff check
```

Design docs live in [`docs/specs/`](docs/specs/) — start with
[`2026-08-01-mimir-design.md`](docs/specs/2026-08-01-mimir-design.md). Implementation plans
for each phase are in [`docs/plans/`](docs/plans/).

## Status

Phases 1–5 are complete: data contract, linear pass, agentic loop, CLI + Tavily web retriever,
and the fail-soft core.

**Next:** checkpoint/resume, so an interrupted or budget-stopped run can continue where it left
off ([spec](docs/specs/2026-08-17-checkpoint-resume-design.md)). Additional retrievers (e.g. a
keyless DuckDuckGo adapter and a failover composite) are tracked in
[`docs/def_items.md`](docs/def_items.md).
