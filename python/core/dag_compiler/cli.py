"""CLI for the offline Behavior DAG compile → fix loop.

Usage examples (from python/):

  uv run python -m core.dag_compiler levels/98_magic_template.json
  uv run python -m core.dag_compiler levels/98_magic_template.json --cycles 3 --report-dir /tmp/dag-report
  uv run python -m core.dag_compiler levels/98_magic_template.json --lint-only --report-dir /tmp/dag-lint
  uv run python -m core.dag_compiler levels/98_magic_template.json -o /tmp/level_dag.json
  uv run python -m core.dag_compiler levels/98_magic_template.json --in-place --no-early-stop
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Sequence

from .client import DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_TIMEOUT, CelerisJsonCompleter, JsonCompleter
from .compile import is_clean
from .loop import (
    default_output_path,
    format_progression_table,
    read_level,
    run_cycles,
    run_lint_only,
    write_level,
)
from .validate import DagCompilerError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m core.dag_compiler",
        description=(
            "Offline compile → fix refactor of a Typed Realms level's free-text Behaviors. "
            "Does not change the runtime game engine."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python -m core.dag_compiler levels/98_magic_template.json\n"
            "  python -m core.dag_compiler levels/98_magic_template.json --lint-only\n"
            "  python -m core.dag_compiler levels/98_magic_template.json --cycles 3 "
            "--report-dir reports/magic\n"
            "  python -m core.dag_compiler levels/98_magic_template.json -o out/level_dag.json\n"
        ),
    )
    parser.add_argument("level_path", type=Path, help="Path to a level JSON file containing Behaviors")
    parser.add_argument("--cycles", type=int, default=3, help="Number of compile → fix cycles (default 3)")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Where to write the refactored level JSON (default: <stem>_dag.json)",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Overwrite the input level JSON. Off by default.",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=None,
        help="Directory for per-cycle compile/fix JSON, diffs, and summary.json",
    )
    parser.add_argument(
        "--lint-only",
        action="store_true",
        help="Run a single compile + semantic lint pass without modifying Behaviors",
    )
    parser.add_argument(
        "--no-early-stop",
        action="store_true",
        help="Run all --cycles even after a compile reaches 0 warnings and 0 cycles",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Celeris model (default celeris-1-magnus)")
    parser.add_argument(
        "--reasoning-effort",
        default=DEFAULT_EFFORT,
        help="Magnus reasoning effort (default xhigh)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="Per-call timeout in seconds (default 300)",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.cycles < 1:
        parser.error("--cycles must be >= 1")
    if args.timeout <= 0:
        parser.error("--timeout must be > 0")
    if args.in_place and args.output is not None:
        parser.error("use either --in-place or --output, not both")
    if args.lint_only and args.in_place:
        parser.error("--lint-only does not modify Behaviors; omit --in-place")
    return args


def resolve_output_path(args: argparse.Namespace) -> Path | None:
    if args.lint_only:
        return None
    if args.in_place:
        return args.level_path
    if args.output is not None:
        return args.output
    return default_output_path(args.level_path, args.report_dir)


async def run_cli(args: argparse.Namespace, completer: JsonCompleter | None = None) -> int:
    level_path: Path = args.level_path
    if not level_path.is_file():
        raise DagCompilerError(f"Level file not found: {level_path}")
    level = read_level(level_path)
    owns = completer is None
    client = completer or CelerisJsonCompleter(
        model=args.model,
        effort=args.reasoning_effort,
        timeout=args.timeout,
    )
    try:
        if args.lint_only:
            summary = await run_lint_only(
                level=level,
                completer=client,
                level_file=str(level_path),
                model=args.model,
                effort=args.reasoning_effort,
                report_dir=args.report_dir,
            )
            artifact = summary["compile"]
            print(format_progression_table(summary["progression"]))
            print(
                f"lint-only warnings={len(artifact.get('semantic_warnings') or [])} "
                f"cycles={((artifact.get('graph_checks') or {}).get('cycle_count')) or 0} "
                f"clean={summary['clean']}"
            )
            if args.report_dir is not None:
                print(f"wrote reports to {args.report_dir}")
            return 0 if summary["clean"] else 1

        summary = await run_cycles(
            level=level,
            completer=client,
            cycles=args.cycles,
            early_stop=not args.no_early_stop,
            level_file=str(level_path),
            model=args.model,
            effort=args.reasoning_effort,
            report_dir=args.report_dir,
        )
        out_path = resolve_output_path(args)
        assert out_path is not None
        write_level(level, summary["behaviors"], out_path)
        print(format_progression_table(summary["progression"]))
        totals = summary.get("totals") or {}
        cost = totals.get("cost_usd")
        cost_txt = "null" if cost is None else f"{float(cost):.6f}"
        print(
            f"wrote {out_path} | rules={summary['rule_count']} | "
            f"clean={summary['final_clean']} | early_stop={summary['stopped_early']} | "
            f"cost_usd={cost_txt}"
        )
        if args.report_dir is not None:
            print(f"wrote reports to {args.report_dir}")
        return 0 if summary["final_clean"] else 1
    finally:
        if owns:
            await client.close()


def main(argv: Sequence[str] | None = None, completer: JsonCompleter | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(run_cli(args, completer=completer))
    except DagCompilerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


# Imported by tests that assert lint cleanliness without running the CLI.
__all__ = ["build_parser", "main", "parse_args", "resolve_output_path", "is_clean"]
