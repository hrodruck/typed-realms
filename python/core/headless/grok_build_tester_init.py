"""
Grok Build Tester Init

A small helper that Grok can tell the user to run to set up a complete,
ready-to-go test run directory with all the necessary files.

This is the key piece for Phase C: making the invocation experience smooth.

Typical usage (what Grok will tell the user to run):

    uv run python -m core.headless.grok_build_tester_init \
        --goals-file data/agent_goals.txt \
        --bridge-url http://localhost:8766 \
        --max-turns 50

It will:
- Generate a nice run ID (timestamp + short slug)
- Create <python-project>/agent_runs/<run_id>/
- Copy/write the goals
- Initialize current_goal_index, meta.json, bugs.json, transcript.jsonl, etc.
- Print the exact command to start the actual tester runner
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional

from .paths import (
    AGENT_RUNS_DIR as DEFAULT_AGENT_RUNS_DIR,
    DEFAULT_GOALS_FILE,
)


def generate_run_id(slug: Optional[str] = None) -> str:
    """Generate a unique, readable run id."""
    ts = datetime.now().strftime("%Y-%m-%d_%H%M")
    if slug:
        # sanitize slug
        clean = "".join(c if c.isalnum() or c in "-_" else "_" for c in slug.lower())
        return f"{ts}_{clean[:30]}"
    return ts


def create_run_directory(
    goals_file: Path,
    bridge_url: str,
    run_id: Optional[str] = None,
    max_turns: int = 50,
    base_dir: Path = DEFAULT_AGENT_RUNS_DIR,
) -> Path:
    """
    Creates a fully initialized run directory for the Grok Build Tester.
    Returns the path to the created run directory.
    """
    if not goals_file.exists():
        raise FileNotFoundError(f"Goals file not found: {goals_file}")

    run_id = run_id or generate_run_id(goals_file.stem)
    run_dir = base_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy goals file
    goals_dest = run_dir / "goals.txt"
    shutil.copy2(goals_file, goals_dest)

    # 2. Initialize current_goal_index
    (run_dir / "current_goal_index").write_text("0", encoding="utf-8")

    # 3. Create empty supporting files
    (run_dir / "bugs.json").write_text("[]", encoding="utf-8")
    (run_dir / "transcript.jsonl").write_text("", encoding="utf-8")

    # 4. Write meta.json
    meta = {
        "run_id": run_id,
        "created_at": datetime.now().isoformat(),
        "bridge_url": bridge_url,
        "goals_file": str(goals_file),
        "max_turns": max_turns,
        "phase": "C",
        "description": "Initialized by Grok Build Tester Init",
    }
    (run_dir / "meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    # 5. Create decisions/ + supporting dirs the brain + companion rely on
    (run_dir / "decisions").mkdir(exist_ok=True)
    (run_dir / "logs").mkdir(exist_ok=True)
    (run_dir / "signals").mkdir(exist_ok=True)

    # 6. Create a small README inside the run dir for the human
    readme = run_dir / "README.txt"
    readme.write_text(
        f"""Grok Build Tester Run
=====================

Run ID: {run_id}
Bridge: {bridge_url}
Goals:  {goals_file}

This directory was prepared by Grok for an autonomous test run (file protocol).

HOW THE BRAIN (YOU) DRIVES:
1. Poll these files for state:
   - latest_context.json   (full last_simulator_prompt + response, current_state, last_player_view, goals, bugs, etc.)
   - current_turn_status.json  (look for phase == "awaiting_brain")
   - play_log.txt  (recommended: simple alternating COMMAND + resulting PLAYER VIEW for humans to follow the run)
   - transcript.jsonl
   - current_goal_index
   - next_expected_decision.txt   (the filename the runner wants next)

2. When it is your turn, write ONE decision file:
   Use the exact name returned by:
       python -c "
       from core.headless.grok_file_agent_client import GrokFileAgentClient as C
       print(C.suggest_decision_filename(r'{run_dir}'))
       "
   (or read next_expected_decision.txt; fall back to 1 + max stem of decisions/*.consumed.json + decisions/*.json)
   Write it as decisions/NNNN.json (5-digit zero-padded) containing:
   {{
     "command": "your exact player command here",
     "reasoning": "short explanation (visible in transcript)",
     "goal_index": 0,                // preferred: 0-based index from the full goals list (provided fresh every turn in latest_context). Declare the goal you determine is active based on observed state. Robust against mismatches.
     "advance_goal": false,          // legacy +1; goal_index takes precedence and is recommended
     "meta_action": "recompute" | "snapshot" | "load_snapshot" | "pause" | "abort" | null,
     "bug": {{ ... }} | null,        // structured description when you detect a simulator mistake
     "load_snapshot_path": "..."     // only with the matching meta_action
   }}

3. The runner (grok_file_agent_client process) will:
   - See the file in its poll
   - Rename it to NNNN.consumed.json
   - Feed the command (or handle the meta) to the Mercury simulator
   - Write updated latest_context, current_turn_status, and a new transcript entry
   - Update next_expected_decision.txt

The runner process for this dir must be running (it does the Mercury calls + consumption).
If decisions sit unconsumed after you write them, the runner for this specific run_dir is probably not alive — relaunch it
with the same --run-dir (the robust waiter will now pick up your already-written pending decision on restart).

You can safely delete this run directory when the test completes (final_report.json + mistakes_summary will be here).
""",
        encoding="utf-8"
    )

    return run_dir


def main():
    parser = argparse.ArgumentParser(
        description="Initialize a new Grok Build Tester run (Phase C)"
    )
    parser.add_argument(
        "--goals-file",
        type=Path,
        default=DEFAULT_GOALS_FILE,
        help="Path to the goals file (one goal per line)",
    )
    parser.add_argument(
        "--bridge-url",
        required=True,
        help="URL of the running HTTP bridge (e.g. http://localhost:8766)",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Optional custom run ID. If omitted, one will be generated.",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=50,
        help="Maximum number of turns for this run",
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=DEFAULT_AGENT_RUNS_DIR,
        help="Base directory where runs are stored",
    )

    args = parser.parse_args()

    try:
        run_dir = create_run_directory(
            goals_file=args.goals_file,
            bridge_url=args.bridge_url,
            run_id=args.run_id,
            max_turns=args.max_turns,
            base_dir=args.base_dir,
        )
    except Exception as e:
        print(f"Error initializing run: {e}")
        return 1

    print("\n" + "=" * 70)
    print("GROK BUILD TESTER RUN INITIALIZED")
    print("=" * 70)
    print(f"Run directory : {run_dir}")
    print(f"Goals copied  : {args.goals_file}")
    print(f"Bridge        : {args.bridge_url}")
    print()

    # Companion-driven flow (Phase D): the caller (companion) launches the runner.
    # We no longer tell the human to run a manual command.
    print("Runner will be launched automatically by the Grok Build Tester Companion.")
    print("Grok can immediately begin driving the test by writing decisions/")
    print("into the run directory (the file agent client is already polling).")
    print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
