#!/usr/bin/env python3
"""Headless Don't Wake the Dragon eval: baseline vs BEHAVIOR_DAG=on.

Run from the python/ directory with live LLM credentials:

    uv run python scripts/headless_dragon_dag_eval.py

The script compiles the dragon scene (cold, then cached), plays a fixed set of
creative commands twice (flag off, then on), and prints a summary table of
compiler latency and cost, selector latency and cost, turn latency and cost,
cached tokens, prompt-size reduction, and rules selected per command.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PYTHON_ROOT / ".env")

from core.behavior_dag.cache import clear_compile_cache  # noqa: E402
from core.behavior_dag.compile import compile_now  # noqa: E402
from core.behavior_dag.linter import lint_compiled  # noqa: E402
from core.behavior_dag.runtime import prepare_turn  # noqa: E402
from core.engine import GameSession  # noqa: E402
from core.levels import LevelRepository  # noqa: E402
from core.llm import (  # noqa: E402
    HEADLESS_DEFAULT_PROVIDER,
    create_llm_client,
    llm_key_env_for_provider,
    llm_provider,
)
from core.llm.usage import account_cost  # noqa: E402

LEVEL = "02_dont_wake_the_dragon"
COMMANDS = [
    "tiptoe quietly toward the gold without making a sound",
    "pick up the sheep and bring it to the dragon's nose",
    "tickle the dragon's nose",
    "grab the crown",
    "grab the egg",
    "stomp and shout as loudly as I can",
    "talk politely to the dragon",
    "leave through the door",
]


def _fmt_cost(value: float | None) -> str:
    return "null" if value is None else f"${value:.6f}"


def _fmt_ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}"


def _usage_cost(client: Any) -> tuple[Any, float | None, str | None]:
    usage = getattr(client, "last_usage", None)
    amount, status = account_cost(usage)
    source = None if amount is None else ("price_table" if status == "priced" else status)
    return usage, amount, source


def _require_keys() -> None:
    provider = llm_provider(HEADLESS_DEFAULT_PROVIDER)
    env_name = llm_key_env_for_provider(provider)
    if not os.getenv(env_name, "").strip():
        raise SystemExit(
            f"Missing {env_name} for LLM_PROVIDER={provider}. "
            "Fill python/.env and re-run."
        )


async def _play(commands: list[str], *, dag_on: bool) -> list[dict[str, Any]]:
    os.environ["BEHAVIOR_DAG"] = "on" if dag_on else "off"
    repo = LevelRepository(str(PYTHON_ROOT / "levels"))
    session = GameSession(repo)
    client = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)
    session.load_level(LEVEL)
    rows: list[dict[str, Any]] = []
    try:
        if dag_on:
            await compile_now(
                session.current_behaviors,
                session.current_objects,
                level_name=LEVEL,
                trigger="eval",
            )
        for command in commands:
            t0 = time.perf_counter()
            plan = None
            if dag_on:
                plan = await prepare_turn(
                    session.current_behaviors,
                    command=command,
                    objects=session.current_objects,
                    states=session.current_states,
                    client=getattr(session, "_behavior_dag_selector_client", None),
                    level_name=LEVEL,
                    trigger="eval",
                )
                session._behavior_dag_plan = plan
            prompt = session.build_turn_prompt(command)
            turn_t0 = time.perf_counter()
            try:
                reply = await client.generate(prompt)
                error = ""
            except Exception as exc:
                reply = ""
                error = f"{type(exc).__name__}: {exc}"
            turn_ms = (time.perf_counter() - turn_t0) * 1000
            usage, cost, source = _usage_cost(client)
            selected = []
            selector_ms = 0.0
            selector_cost = None
            if plan is not None:
                selected = list(plan.order or plan.selected)
                selector_ms = plan.selector_ms
                selector_cost = (plan.select_metrics or {}).get("cost_usd")
            rows.append({
                "command": command,
                "prompt_chars": len(prompt),
                "turn_ms": turn_ms,
                "wall_ms": (time.perf_counter() - t0) * 1000,
                "cached_tokens": int(getattr(usage, "cached_tokens", 0) or 0) if usage else 0,
                "input_tokens": int(getattr(usage, "input_tokens", 0) or 0) if usage else 0,
                "output_tokens": int(getattr(usage, "output_tokens", 0) or 0) if usage else 0,
                "cost_usd": cost,
                "cost_source": source,
                "selector_ms": selector_ms,
                "selector_cost": selector_cost,
                "selected": selected,
                "fallback": "" if plan is None else plan.fallback,
                "error": error,
                "reply_chars": len(reply or ""),
            })
            # Keep the world moving only in the prompt sense: restore the loaded scene
            # so each command is comparable and a loss does not stop the suite.
            session.load_level(LEVEL)
    finally:
        close = getattr(client, "close", None)
        if close is not None:
            await close()
    return rows


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(" | ".join(row[i].ljust(widths[i]) for i in range(len(headers))))


async def main() -> None:
    _require_keys()
    log_path = PYTHON_ROOT / "obs" / "behavior_dag_eval.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists():
        log_path.unlink()
    os.environ["BEHAVIOR_DAG_LOG_PATH"] = str(log_path)
    cache_dir = PYTHON_ROOT / ".cache" / "behavior_dag_eval"
    os.environ["BEHAVIOR_DAG_CACHE_DIR"] = str(cache_dir)
    clear_compile_cache()

    repo = LevelRepository(str(PYTHON_ROOT / "levels"))
    level = repo.get_level(LEVEL)
    behaviors = level["Behaviors"]
    objects = level["Objects"]

    print("=== Compiler (cold) ===")
    os.environ["BEHAVIOR_DAG"] = "on"
    cold = await compile_now(behaviors, objects, level_name=LEVEL, trigger="eval")
    cold_metrics = cold.get("_metrics") or {}
    print(
        f"cold compile_ms={cold_metrics.get('latency_ms')} "
        f"cost={_fmt_cost(cold_metrics.get('cost_usd'))} "
        f"source={cold_metrics.get('cost_source')} "
        f"rules={cold_metrics.get('rule_count')} "
        f"always_on={cold_metrics.get('always_on_count')} "
        f"conditional={cold_metrics.get('conditional_count')} "
        f"edges={cold_metrics.get('edge_count')}"
    )
    warnings = lint_compiled(cold, behaviors, objects)
    print(f"linter warnings ({len(warnings)}):")
    for item in warnings:
        print(f"  - {item.get('message')}")

    print("\n=== Compiler (cached) ===")
    cached = await compile_now(behaviors, objects, level_name=LEVEL, trigger="eval")
    cached_metrics = cached.get("_metrics") or {}
    print(
        f"cached compile_ms={cached_metrics.get('latency_ms')} "
        f"cache_hit={cached_metrics.get('cache_hit')} "
        f"cost={_fmt_cost(cached_metrics.get('cost_usd'))}"
    )

    print("\n=== Baseline turns (BEHAVIOR_DAG=off) ===")
    baseline = await _play(COMMANDS, dag_on=False)
    print("\n=== DAG turns (BEHAVIOR_DAG=on) ===")
    dag_rows = await _play(COMMANDS, dag_on=True)

    print("\n=== Per-command comparison ===")
    table = []
    base_cost = 0.0
    dag_cost = 0.0
    base_cost_known = True
    dag_cost_known = True
    for base, dag in zip(baseline, dag_rows):
        reduction = 0.0
        if base["prompt_chars"]:
            reduction = 100.0 * (base["prompt_chars"] - dag["prompt_chars"]) / base["prompt_chars"]
        if base["cost_usd"] is None:
            base_cost_known = False
        else:
            base_cost += base["cost_usd"]
        turn_plus_sel = dag["cost_usd"]
        if dag["selector_cost"] is not None and turn_plus_sel is not None:
            turn_plus_sel = turn_plus_sel + dag["selector_cost"]
        if turn_plus_sel is None:
            dag_cost_known = False
        else:
            dag_cost += turn_plus_sel
        table.append([
            base["command"][:42],
            _fmt_ms(base["turn_ms"]),
            _fmt_ms(dag["selector_ms"]),
            _fmt_ms(dag["turn_ms"]),
            str(base["prompt_chars"]),
            str(dag["prompt_chars"]),
            f"{reduction:.1f}%",
            str(dag["cached_tokens"]),
            ",".join(dag["selected"]) or (dag["fallback"] or "-"),
            _fmt_cost(base["cost_usd"]),
            _fmt_cost(dag["selector_cost"]),
            _fmt_cost(dag["cost_usd"]),
        ])
    _print_table(
        [
            "command", "base_ms", "sel_ms", "dag_ms", "base_chars", "dag_chars",
            "shrink", "cached", "selected", "base_cost", "sel_cost", "dag_cost",
        ],
        table,
    )

    compile_cost = cold_metrics.get("cost_usd")
    print("\n=== Summary ===")
    print(f"compiler cold: {_fmt_ms(cold_metrics.get('latency_ms'))} ms  cost={_fmt_cost(compile_cost)}")
    print(f"compiler cached: {_fmt_ms(cached_metrics.get('latency_ms'))} ms  cost={_fmt_cost(cached_metrics.get('cost_usd'))}")
    print(f"baseline turn cost total: {_fmt_cost(base_cost if base_cost_known else None)}")
    dag_total = None
    if dag_cost_known:
        dag_total = dag_cost + (compile_cost or 0.0)
    print(f"DAG turn+selector+cold compile cost: {_fmt_cost(dag_total)}")
    if base_cost_known and dag_total is not None:
        print(f"total cost delta (DAG - baseline): {_fmt_cost(dag_total - base_cost)}")
    else:
        print("total cost delta: null (a model had no price-table entry)")
    print(f"metrics JSONL: {log_path}")


if __name__ == "__main__":
    asyncio.run(main())
