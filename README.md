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

Status: **design approved, pre-build.** Named for the Norse keeper of knowledge.
