# Agent Workflow

This repo uses a two-role model split. The main session runs Kimi K3 (thinking: high); all subagents run DeepSeek V4 Flash via the configured `secondary_model`.

## Roles

**Main agent (K3) — orchestrator. Owns:**

- Brainstorming, planning, and design decisions
- Reviewing subagent output before accepting it
- Running the test suite and verifying results
- All git mutations: `git commit`, `git push`, branch operations
- Talking to the user

**Subagents (DeepSeek) — workhorses. Used for:**

- Implementation work dispatched via the `Agent` tool (`coder` subagents)
- Codebase exploration (`explore` subagents)
- Parallel, independent work items (`AgentSwarm`)

## Rules

- Delegate implementation to `coder` subagents rather than editing code directly in the main session. Keep the main context for reasoning and review.
- Subagents never run `git commit` / `git push`. They return their changes; the main agent reviews, tests, and commits.
- Brief subagents fully: they see only their task prompt, not this conversation. Include exact file paths, context, and acceptance criteria.
- After a subagent lands changes, the main agent runs `rtk test uv run pytest` and `uv run ruff check`, and reviews the diff before committing. Both must pass before any commit.
- For non-trivial diffs, dispatch the repo's `reviewer` subagent for a first-pass review before the main agent's final review. Fix its Blocker findings before committing; use judgment on Major/Minor.

## Command output hygiene (rtk)

`rtk` is installed — a CLI proxy that compresses command output before it reaches the context window. Prefer it for noisy shell commands:

- `rtk test uv run pytest` — test runs, failures only
- `rtk git status` / `rtk git diff` / `rtk git log` — compact git output
- `rtk grep` / `rtk rg` — grouped, truncated search results from the shell

Keep using the dedicated `Read` / `Grep` / `Glob` tools for precise file work; `rtk` is for shell commands whose raw output would flood context.
