"""
Benchmark game-turn latency across simulator model configs.

Plays the same commands in a fresh session for each config and records, per turn:
wall time, LLM time, token usage (when the client reports it), narration length, the
full narration, the raw simulator reply and the object/grid changes. API keys come
from python/.env. Defaults to the One Tool dungeon (00_prompt_warrior, then prompt_warrior_medusa).

THIS MAKES PAID API CALLS. Use --dry-run to check the setup with a fake model.

    cd python
    uv run python -m core.headless.bench_models --level 00_prompt_warrior \
        --commands core/headless/bench_commands_one_tool.txt

Output (default bench_runs/bench_<time>/):
    turns.csv                one row per turn, all configs
    summary.txt              median / mean / p90 per config (also printed)
    logs/<config>-run<N>.jsonl  one JSON object per turn with the full detail

Options: --configs magnus-low,muse-ember,muse-ember-minimal (subset), --configs-file my.json
({"name": {"ENV": "value", ...}}; "" unsets a variable), --repeat N, --out-dir DIR.

Tick-chain configs (TICK_CHAIN=on: chain-magnus, chain-magnus-reason) play each command as
up to TICK_CHAIN_MAX ticks with no reaction window: Magnus with thinking off routes every tick
(and answers simple ones), Magnus low solves escalated ones; chain-magnus drops the reasoning
sections, chain-magnus-reason keeps them. magnus-low-noreason is the non-chain reference. Their rows are one per tick, with the route,
model, per-step latency and next-actions text; the last tick of each command also carries
the command's total time and tick count. Needs CELERIS_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import re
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
from core.engine.tick_chain import TickRouter, create_tick_router, max_ticks
from core.levels import LevelRepository
from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client
from core.llm.base import BaseLLMClient

DEFAULT_COMMANDS_FILE = Path(__file__).parent / "bench_commands_one_tool.txt"
DEFAULT_LEVEL = "00_prompt_warrior"

_CHAIN_MAGNUS: dict[str, str] = {
    "TICK_CHAIN": "on", "TICK_CHAIN_MAX": "5", "TICK_REASONING_SECTION": "off",
    "TICK_ROUTER_PROVIDER": "celeris", "TICK_ROUTER_MODEL": "celeris-1-magnus", "TICK_ROUTER_THINKING": "off",
    "TICK_SOLVER_PROVIDER": "celeris", "TICK_SOLVER_MODEL": "celeris-1-magnus", "TICK_SOLVER_THINKING": "on",
    "TICK_SOLVER_REASONING_EFFORT": "low", "CELERIS_API_URL": "",
}

# Env overrides per config. "" unsets the variable while the client is built, so a
# CELERIS_API_URL in .env cannot point celeris-1 at the Magnus endpoint.
DEFAULT_CONFIGS: dict[str, dict[str, str]] = {
    "magnus-low": {
        "LLM_PROVIDER": "celeris", "CELERIS_MODEL": "celeris-1-magnus", "CELERIS_API_URL": "",
        "CELERIS_REASONING_EFFORT": "low", "CELERIS_THINKING": "on",
    },
    # Same as magnus-low without the debug-only reasoning sections (reply format only).
    "magnus-low-noreason": {
        "LLM_PROVIDER": "celeris", "CELERIS_MODEL": "celeris-1-magnus", "CELERIS_API_URL": "",
        "CELERIS_REASONING_EFFORT": "low", "CELERIS_THINKING": "on", "TURN_REASONING_SECTION": "off",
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
    # Tick chain: Magnus with thinking off routes and answers simple ticks; Magnus low
    # (thinking on) solves escalated ones. The start turn uses the solver.
    "chain-magnus": _CHAIN_MAGNUS,
    "chain-magnus-reason": {**_CHAIN_MAGNUS, "TICK_REASONING_SECTION": "on"},
}

CSV_FIELDS = [
    "config", "run", "turn", "tick", "command", "tick_command", "level", "wall_ms", "llm_ms",
    "route", "model", "router_ms", "solver_ms", "router_cut", "first_narration_ms", "narration_chars",
    "input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "usage_estimated",
    "objects_changed", "cells_changed", "next_actions", "command_total_ms", "command_ticks", "error",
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

    def __getattr__(self, name: str) -> Any:
        # generate_stream only when the wrapped client streams (turns then report
        # first_narration_ms and the router can cut its reply early).
        if name == "generate_stream" and hasattr(self.inner, "generate_stream"):
            return self._generate_stream
        raise AttributeError(name)

    async def _generate_stream(self, prompt: str, model: Optional[str] = None, **kw: Any) -> Any:
        self.last_usage = None
        result = await self.inner.generate_stream(prompt, model=model, **kw)
        self.last_usage = result.usage
        return result

    async def close(self):
        await self.inner.close()


class FakeClient(BaseLLMClient):
    """--dry-run model: replays the engine's mock responses, no network."""

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        raise NotImplementedError  # never called; dry runs use the orchestrator mocks

    async def close(self):
        pass


_COMMAND_LINE = re.compile(r"^- Command: (.*)$", re.MULTILINE)
_SPLIT_FIRST = re.compile(r",? then |, and | and |, ", re.IGNORECASE)
_COMPLEX_WORDS = ("summon", "attack", "force", "hold up", "unlock", "fight", "hammer")


class FakeChainClient(BaseLLMClient):
    """--dry-run tick model: resolves the command's first clause with the engine mock and
    hands back the rest as Next Actions. As router, answers "True" for complex-looking clauses."""

    def __init__(self, role: str, model: str):
        self.role = role
        self.default_model = model
        self.orchestrator: Any = None  # set after the orchestrator exists (mock replies use it)

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        m = _COMMAND_LINE.findall(prompt)
        command = m[-1].strip() if m else ""
        parts = _SPLIT_FIRST.split(command, maxsplit=1)
        first, rest = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
        if self.role == "router" and any(w in first.lower() for w in _COMPLEX_WORDS):
            return "True"
        reply = self.orchestrator._get_mock_turn_response(first)
        return reply.replace("### Optional Object Updates", f"### Next Actions\n{rest}\n\n### Optional Object Updates", 1)

    async def close(self):
        pass


def _is_chain_config(overrides: dict[str, str]) -> bool:
    return (overrides.get("TICK_CHAIN") or "").strip().lower() in {"1", "on", "true", "yes"}


def _ignore(_text: str) -> None:
    """Narration sink: asking for it makes streaming clients stream (first_narration_ms)."""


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


def _usage_dict(usage: Any) -> Optional[dict[str, Any]]:
    if usage is None:
        return None
    return {k: getattr(usage, k, None)
            for k in ("model", "input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "estimated")}


def _sum_usage(*usages: Any) -> Any:
    """Router + solver usage added up for the CSV token columns (None when neither reported)."""
    present = [u for u in usages if u is not None]
    if not present:
        return None

    class _U:
        input_tokens = sum(getattr(u, "input_tokens", 0) or 0 for u in present)
        cached_tokens = sum(getattr(u, "cached_tokens", 0) or 0 for u in present)
        output_tokens = sum(getattr(u, "output_tokens", 0) or 0 for u in present)
        reasoning_tokens = sum(getattr(u, "reasoning_tokens", 0) or 0 for u in present)
        estimated = any(getattr(u, "estimated", False) for u in present)

    return _U()


def _record(config: str, run: int, turn: int, command: str, wall_ms: float, result: dict, usage: Any,
            diff: Optional[dict[str, Any]], error: str = "") -> dict[str, Any]:
    """Full per-turn record (JSONL); the CSV row is a subset of it."""
    return {
        "config": config, "run": run, "turn": turn, "tick": "", "command": command, "tick_command": "",
        "level": (diff or {}).get("level_after") or result.get("level_name") or "",
        "wall_ms": round(wall_ms, 1),
        "llm_ms": result.get("game_llm_latency_ms", ""),
        "narration_chars": len(result.get("player_view") or ""),
        "input_tokens": getattr(usage, "input_tokens", ""),
        "cached_tokens": getattr(usage, "cached_tokens", ""),
        "first_narration_ms": result.get("first_narration_ms", ""),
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
        # Tick-chain fields (blank for plain configs)
        "route": result.get("tick_route", ""),
        "model": result.get("tick_model", ""),
        "router_ms": result.get("router_ms", ""),
        "solver_ms": result.get("solver_ms", ""),
        "router_cut": result.get("router_cut", ""),
        "next_actions": result.get("next_actions", ""),
        "router_reply": result.get("router_reply", ""),
        "router_usage": _usage_dict(result.get("router_usage")),
        "solver_usage": _usage_dict(result.get("solver_usage")),
        "command_total_ms": "",
        "command_ticks": "",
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
    chain = _is_chain_config(overrides)
    tick_router: Optional[TickRouter] = None
    fakes: list[FakeChainClient] = []
    with env_overrides(overrides):
        chain_max = max_ticks()
        if chain:
            if dry_run or client_factory is not None:
                fakes = [FakeChainClient("router", "fake-router"), FakeChainClient("solver", "fake-solver")]
                built = TickRouter(*fakes)
            else:
                built = create_tick_router()
            tick_router = TickRouter(UsageRecorder(built.router), UsageRecorder(built.solver))
            inner: Any = tick_router.solver.inner  # start turn on the solver
        elif dry_run:
            inner = FakeClient()
        elif client_factory is not None:
            inner = client_factory()
        else:
            inner = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)
    llm = tick_router.solver if tick_router is not None else UsageRecorder(inner)
    session = GameSession(LevelRepository("levels"))
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=f"bench-{name}-{run}-{int(time.time())}")
    for fake in fakes:
        fake.orchestrator = orchestrator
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
        if tick_router is not None:
            await _play_chain(name, run, commands, orchestrator, tick_router, chain_max, keep)
            return records
        for i, command in enumerate(commands, start=1):
            before = _snapshot(session)
            t0 = time.perf_counter()
            try:
                result = await orchestrator.process_command(command, use_mock=dry_run, on_narration=_ignore)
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
        if tick_router is not None:
            await tick_router.close()
        else:
            await llm.close()
    return records


async def _play_chain(name: str, run: int, commands: list[str], orchestrator: TurnOrchestrator,
                      tick_router: TickRouter, chain_max: int, keep: Callable[[dict[str, Any]], None]) -> None:
    """Each command runs as a chain of ticks, reaction window 0: the next tick starts at once."""
    session = orchestrator.session
    for i, command in enumerate(commands, start=1):
        tick_command = command
        t_cmd = time.perf_counter()
        last: Optional[dict[str, Any]] = None
        stop = False
        for tick in range(1, chain_max + 1):
            before = _snapshot(session)
            t0 = time.perf_counter()
            try:
                result = await orchestrator.process_command(tick_command, chain=True, tick_router=tick_router,
                                                            on_narration=_ignore)
            except Exception as e:
                rec = _record(name, run, i, command, (time.perf_counter() - t0) * 1000, {}, None, None,
                              f"{type(e).__name__}: {e}"[:500])
                rec.update(tick=tick, tick_command=tick_command)
                last, stop = rec, True
                break
            wall = (time.perf_counter() - t0) * 1000
            rec = _record(name, run, i, command, wall, result,
                          _sum_usage(result.get("router_usage"), result.get("solver_usage")),
                          state_diff(before, _snapshot(session)))
            rec.update(tick=tick, tick_command=tick_command)
            next_actions = (result.get("next_actions") or "").strip()
            if result.get("has_ended"):
                stop = True
            if stop or not next_actions or tick == chain_max:
                last = rec
                break
            keep(rec)
            tick_command = next_actions
        if last is not None:
            last["command_total_ms"] = round((time.perf_counter() - t_cmd) * 1000, 1)
            last["command_ticks"] = last["tick"]
            keep(last)
        if stop:
            break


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
        # Per command: chain rows carry the total on their last tick; plain turns are one call.
        cmd_rows = [r for r in ok if r.get("turn") not in (0, "0")]
        if any(r.get("command_total_ms", "") != "" for r in cmd_rows):
            cmd_s = [float(r["command_total_ms"]) / 1000 for r in cmd_rows if r.get("command_total_ms", "") != ""]
            ticks = [int(r["command_ticks"]) for r in cmd_rows if r.get("command_ticks", "") != ""]
        else:
            cmd_s = [float(r["wall_ms"]) / 1000 for r in cmd_rows]
            ticks = [1 for _ in cmd_rows]
        routed = [r for r in cmd_rows if r.get("route")]
        out.append({
            "config": config,
            "turns": len(ok),
            "errors": sum(1 for r in rows if r["config"] == config and r["error"]),
            "median_s": round(statistics.median(walls), 2) if walls else None,
            "mean_s": round(statistics.mean(walls), 2) if walls else None,
            "p90_s": round(_p90(walls), 2) if walls else None,
            "median_chars": int(statistics.median(chars)) if chars else None,
            "median_out_tokens": int(statistics.median(outs)) if outs else None,
            "median_cmd_s": round(statistics.median(cmd_s), 2) if cmd_s else None,
            "mean_ticks": round(statistics.mean(ticks), 2) if ticks else None,
            "escalated_pct": (round(100 * sum(1 for r in routed if r["route"] == "escalated") / len(routed))
                              if routed else ""),
        })
    return out


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def format_summary(summary: list[dict[str, Any]]) -> str:
    cols = ["config", "turns", "errors", "median_s", "mean_s", "p90_s", "median_chars", "median_out_tokens",
            "median_cmd_s", "mean_ticks", "escalated_pct"]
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
                if r.get("tick") != "":
                    status += f", tick {r['tick']} {r['route'] or '-'} ({r['model'] or '-'})"
                    if r.get("command_total_ms", "") != "":
                        status += f"; command {r['command_total_ms'] / 1000:.1f}s in {r['command_ticks']} ticks"
                    label = (r.get("tick_command") or r["command"])[:50]
                else:
                    label = r["command"][:50]
                print(f"  turn {r['turn']} [{r['level']}] {label}: {status}")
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
