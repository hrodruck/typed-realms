"""
Headless CLI for Prompt Warrior (human play + agent testing).

Human mode gives you a clean interactive terminal REPL using the real game simulator (LLM_PROVIDER, Celeris Magnus by default).
The simulator narrative is the primary output. Use `goals` for objective tracking if loaded.

Usage examples:

    # Play the game yourself with real LLM
    uv run python -m core.headless.run --mode human

    # Same, with goals visible for context
    uv run python -m core.headless.run --mode human --goals-file data/agent_goals.txt

    # Agent mode (with bridge for remote Grok/Claude control)
    uv run python -m core.headless.run --mode agent --agent-endpoint http://localhost:8766 --max-turns 30

    # Play from start: sync a level library and start at the dungeon that contains one_tool_east
    uv run python -m core.headless.run --mode human --play-from one_tool_east --library my_library.json
"""

import asyncio
import argparse
import os
import sys
import time

# Best effort for Windows consoles when dumping raw simulator responses via "last"
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8:surrogateescape")
from pathlib import Path
from typing import Optional

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator
from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client
from .agent_tester import AgentTester
from .agent_client import HttpAgentClient, BaseAgentClient
from .play_from_start import load_library_file, plan_play_from_start


# ------------------------------------------------------------------
# Small helpers for the human REPL (kept here for easy single-file use)
# ------------------------------------------------------------------

DEFAULT_GOALS_FILE = Path(__file__).parent.parent.parent / "data" / "agent_goals.txt"


def _load_goals(goals_file: Optional[Path]) -> list[str]:
    path = goals_file or DEFAULT_GOALS_FILE
    if not path.exists():
        return []
    goals: list[str] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                goals.append(line)
    return goals


def _print_help():
    print("""
Available commands:
  <normal game command>   e.g. "move north", "go through the exit", "bless the fountain"
  last, debug, prompt     Show the exact last prompt sent to the simulator + raw response
  recompute, undo, r      Re-run the previous command from the backup state (debugging)
  goals                   List all goals + which one is current
  help, ?                 This help text
  quit, exit, q           Leave the game
""")


def _print_last_debug(orchestrator: TurnOrchestrator):
    """Shows the white-box info (exact prompt + raw simulator response)."""
    last_prompt = getattr(orchestrator, "_last_prompt_sent", "")
    last_resp = getattr(orchestrator, "_last_response_text", "")

    print("\n" + "=" * 58)
    print("LAST SIMULATOR TURN (exact data sent to / received from the simulator)")
    print("=" * 58)
    if last_prompt:
        print("\n>>> PROMPT SENT TO THE SIMULATOR:\n")
        print(last_prompt)
    else:
        print("(No prompt recorded yet)")

    print("\n" + "-" * 40)
    if last_resp:
        print("\n>>> RAW RESPONSE FROM THE SIMULATOR:\n")
        print(last_resp)
    else:
        print("(No response recorded yet)")
    print("=" * 58 + "\n")


def _print_goals(goals: list[str], current_idx: int):
    if not goals:
        print("No goals loaded.")
        return
    print("\nGoals (pursued sequentially):")
    for i, g in enumerate(goals):
        marker = " → CURRENT" if i == current_idx else ""
        print(f"  {i+1}. {g}{marker}")
    print()


async def main():
    parser = argparse.ArgumentParser(description="Prompt Warrior Headless Runner")
    parser.add_argument("--mode", choices=["human", "agent"], default="agent")
    parser.add_argument("--max-turns", type=int, default=15)
    parser.add_argument("--goals-file", type=Path, default=None)
    parser.add_argument(
        "--agent-endpoint",
        type=str,
        default=None,
        help="HTTP endpoint for a remote agent (e.g. http://localhost:8766). "
             "If provided, uses HttpAgentClient instead of local LLM.",
    )
    parser.add_argument("--starting-level", "--level", default=None,
                        help="Starting level (e.g. 03_chess). Defaults to 01_treasure_dungeon. "
                             "With --play-from, overrides the chosen dungeon start.")
    parser.add_argument("--play-from", default=None, metavar="LEVEL",
                        help="Play from start: begin at the Entrypoint level whose dungeon contains LEVEL, "
                             "like the editor's Play from start button.")
    parser.add_argument("--library", type=Path, default=None,
                        help="Level library JSON ({name: level}, e.g. the editor's level_library.json) to sync "
                             "into the session first, as the game client does.")
    parser.add_argument("--last-entrypoint", default=None,
                        help="With --play-from: start used when no single dungeon start is found.")
    args = parser.parse_args()

    # Create heavy objects only after we know we're actually running (so --help works without creds)
    repo = LevelRepository("levels")
    session = GameSession(repo)
    # Follows LLM_PROVIDER (Celeris Magnus when unset); needs that provider's API key.
    llm = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)

    sid = f"headless-{args.mode}-{int(time.time())}"
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=sid)

    if args.library or args.play_from:
        library = load_library_file(args.library) if args.library else {}
        if args.play_from:
            plan = plan_play_from_start(
                session, repo, args.play_from, library,
                last_entrypoint=args.last_entrypoint, entrypoint_override=args.starting_level,
            )
            args.starting_level = plan.entrypoint
            print(f"Play from start: {args.play_from} -> starting at {plan.entrypoint} "
                  f"({plan.resolution.reason}; candidates: {', '.join(plan.resolution.candidates) or 'none'})")
            if plan.failed:
                print(f"Library levels that failed to sync: {', '.join(plan.failed)}")
        else:
            from core.api.level_sync import register_library_levels
            _, failed = register_library_levels(session, library)
            if failed:
                print(f"Library levels that failed to sync: {', '.join(failed)}")

    if args.mode == "human":
        goals = _load_goals(args.goals_file)
        goal_idx = 0

        print("\n" + "=" * 60)
        print("PROMPT WARRIOR — HUMAN MODE (real simulator)")
        print("=" * 60)
        print("Type normal commands in plain English.")
        print("Special: last / recompute / goals / help / quit")
        print("=" * 60 + "\n")

        # Start the game with the real simulator
        start_result = await orchestrator.start_run(use_mock=False, starting_level=args.starting_level)
        print("=== INITIAL VIEW ===\n")
        initial_view = start_result.get("player_view", "(no view)")
        print(initial_view)
        last_player_view = initial_view

        turn = 0
        while True:
            try:
                user_input = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nExiting game...")
                break

            if not user_input:
                continue

            lower = user_input.lower()

            # Meta commands
            if lower in ("quit", "exit", "q"):
                break
            if lower in ("help", "?"):
                _print_help()
                continue
            if lower in ("last", "debug", "prompt"):
                _print_last_debug(orchestrator)
                continue
            if lower in ("recompute", "undo", "r"):
                recompute = await orchestrator.recompute_last_turn()
                if "error" in recompute:
                    print(f"[Recompute failed] {recompute['error']}")
                else:
                    print("\n[RECOMPUTED — state restored and re-run]\n")
                    print(recompute.get("player_view", ""))
                continue
            if lower == "goals":
                _print_goals(goals, goal_idx)
                continue

            # === Turn Repro Snapshots (new) ===
            if lower == "snapshot" or lower.startswith("snapshot "):
                note = user_input[8:].strip() if lower.startswith("snapshot ") else ""
                try:
                    from . import repro_snapshot as rs

                    extra = {"captured_by": "human"}
                    if note:
                        extra["reasoning_context"] = note
                    # No player_view in extra: we want a single source of truth inside the
                    # stored simulator_response for that specific previous turn.

                    # Capture the previous completed turn cleanly (post-turn state + the view
                    # that was actually shown for it). This is what "snapshot" means for human play:
                    # save the previous turn you just experienced as a consistent unit.
                    snap = orchestrator.capture_previous_turn_snapshot(
                        # Do not pass player_view here: the stored snapshot for the previous turn
                        # already has the correct one from when that turn completed.
                        # Passing the current last_player_view would be a second (wrong) source of truth.
                        extra=extra,
                    )
                    if snap:
                        # Meta-command: we are still on the current turn.
                        # The "previous turn" is therefore (current turn - 1).
                        # Example: after seeing Turn 3 results, typing snapshot (meta)
                        # should produce a snapshot for Turn 2.
                        snap["turn"] = max(0, turn - 1)
                        path = rs.write_snapshot_dict(run_dir=Path("."), snapshot=snap)
                    else:
                        # Very first snapshot before any turn completed — fall back to live current
                        path = rs.write_repro_snapshot(
                            run_dir=Path("."),
                            turn=turn,
                            command="(manual human snapshot)",
                            session=session,
                            orchestrator=orchestrator,
                            extra=extra,
                        )
                    print(f"\n[SNAPSHOT SAVED] {path}")
                except Exception as e:
                    print(f"[Snapshot failed] {e}")
                continue

            if lower.startswith("load "):
                load_path = user_input[5:].strip()
                if not load_path:
                    print("Usage: load <path-to-snapshot.json>")
                    continue
                try:
                    from . import repro_snapshot as rs
                    data = rs.load_repro_snapshot(load_path)
                    # Use the single strict canonical restore path.
                    # Extract inner state (snapshots contain both top-level convenience
                    # copies and the nested "state" object). Pass only the state part.
                    state = data.get("state", data) if isinstance(data, dict) else {}
                    session.restore_markov_state(state)
                    if "level_name" in data:
                        session.current_level_name = data["level_name"]
                    orchestrator._last_prompt_sent = data.get("simulator_prompt", "")
                    orchestrator._last_response_text = data.get("simulator_response", "")

                    # Clear stale recompute backup so a subsequent `snapshot` captures the loaded state
                    # as the new "current" (no misleading "previous turn" from before the load).
                    session.clear_recompute_backup()

                    # After loading a snapshot, treat the loaded state as the new "last completed turn".
                    # Clear the penultimate so the next human `snapshot` will cleanly represent
                    # this loaded world as the previous turn the player wants to preserve.
                    orchestrator._last_completed_turn_snapshot = data
                    orchestrator._penultimate_turn_snapshot = None

                    print("\n" + "=" * 60)
                    print(f"[LOADED SNAPSHOT] Turn {data.get('turn')} — {data.get('command')}")
                    print("=" * 60)

                    # Prefer legacy top-level player_view (old snapshots), otherwise extract
                    # the clean human-visible section from the full simulator_response.
                    from ..parser import ResponseParser
                    parser = ResponseParser()
                    raw_resp = data.get("simulator_response", "") or ""
                    view = data.get("player_view") or parser.extract_player_view(raw_resp)

                    if view:
                        print(view)
                        print()
                    elif raw_resp:
                        print(raw_resp)
                        print()
                    else:
                        print("(No view or simulator response recorded in this snapshot.)\n")

                    # Make the loaded view available for `last` and future snapshot hygiene
                    last_player_view = view or raw_resp or data.get("player_view", "")
                except Exception as e:
                    print(f"[Load snapshot failed] {e}")
                continue

            # Real game turn
            turn += 1
            print(f"\n[Turn {turn}] You: {user_input}")
            result = await orchestrator.process_command(user_input, use_mock=False)

            last_player_view = result.get("player_view", "(no narrative)")
            print("\n" + last_player_view)

            if result.get("new_level"):
                print(f"\n*** LEVEL TRANSITION → {result['new_level']} ***")

            if result.get("has_ended"):
                if result.get("has_won"):
                    print("\n🎉 YOU WON THE GAME!")
                elif result.get("has_lost"):
                    print("\n💀 GAME OVER")
                else:
                    print("\n[Run ended]")
                break

        print("\nThanks for playing. Session ended.")

    elif args.mode == "agent":
        # Choose agent client
        if args.agent_endpoint:
            print(f"Using remote agent bridge at: {args.agent_endpoint}")
            agent_client: BaseAgentClient = HttpAgentClient(args.agent_endpoint)
        else:
            print("Using the local simulator LLM as the agent brain.")
            agent_client = llm  # fallback: treat the simulator client as a simple agent for now

        tester = AgentTester(
            session=session,
            orchestrator=orchestrator,
            agent_client=agent_client,
            goals_file=args.goals_file,
            starting_level=args.starting_level,
        )
        report = await tester.run(max_turns=args.max_turns)

        print("\n=== FINAL REPORT ===")
        print(f"Turns played: {report['turns_played']}")
        print(f"Final level: {report['final_level']}")
        print(f"Issues found: {len(report['issues'])}")
        for issue in report["issues"]:
            print(f"  - {issue}")

        if hasattr(agent_client, "close"):
            await agent_client.close()

    await llm.close()


if __name__ == "__main__":
    asyncio.run(main())
