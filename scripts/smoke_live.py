#!/usr/bin/env python
"""Manual live smoke run: `mimir "<topic>"` end to end against the real web.

Requires the `cli` extra installed and real credentials in the environment:
- TAVILY_API_KEY (Tavily search)
- MIMIR_MODEL (or pass --model), e.g. "openai:gpt-5"

Run from the repo root:
    uv run --extra cli python scripts/smoke_live.py
    uv run --extra cli python scripts/smoke_live.py "quantum batteries 2026"

Writes report.json + report.md into the current directory (the CLI default
out dir), then prints a short summary. Results are eyeballed, not committed.
"""

import json
import sys
from pathlib import Path

from mimir.cli import main


def summarize(report_path: Path) -> None:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    print(f"findings: {len(report['findings'])}")
    print(f"sources: {len(report['sources'])}")
    print(f"sub-questions: {len(report['sub_questions'])}")
    print(f"unresolved gaps: {len(report['unresolved_gaps'])}")
    print(f"narrative: {'yes' if report.get('narrative') else 'no'}")


def run(topic: str | None = None) -> int:
    topic = topic or "climate policy 2026"
    rc = main([topic, "--depth", "shallow", "--verbose"])
    if rc != 0:
        return rc
    summarize(Path("report.json"))
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
