# Mimir

A standalone, provider-agnostic **research engine**. Give it a topic; it collects everything it can
across injected retrievers, verifies findings against real sources, and compiles a structured
**research report** — irrespective of what consumes it (papers, deal sourcing, decks, …).

- **Library, not a service.** Each consumer `import mimir` and injects its own retrievers / model.
- **Everything project-specific is a port** — `Retriever` (≥1, required), `LLMClient` (required),
  `Verifier` (optional). Mimir imports nothing consumer-specific.
- **Trustworthy by construction** — a `verified` finding must trace to a real source + verbatim evidence
  quote; the LLM never retrieves or decides a verdict; the report honestly records what it couldn't find.
- **Agentic** — a reflect→re-query loop chases coverage gaps and contradictions until satisfied or the
  budget is spent.

Design spec: [`docs/specs/2026-08-01-mimir-design.md`](docs/specs/2026-08-01-mimir-design.md)

Status: **phases 1–5 merged** — contract, linear pass, agentic loop, CLI + live web retriever,
and the fail-soft core (transient LLM errors, invalid output, and retriever outages now
degrade to honest partial reports instead of losing the run). Named for the Norse keeper of knowledge.

## CLI

Install with the `cli` extra (adds Tavily search, HTML extraction, and the
provider-agnostic LLM client):

```bash
uv sync --extra cli
```

Required environment variables:

- `TAVILY_API_KEY` — Tavily search API key.
- `MIMIR_MODEL` — model string, e.g. `openai:gpt-5` or `anthropic:claude-sonnet-4-5`
  (provider keys stay in the provider's own env chain, e.g. `OPENAI_API_KEY`).

Run:

```bash
mimir "quantum batteries 2026" --depth standard
```

Writes `report.json` (the structured `ResearchReport`) and `report.md` (a
Markdown briefing) into the current directory. Options: `--depth
{shallow,standard,deep}`, `--model STR`, `--out DIR`, `--no-narrative`,
`--verbose`. Progress goes to stderr; the two output paths are printed to
stdout.
