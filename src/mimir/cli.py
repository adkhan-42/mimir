"""Command-line front door: `mimir "<topic>"` → report.json + report.md.

Progress goes to stderr so stdout carries only the two written paths.
Structured-output failures in annotate/narrative are tolerated (skipped with a
warning); plan/reflect/map exceptions still propagate (exit 1, traceback).
No verifier in v1: reports are honestly unverified.
"""

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .adapters.pydantic_ai_llm import PydanticAILLM
from .adapters.tavily import TavilyRetriever
from .engine.pipeline import compile
from .events import (
    AnnotationFailed,
    CoverageMapped,
    GapDetected,
    IterationStarted,
    LoopStopped,
    MimirEvent,
    NarrativeFailed,
    QuoteRejected,
    SourcesRetrieved,
)
from .ports import LLMClient, OnEvent, Retriever
from .render import markdown
from .scope import ResearchScope


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mimir", description="Run a Mimir research report.")
    parser.add_argument("topic", help="research topic")
    parser.add_argument(
        "--depth",
        choices=["shallow", "standard", "deep"],
        default="standard",
        help="research depth (default: standard)",
    )
    parser.add_argument("--model", help="model string, e.g. openai:gpt-5 (default: $MIMIR_MODEL)")
    parser.add_argument("--out", default=".", help="output directory (default: current directory)")
    parser.add_argument(
        "--no-narrative",
        action="store_true",
        help="skip the narrative layer (narrative is on by default)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="include QuoteRejected lines in progress output",
    )
    return parser


def _progress(verbose: bool) -> OnEvent:
    def handler(event: MimirEvent) -> None:
        if isinstance(event, IterationStarted):
            print(f"── iteration {event.iteration}", file=sys.stderr)
        elif isinstance(event, SourcesRetrieved):
            print(
                f"retrieved {event.new_this_iteration} new ({event.total} total)",
                file=sys.stderr,
            )
        elif isinstance(event, CoverageMapped):
            pairs = ", ".join(
                f"{question_id}: {strength}" for question_id, strength in event.strengths.items()
            )
            print(f"coverage: {pairs}", file=sys.stderr)
        elif isinstance(event, GapDetected):
            print(f"gap: {event.sub_question_id}", file=sys.stderr)
        elif isinstance(event, QuoteRejected):
            if verbose:
                print(f"quote rejected: {event.finding_text} ({event.reason})", file=sys.stderr)
        elif isinstance(event, LoopStopped):
            print(f"stopped: {event.reason}", file=sys.stderr)
        elif isinstance(event, AnnotationFailed):
            print(f"annotation failed: {event.source_id} ({event.reason})", file=sys.stderr)
        elif isinstance(event, NarrativeFailed):
            print(f"narrative failed: ({event.reason})", file=sys.stderr)

    return handler


def main(
    argv: list[str] | None = None,
    *,
    retrievers: list[Retriever] | None = None,
    llm: LLMClient | None = None,
) -> int:
    """Run a research report; `retrievers` and `llm` are the test seam."""
    load_dotenv()
    args = _build_parser().parse_args(argv)

    if retrievers is None:
        api_key = os.environ.get("TAVILY_API_KEY")
        if not api_key:
            print(
                "error: TAVILY_API_KEY is required (set the environment variable "
                "or inject retrievers)",
                file=sys.stderr,
            )
            return 2
        retrievers = [TavilyRetriever(api_key=api_key)]
    if llm is None:
        model = args.model or os.environ.get("MIMIR_MODEL")
        if model is None:
            print(
                "error: no model configured (pass --model or set the MIMIR_MODEL "
                "environment variable)",
                file=sys.stderr,
            )
            return 2
        llm = PydanticAILLM(model=model)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    report = compile(
        ResearchScope(topic=args.topic, depth=args.depth),
        retrievers=retrievers,
        llm=llm,
        narrative=not args.no_narrative,
        on_event=_progress(verbose=args.verbose),
    )

    json_path = out_dir / "report.json"
    md_path = out_dir / "report.md"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_path.write_text(markdown(report), encoding="utf-8")
    print(json_path)
    print(md_path)
    return 0
