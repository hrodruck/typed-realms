"""
Benchmark game-turn latency across simulator model configs.

Plays the same commands in a fresh session for each config and records, per turn:
wall time, LLM time, token usage (when the client reports it), narration length, the
full narration, the raw simulator reply and the object/grid changes. API keys come
from python/.env. Defaults to the One Tool dungeon (00_one_tool, then one_tool_medusa).

THIS MAKES PAID API CALLS. Use --dry-run to check the setup with a fake model.

    cd python
    uv run python -m core.headless.bench_models --level 00_one_tool \
        --commands core/headless/bench_commands_one_tool.txt

Output (default bench_runs/bench_<time>/):
    turns.csv                one row per turn, all configs
    summary.txt              median / mean / p90 per config (also printed)
    logs/<config>-run<N>.jsonl  one JSON object per turn with the full detail

Options: --configs magnus-low,muse-ember,muse-ember-minimal (subset), --configs-file my.json
({"name": {"ENV": "value", ...}}; "" unsets a variable), --repeat N, --out-dir DIR.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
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

DEFAULT_COMMANDS_FILE = Path(__file__).parent / "bench_commands_one_tool.txt"
DEFAULT_LEVEL = "00_one_tool"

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
    "muse-ember-minimal": {
        "LLM_PROVIDER": "openrouter", "OPEN_ROUTER_MODEL": "meta/muse-ember",
        "OPEN_ROUTER_REASONING_EFFORT": "minimal",
    },
}

CSV_FIELDS = [
    "config", "run", "turn", "command", "level", "wall_ms", "llm_ms", "narration_chars",
    "input_tokens", "output_tokens", "reasoning_tokens", "usage_estimated",
    "objects_changed", "cells_changed", "error",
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


def _snapshot(session: GameSession) -> dict[str, Any]:
    return {
        "level": session.current_level_name,
        "objects": copy.deepcopy(session.current_objects),
        "grid": copy.deepcopy(session.current_grid),
    }


def state_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Object field changes and grid cell changes between two snapshots."""
    diff: dict[str, Any] = {"level_before": before["level"], "level_after": after["level"]}
    if before["level"] != after["level"]:
        # A new room: its objects and grid are a different world, so no cell diff.
        diff["level_changed"] = True
        diff["objects"] = {}
        diff["grid"] = []
        return diff
    objects: dict[str, Any] = {}
    b_obj, a_obj = before["objects"] or {}, after["objects"] or {}
    for name in sorted(set(b_obj) | set(a_obj)):
        if name not in a_obj:
            objects[name] = {"removed": True}
        elif name not in b_obj:
            objects[name] = {"added": a_obj[name]}
        elif b_obj[name] != a_obj[name]:
            b, a = b_obj[name], a_obj[name]
            if isinstance(b, dict) and isinstance(a, dict):
                objects[name] = {k: [b.get(k), a.get(k)] for k in sorted(set(b) | set(a)) if b.get(k) != a.get(k)}
            else:
                objects[name] = [b, a]
    cells = []
    b_grid, a_grid = before["grid"] or [], after["grid"] or []
    for r in range(max(len(b_grid), len(a_grid))):
        b_row = b_grid[r] if r < len(b_grid) else []
        a_row = a_grid[r] if r < len(a_grid) else []
        for c in range(max(len(b_row), len(a_row))):
            b_cell = b_row[c] if c < len(b_row) else None
            a_cell = a_row[c] if c < len(a_row) else None
            if b_cell != a_cell:
                cells.append({"row": r, "col": c, "before": b_cell, "after": a_cell})
    diff["objects"] = objects
    diff["grid"] = cells
    return diff


def _record(config: str, run: int, turn: int, command: str, wall_ms: float, result: dict, usage: Any,
            diff: Optional[dict[str, Any]], error: str = "") -> dict[str, Any]:
    """Full per-turn record (JSONL); the CSV row is a subset of it."""
    return {
        "config": config, "run": run, "turn": turn, "command": command,
        "level": (diff or {}).get("level_after") or result.get("level_name") or "",
        "wall_ms": round(wall_ms, 1),
        "llm_ms": result.get("game_llm_latency_ms", ""),
        "narration_chars": len(result.get("player_view") or ""),
        "input_tokens": getattr(usage, "input_tokens", ""),
        "output_tokens": getattr(usage, "output_tokens", ""),
        "reasoning_tokens": getattr(usage, "reasoning_tokens", ""),
        "usage_estimated": getattr(usage, "estimated", ""),
        "objects_changed": len((diff or {}).get("objects") or {}),
        "cells_changed": len((diff or {}).get("grid") or []),
        "error": error,
        # JSONL-only detail
        "narration": result.get("player_view") or "",
        "simulator_response": result.get("simulator_response") or "",
        "prompt_chars": len(result.get("prompt_sent") or ""),
        "new_level": result.get("new_level") or "",
        "has_ended": bool(result.get("has_ended")),
        "has_won": bool(result.get("has_won")),
        "has_lost": bool(result.get("has_lost")),
        "safety_rejected": bool(result.get("safety_rejected")),
        "state_diff": diff,
    }


async def run_config(
    name: str,
    overrides: dict[str, str],
    level: str,
    commands: list[str],
    run: int = 1,
    client_factory: Optional[Callable[[], Any]] = None,
    dry_run: bool = False,
    log_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Play the commands in a fresh session with this config. Returns one record per turn
    (turn 0 = start). With log_path, each record is also appended there as JSONL as it happens."""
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
    records: list[dict[str, Any]] = []
    log_file = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("w", encoding="utf-8")

    def keep(rec: dict[str, Any]) -> None:
        records.append(rec)
        if log_file is not None:
            log_file.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            log_file.flush()

    try:
        t0 = time.perf_counter()
        try:
            result = await orchestrator.start_run(use_mock=dry_run, starting_level=level)
            snap = _snapshot(session)
            start_diff = {"level_before": None, "level_after": snap["level"], "objects": {}, "grid": []}
            keep(_record(name, run, 0, "(start)", (time.perf_counter() - t0) * 1000, result, llm.last_usage,
                         start_diff))
        except Exception as e:
            keep(_record(name, run, 0, "(start)", (time.perf_counter() - t0) * 1000, {}, None, None,
                         f"{type(e).__name__}: {e}"[:500]))
            return records
        for i, command in enumerate(commands, start=1):
            before = _snapshot(session)
            t0 = time.perf_counter()
            try:
                result = await orchestrator.process_command(command, use_mock=dry_run)
                wall = (time.perf_counter() - t0) * 1000
                keep(_record(name, run, i, command, wall, result, llm.last_usage,
                             state_diff(before, _snapshot(session))))
            except Exception as e:
                keep(_record(name, run, i, command, (time.perf_counter() - t0) * 1000, {}, None, None,
                             f"{type(e).__name__}: {e}"[:500]))
                break
            if result.get("has_ended"):
                break
    finally:
        if log_file is not None:
            log_file.close()
        await llm.close()
    return records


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
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def format_summary(summary: list[dict[str, Any]]) -> str:
    cols = ["config", "turns", "errors", "median_s", "mean_s", "p90_s", "median_chars", "median_out_tokens"]
    widths = {c: max(len(c), *(len(str(s[c])) for s in summary)) for c in cols} if summary else {c: len(c) for c in cols}
    lines = ["  ".join(c.ljust(widths[c]) for c in cols)]
    for s in summary:
        lines.append("  ".join(str(s[c]).ljust(widths[c]) for c in cols))
    return "\n".join(lines)


async def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--level", default=DEFAULT_LEVEL)
    parser.add_argument("--commands", type=Path, default=DEFAULT_COMMANDS_FILE)
    parser.add_argument("--configs", default=None, help=f"Comma list (default all: {', '.join(DEFAULT_CONFIGS)})")
    parser.add_argument("--configs-file", type=Path, default=None)
    parser.add_argument("--repeat", type=int, default=1, help="Fresh runs per config")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output folder (default bench_runs/bench_<time>/)")
    parser.add_argument("--dry-run", action="store_true", help="Use the engine's mock responses (no API calls)")
    args = parser.parse_args(argv)

    commands = load_commands(args.commands)
    configs = load_configs(args.configs, args.configs_file)
    out_dir = args.out_dir or Path("bench_runs") / f"bench_{time.strftime('%Y%m%d_%H%M%S')}"
    rows: list[dict[str, Any]] = []
    for name, overrides in configs.items():
        for run in range(1, max(1, args.repeat) + 1):
            print(f"[{name}] run {run}: {len(commands)} commands on {args.level}...", flush=True)
            log_path = out_dir / "logs" / f"{name}-run{run}.jsonl"
            config_rows = await run_config(name, overrides, args.level, commands, run=run,
                                           dry_run=args.dry_run, log_path=log_path)
            for r in config_rows:
                status = f"ERROR {r['error']}" if r["error"] else f"{r['wall_ms'] / 1000:.1f}s, {r['narration_chars']} chars"
                print(f"  turn {r['turn']} [{r['level']}] {r['command'][:50]}: {status}")
            rows.extend(config_rows)
    write_csv(rows, out_dir / "turns.csv")
    table = format_summary(summarize(rows))
    header = f"level={args.level} commands={args.commands} configs={','.join(configs)} repeat={args.repeat}"
    (out_dir / "summary.txt").write_text(header + "\n\n" + table + "\n", encoding="utf-8")
    print(f"\nOutput: {out_dir} (turns.csv, summary.txt, logs/*.jsonl)\n")
    print(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
