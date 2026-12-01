"""
Benchmark game-turn latency across simulator model configs.

Plays the same commands in a fresh session for each config and records, per turn:
wall time, token usage (when the client reports it) and narration length. Writes a
CSV and prints median / mean / p90 per config. API keys come from python/.env.

THIS MAKES PAID API CALLS. Use --dry-run to check the setup with a fake model.

    cd python
    uv run python -m core.headless.bench_models --level 01_treasure_dungeon \
        --commands core/headless/bench_commands_example.txt

Options: --configs magnus-low,muse-ember (subset), --configs-file my.json
({"name": {"ENV": "value", ...}}; "" unsets a variable), --repeat N, --out file.csv.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import statistics
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from core.engine import GameSession, TurnOrchestrator
from core.levels import LevelRepository
from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client
from core.llm.base import BaseLLMClient

DEFAULT_COMMANDS_FILE = Path(__file__).parent / "bench_commands_example.txt"

# Env overrides per config. "" unsets the variable while the client is built, so a
# CELERIS_API_URL in .env cannot point celeris-1 at the Magnus endpoint.
DEFAULT_CONFIGS: dict[str, dict[str, str]] = {
    "magnus-low": {
        "LLM_PROVIDER": "celeris", "CELERIS_MODEL": "celeris-1-magnus", "CELERIS_API_URL": "",
        "CELERIS_REASONING_EFFORT": "low", "CELERIS_THINKING": "on",
    },
    "magnus-nothink": {
        "LLM_PROVIDER": "celeris", "CELERIS_MODEL": "celeris-1-magnus", "CELERIS_API_URL": "",
        "CELERIS_THINKING": "off",
    },
    "celeris-1": {
        "LLM_PROVIDER": "celeris", "CELERIS_MODEL": "celeris-1", "CELERIS_API_URL": "",
    },
    "muse-ember": {
        "LLM_PROVIDER": "openrouter", "OPEN_ROUTER_MODEL": "meta/muse-ember",
        "OPEN_ROUTER_REASONING_EFFORT": "low",
    },
}

CSV_FIELDS = [
    "config", "run", "turn", "command", "wall_ms", "llm_ms", "narration_chars",
    "input_tokens", "output_tokens", "reasoning_tokens", "usage_estimated", "error",
]


@contextmanager
def env_overrides(overrides: dict[str, str]) -> Iterator[None]:
    saved = {k: os.environ.get(k) for k in overrides}
    try:
        for k, v in overrides.items():
            if v == "":
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class UsageRecorder(BaseLLMClient):
    """Wraps a client; uses generate_with_usage when available and keeps the last usage."""

    def __init__(self, inner: Any):
        self.inner = inner
        self.last_usage: Any = None

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        self.last_usage = None
        if hasattr(self.inner, "generate_with_usage"):
            result = await self.inner.generate_with_usage(prompt, model=model)
            self.last_usage = result.usage
            return result.text
        return await self.inner.generate(prompt, model=model)

    async def close(self):
        await self.inner.close()


class FakeClient(BaseLLMClient):
    """--dry-run model: replays the engine's mock responses, no network."""

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        raise NotImplementedError  # never called; dry runs use the orchestrator mocks

    async def close(self):
        pass


def load_commands(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def load_configs(names: Optional[str], configs_file: Optional[Path]) -> dict[str, dict[str, str]]:
    configs = dict(DEFAULT_CONFIGS)
    if configs_file:
        configs.update(json.loads(configs_file.read_text(encoding="utf-8")))
    if names:
        wanted = [n.strip() for n in names.split(",") if n.strip()]
        missing = [n for n in wanted if n not in configs]
        if missing:
            raise SystemExit(f"Unknown config(s): {', '.join(missing)}. Known: {', '.join(configs)}")
        configs = {n: configs[n] for n in wanted}
    return configs


def _row(config: str, run: int, turn: int, command: str, wall_ms: float, result: dict, usage: Any,
         error: str = "") -> dict[str, Any]:
    return {
        "config": config, "run": run, "turn": turn, "command": command,
        "wall_ms": round(wall_ms, 1),
        "llm_ms": result.get("game_llm_latency_ms", ""),
        "narration_chars": len(result.get("player_view") or ""),
        "input_tokens": getattr(usage, "input_tokens", ""),
        "output_tokens": getattr(usage, "output_tokens", ""),
        "reasoning_tokens": getattr(usage, "reasoning_tokens", ""),
        "usage_estimated": getattr(usage, "estimated", ""),
        "error": error,
    }


async def run_config(
    name: str,
    overrides: dict[str, str],
    level: str,
    commands: list[str],
    run: int = 1,
    client_factory: Optional[Callable[[], Any]] = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Play the commands in a fresh session with this config. Returns one row per turn (turn 0 = start)."""
    with env_overrides(overrides):
        if dry_run:
            inner: Any = FakeClient()
        elif client_factory is not None:
            inner = client_factory()
        else:
            inner = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)
    llm = UsageRecorder(inner)
    session = GameSession(LevelRepository("levels"))
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=f"bench-{name}-{run}-{int(time.time())}")
    rows: list[dict[str, Any]] = []
    try:
        t0 = time.perf_counter()
        try:
            result = await orchestrator.start_run(use_mock=dry_run, starting_level=level)
            rows.append(_row(name, run, 0, "(start)", (time.perf_counter() - t0) * 1000, result, llm.last_usage))
        except Exception as e:
            rows.append(_row(name, run, 0, "(start)", (time.perf_counter() - t0) * 1000, {}, None,
                             f"{type(e).__name__}: {e}"[:300]))
            return rows
        for i, command in enumerate(commands, start=1):
            t0 = time.perf_counter()
            try:
                result = await orchestrator.process_command(command, use_mock=dry_run)
                rows.append(_row(name, run, i, command, (time.perf_counter() - t0) * 1000, result, llm.last_usage))
            except Exception as e:
                rows.append(_row(name, run, i, command, (time.perf_counter() - t0) * 1000, {}, None,
                                 f"{type(e).__name__}: {e}"[:300]))
                break
            if result.get("has_ended"):
                break
    finally:
        await llm.close()
    return rows


def _p90(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for config in dict.fromkeys(r["config"] for r in rows):
        ok = [r for r in rows if r["config"] == config and not r["error"]]
        walls = [float(r["wall_ms"]) / 1000 for r in ok]
        chars = [r["narration_chars"] for r in ok]
        outs = [int(r["output_tokens"]) for r in ok if r["output_tokens"] != ""]
        out.append({
            "config": config,
            "turns": len(ok),
            "errors": sum(1 for r in rows if r["config"] == config and r["error"]),
            "median_s": round(statistics.median(walls), 2) if walls else None,
            "mean_s": round(statistics.mean(walls), 2) if walls else None,
            "p90_s": round(_p90(walls), 2) if walls else None,
            "median_chars": int(statistics.median(chars)) if chars else None,
            "median_out_tokens": int(statistics.median(outs)) if outs else None,
        })
    return out


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def print_summary(summary: list[dict[str, Any]]) -> None:
    cols = ["config", "turns", "errors", "median_s", "mean_s", "p90_s", "median_chars", "median_out_tokens"]
    widths = {c: max(len(c), *(len(str(s[c])) for s in summary)) for c in cols} if summary else {}
    print("  ".join(c.ljust(widths[c]) for c in cols))
    for s in summary:
        print("  ".join(str(s[c]).ljust(widths[c]) for c in cols))


async def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--level", default="01_treasure_dungeon")
    parser.add_argument("--commands", type=Path, default=DEFAULT_COMMANDS_FILE)
    parser.add_argument("--configs", default=None, help=f"Comma list (default all: {', '.join(DEFAULT_CONFIGS)})")
    parser.add_argument("--configs-file", type=Path, default=None)
    parser.add_argument("--repeat", type=int, default=1, help="Fresh runs per config")
    parser.add_argument("--out", type=Path, default=None, help="CSV path (default bench_runs/bench_<time>.csv)")
    parser.add_argument("--dry-run", action="store_true", help="Use the engine's mock responses (no API calls)")
    args = parser.parse_args(argv)

    commands = load_commands(args.commands)
    configs = load_configs(args.configs, args.configs_file)
    out = args.out or Path("bench_runs") / f"bench_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    rows: list[dict[str, Any]] = []
    for name, overrides in configs.items():
        for run in range(1, max(1, args.repeat) + 1):
            print(f"[{name}] run {run}: {len(commands)} commands on {args.level}...", flush=True)
            config_rows = await run_config(name, overrides, args.level, commands, run=run, dry_run=args.dry_run)
            for r in config_rows:
                status = f"ERROR {r['error']}" if r["error"] else f"{r['wall_ms'] / 1000:.1f}s, {r['narration_chars']} chars"
                print(f"  turn {r['turn']}: {status}")
            rows.extend(config_rows)
    write_csv(rows, out)
    print(f"\nCSV: {out}\n")
    print_summary(summarize(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
