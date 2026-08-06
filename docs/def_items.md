# Deferred Items

Ideas that are deliberately not being built yet, with enough context to pick them up cold.
Each entry: what it is, why it's deferred, and what was decided when it came up.

---

## Multi-retriever: second web adapter + fallback composite (deferred from phase 4, 2026-08-06)

**What:** Run more than one web search provider in a run, for three distinct benefits:

1. **Corroboration / comparison** — already designed into the engine: `compile()` fans every query
   across all injected retrievers, and dedupe unions `corroborating_retrievers` (≥2 providers ⇒
   corroborated). A second adapter (e.g. DuckDuckGo via `ddgs` — no API key, or Brave Search) is a
   new file in `src/mimir/adapters/` plus CLI wiring. No engine changes.
2. **Free-tier pooling / backup** — note this is *failover*, not fan-out. Fan-out queries every
   provider every iteration (union, more coverage, more credits burned). Backup semantics need a
   composite: `FallbackRetriever([tavily, ddg])` — try A, on exception fall through to B. ~30 lines,
   also no engine changes.
3. **Provider comparison** — measuring result overlap/quality across providers is a consumer-side
   experiment on top of (1), not engine work.

**Why deferred:** phase 4's goal is proving the engine end-to-end with one product-grade retriever
(Tavily). Each extra provider costs its own response mapping, auth quirks, and fixture suite without
changing what the phase proves. Spec: retrieval breadth is a consumer concern. Tavily's free tier
(~1k credits/mo) covers development.

**When picked up:** write a small brief first — the failover-vs-fan-out semantics need pinning
(when does FallbackRetriever give up entirely? does it report which provider served a result, e.g.
via `RetrievedItem.provenance`?) rather than being improvised. Candidate order: DDG adapter (free,
no key) → FallbackRetriever composite → comparison tooling.
