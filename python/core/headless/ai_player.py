"""
Minimal "AI Player" harness.

A closed-box way to run goal-directed playthroughs powered by an external
LLM (via API) that is given the full goals list + objective recent turns
(the commands taken, the gi numbers the model itself previously declared,
and the actual game outcomes/player views; prior free-text reasonings are
omitted) so it can track goals on its own from the history.

Designed for:
- Easy parallel execution (launch as many independent processes as you want).
- Dynamic per-turn decisions from a powerful model (Grok, Claude, GPT...).
- Sequential goal pursuit from a goals file (one goal per line).
- Full logging of the run (for custom post-processing).
- Recompute support (the model can return meta_action: "recompute").
- The brain receives the complete goals + recent objective history (with harness-accepted gi
  anchors) *plus* the harness's current firm one-at-a-time goal pointer. The model returns
  a goal_index *proposal*; the harness (AgentTester) enforces strictly sequential +0/+1
  advances for reliable metrics and "one goal at a time" behavior. The proposal is still
  recorded for reporting and analysis.

Usage example (single run):
    uv run python -m core.headless.ai_player \
        --goals-file data/goals.txt \
        --max-turns 30 \
        --run-id demo_01 \
        --llm-provider anthropic \
        --model claude-3-5-sonnet-20241022 \
        --api-key $ANTHROPIC_API_KEY

Chess run (xAI brain, default reasoning tier):
    uv run python -m core.headless.ai_player \
        --goals-file data/goals.txt \
        --starting-level 03_chess \
        --max-turns 50 \
        --run-id chess_01 \
        --llm-provider xai \
        --model grok-4.3 \
        --api-key $XAI_API_KEY

Parallel (e.g. 20 instances):
    parallel -j 20 'uv run python -m core.headless.ai_player \
        --goals-file data/goals.txt --max-turns 30 \
        --run-id run_{} --llm-provider ... --api-key ...' ::: $(seq -w 01 20)
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Optional

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator
from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client
from .agent_tester import AgentTester
from .ai_player_client import APILLMClient


DEFAULT_GOALS_FILE = Path(__file__).parent.parent.parent / "data" / "goals.txt"


def _load_goals(path: Optional[Path]) -> list[str]:
    p = path or DEFAULT_GOALS_FILE
    if not p.exists():
        return []
    goals = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            goals.append(line)
    return goals


async def run_one(
    run_dir: Path,
    goals_file: Optional[Path],
    max_turns: int,
    llm_provider: str,
    model: str,
    api_key: str,
    base_url: Optional[str] = None,
    starting_level: Optional[str] = None,
):
    run_dir.mkdir(parents=True, exist_ok=True)

    goals = _load_goals(goals_file)

    repo = LevelRepository("levels")
    session = GameSession(repo)
    # The *game simulator* (updates world state on commands), from LLM_PROVIDER (Celeris Magnus by default).
    simulator = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)

    orchestrator = TurnOrchestrator(session, llm_client=simulator, session_id=run_dir.name)

    # The brain that decides player commands (powerful model via API, current-turn only).
    brain = APILLMClient(
        provider=llm_provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
    )

    tester = AgentTester(
        session=session,
        orchestrator=orchestrator,
        agent_client=brain,
        goals=goals,
        starting_level=starting_level,
    )

    level_display = starting_level or "01_treasure_dungeon (default)"
    print("=== AI Player starting ===")
    print(f"Run dir: {run_dir}")
    print(f"Starting level: {level_display}")
    print(f"Goals: {len(goals)}")
    if goals:
        print(f"First goal: {goals[0]}")
    print(f"Max turns: {max_turns}")
    print("Brain: external LLM via API (current turn only)")
    print("==========================")

    result = await tester.run(max_turns=max_turns)

    # Persist artifacts into run_dir so that later analysis (and similar
    # post-processing) can consume the run exactly like the older agent_runs.
    # This produces: goals.txt, final_report.json, transcript.jsonl,
    # decisions/*.consumed.json, bugs.json, and a human-readable play_log.txt.
    try:
        run_dir.mkdir(parents=True, exist_ok=True)

        # goals.txt (one per line, matching input)
        (run_dir / "goals.txt").write_text("\n".join(goals) + "\n", encoding="utf-8")

        # starting_level.txt (for paper-metrics traceability when using custom levels like chess)
        effective_start = starting_level or "01_treasure_dungeon"
        (run_dir / "starting_level.txt").write_text(effective_start + "\n", encoding="utf-8")

        # final_report.json (augmented with harness metadata)
        final_report = dict(result)  # shallow copy is fine
        final_report.setdefault("final_goal_index", result.get("final_goal_index", 0))
        final_report.setdefault("total_goals", len(goals))
        final_report.setdefault("goals_completed", result.get("final_goal_index", 0))
        final_report["starting_level"] = effective_start
        final_report["run_id"] = run_dir.name
        final_report["max_turns"] = max_turns
        final_report["llm_provider"] = llm_provider
        final_report["model"] = model
        (run_dir / "final_report.json").write_text(
            json.dumps(final_report, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        # transcript.jsonl - shape friendly to later analysis (it does flexible
        # scanning for goal_index, reasoning_from_brain, player_view, command, type)
        transcript_entries = result.get("transcript", [])
        with (run_dir / "transcript.jsonl").open("w", encoding="utf-8") as f:
            for entry in transcript_entries:
                res = entry.get("result") or {}
                turn_label = str(entry.get("turn", ""))
                if turn_label.startswith("start"):
                    t = "start"
                elif entry.get("type") == "recompute" or (isinstance(res, dict) and res.get("type") == "recompute"):
                    t = "recompute"
                elif entry.get("type") == "run_aborted" or (isinstance(res, dict) and res.get("type") == "run_aborted"):
                    t = "run_aborted"
                else:
                    t = "player_turn"

                rec = {
                    "turn": entry.get("turn"),
                    "command": entry.get("command", ""),
                    "reasoning": entry.get("agent_reasoning", ""),
                    "reasoning_from_brain": entry.get("agent_reasoning", ""),
                    "type": t,
                    "player_view": res.get("player_view", "") if isinstance(res, dict) else "",
                    "meta_action": (entry.get("result") or {}).get("meta_action") or entry.get("meta_action"),
                    "game_llm_latency_ms": res.get("game_llm_latency_ms") if isinstance(res, dict) else None,
                }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

        # decisions/NNNNN.consumed.json - emulate the old file-protocol output
        # so count_recomputes + goal progression + heuristic scans work unchanged.
        decisions_dir = run_dir / "decisions"
        decisions_dir.mkdir(exist_ok=True)
        for idx, d in enumerate(result.get("decisions", []), 1):
            rec = {
                "command": d.get("command") or d.get("text") or "",
                "reasoning": d.get("reasoning") or d.get("agent_reasoning") or "",
                "goal_index": d.get("goal_index"),
                "meta_action": d.get("meta_action"),
                "turn": d.get("turn"),
            }
            (decisions_dir / f"{idx:05d}.consumed.json").write_text(
                json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8"
            )

        # bugs.json (empty unless we later surface bugs from the brain decision)
        (run_dir / "bugs.json").write_text("[]\n", encoding="utf-8")

        # play_log.txt - simple human-readable log of the run
        with (run_dir / "play_log.txt").open("w", encoding="utf-8") as f:
            f.write(f"AI Player run: {run_dir.name}\n")
            f.write(f"Provider/model: {llm_provider} / {model}\n")
            f.write(f"Starting level: {effective_start}\n")
            f.write(f"Goals: {len(goals)}\n")
            f.write(f"Turns played: {result.get('turns_played', len(transcript_entries))}\n\n")
            for entry in transcript_entries:
                cmd = entry.get("command", "")
                reason = entry.get("agent_reasoning", "")
                res = entry.get("result") or {}
                view = (res.get("player_view", "") if isinstance(res, dict) else "")[:400].replace("\n", " ")
                f.write(f"> {cmd}\n")
                if reason:
                    f.write(f"  Reasoning: {reason}\n")
                f.write(f"  View: {view}...\n\n")

        print(f"Wrote run artifacts to {run_dir}")
    except Exception as e:
        print(f"[persist] Warning: could not write all artifacts to {run_dir}: {e}")

    print("\n=== AI Player finished ===")
    print(f"Turns played: {result.get('turns_played', '?')}")
    print(f"Final goal index: {result.get('final_goal_index', '?')}")
    print(f"Starting level: {result.get('starting_level', starting_level or '01_treasure_dungeon')}")
    total_l = result.get("total_game_llm_latency_ms")
    avg_l = result.get("avg_game_llm_latency_per_turn_ms")
    if total_l is not None:
        n = result.get("num_game_llm_calls_measured", "?")
        print(f"Total game LLM latency: {total_l} ms (avg {avg_l} ms/turn, n={n})")
    print(f"Output in: {run_dir}")
    print("==========================")

    await brain.close()
    return result


async def main():
    parser = argparse.ArgumentParser(description="AI Player harness (LLM via API, current-turn only, parallel friendly)")
    parser.add_argument("--goals-file", type=Path, default=None, help="Path to goals list (one per line)")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--run-id", type=str, required=True, help="Unique id for this run (used for output dir)")
    parser.add_argument("--output-root", type=Path, default=Path("ai_runs"), help="Where to write run directories")
    parser.add_argument("--llm-provider", default="anthropic", choices=["anthropic", "openai", "grok", "xai"],
                        help="LLM provider for the *brain* (the player decider). xAI/Grok uses default reasoning tier.")
    parser.add_argument("--model", default="claude-3-5-sonnet-20241022", help="Model name for the brain LLM")
    parser.add_argument("--api-key", default=None, help="API key for the brain LLM (or set via env)")
    parser.add_argument("--base-url", default=None, help="Optional custom base URL for the brain LLM")
    parser.add_argument("--starting-level", "--level", default=None,
                        help="Starting level name (e.g. 03_chess, level_stones_1_v2). "
                             "Defaults to 01_treasure_dungeon for backward compatibility.")
    parser.add_argument("--num-runs", type=int, default=1, help="Convenience: run this many sequential instances (different sub-ids)")

    args = parser.parse_args()

    api_key = args.api_key or os.getenv({
        "anthropic": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "grok": "GROK_API_KEY",
        "xai": "XAI_API_KEY",
    }.get(args.llm_provider, "OPENAI_API_KEY"))

    if not api_key:
        raise SystemExit(f"No API key provided for provider {args.llm_provider}. Use --api-key or set the appropriate env var.")

    base = args.output_root
    base.mkdir(parents=True, exist_ok=True)

    for i in range(args.num_runs):
        sub_id = f"{args.run_id}_{i:02d}" if args.num_runs > 1 else args.run_id
        run_dir = base / sub_id
        await run_one(
            run_dir=run_dir,
            goals_file=args.goals_file,
            max_turns=args.max_turns,
            llm_provider=args.llm_provider,
            model=args.model,
            api_key=api_key,
            base_url=args.base_url,
            starting_level=args.starting_level,
        )


if __name__ == "__main__":
    asyncio.run(main())
