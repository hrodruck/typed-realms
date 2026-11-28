"""
repro_snapshot.py — Turn Repro Snapshots for the Grok Build Tester.

Provides:
- Writing rich, loadable snapshots of a specific turn (Markov state + simulator I/O).
- Loading snapshots back into a GameSession.
- Filename generation with turn + timestamp + command slug.
- Small CLI for human inspection and quick loading experiments.

Snapshots are designed for debugging and "load this exact bad moment" workflows,
not for golden testing or deterministic replay (v1).
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

# Optional: import for type hints only (avoid hard dependency at import time)
# from core.engine.session import GameSession
# from core.engine.orchestrator import TurnOrchestrator


def sanitize_command_slug(command: str, max_len: int = 40) -> str:
    """Turn a command into a filesystem-safe slug."""
    if not command:
        return "no-command"
    # Lowercase, replace non-alphanum with hyphen, collapse multiples
    slug = re.sub(r"[^a-z0-9]+", "-", command.lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "command"


def make_repro_filename(turn: int, command: str, ts: Optional[float] = None) -> str:
    """
    Generate a filename like:
    turn_006_2026-06-01T12-34-56_attack-the-WaterSlime.json
    """
    if ts is None:
        ts = time.time()
    # Filesystem-safe timestamp (no colons)
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    ts_str = dt.strftime("%Y-%m-%dT%H-%M-%S")
    slug = sanitize_command_slug(command)
    return f"turn_{turn:03d}_{ts_str}_{slug}.json"


def get_repros_dir(run_dir: Path) -> Path:
    """Return (and ensure) the repros/ directory for a run."""
    repros = run_dir / "repros"
    repros.mkdir(parents=True, exist_ok=True)
    return repros


def build_snapshot_dict(
    turn: int,
    command: str,
    session,                    # GameSession
    orchestrator,               # TurnOrchestrator
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build the full snapshot dict from current session/orchestrator state.
    This is the canonical shape written to disk.

    The snapshot is designed to contain **all information needed to restore the
    game state** at a particular moment:
    - The full Markov state (objects, grid, behaviors, states)
    - The exact command that was issued
    - The full, untruncated simulator_prompt and simulator_response
      (the player narrative for the turn lives inside simulator_response;
       we deliberately do not duplicate it as a top-level field)
    - level_name and other context

    No data is ever truncated. The grid is always captured in full.
    """
    import copy

    # Deep copy to freeze the state at this exact moment (prevents later mutation)
    state = {
        "objects": copy.deepcopy(session.current_objects),
        "grid": copy.deepcopy(session.current_grid),
        "behaviors": copy.deepcopy(session.current_behaviors),
        "states": copy.deepcopy(session.current_states),
    }

    snapshot = {
        "version": 1,
        "turn": turn,
        "timestamp": time.time(),
        "level_name": session.current_level_name,
        "command": command,
        "state": state,
        # Top-level convenience copies of key restore data (grid is called out explicitly).
        # Note: player_view is no longer duplicated at top level. It lives inside
        # simulator_response (the raw turn output from the simulator LLM).
        "grid": copy.deepcopy(session.current_grid),
        "simulator_prompt": getattr(orchestrator, "_last_prompt_sent", ""),
        "simulator_response": getattr(orchestrator, "_last_response_text", ""),
        "player_state": copy.deepcopy(session.current_states.get("PlayerBody", "")),
        "goal_index": getattr(session, "current_goal_index", None),
        "metadata": {
            "captured_by": extra.get("captured_by", "unknown") if extra else "unknown",
        },
    }

    if extra:
        snapshot["metadata"].update({k: v for k, v in extra.items() if k != "captured_by"})
        if "reasoning_context" in extra:
            snapshot["reasoning_context"] = extra["reasoning_context"]

    return snapshot


def write_repro_snapshot(
    run_dir: Path,
    turn: int,
    command: str,
    session,
    orchestrator,
    extra: Optional[Dict[str, Any]] = None,
) -> Path:
    """
    Write a complete repro snapshot for the current turn into the run's repros/ directory.
    Returns the path to the written file.
    """
    repros_dir = get_repros_dir(run_dir)
    filename = make_repro_filename(turn, command or "unknown", time.time())
    path = repros_dir / filename

    snapshot = build_snapshot_dict(turn, command, session, orchestrator, extra)

    path.write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def write_snapshot_dict(run_dir: Path, snapshot: Dict[str, Any]) -> Path:
    """
    Write a pre-built snapshot dict (e.g. one produced by
    orchestrator.capture_previous_turn_snapshot or capture_last_turn_snapshot).
    Filename is derived from the dict's turn/command/timestamp fields.
    """
    repros_dir = get_repros_dir(run_dir)
    turn = int(snapshot.get("turn", 0))
    command = snapshot.get("command") or "unknown"
    ts = snapshot.get("timestamp")
    filename = make_repro_filename(turn, command, ts)
    path = repros_dir / filename
    path.write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def load_repro_snapshot(path: Path | str) -> Dict[str, Any]:
    """Load and return a snapshot dict from disk. Raises on error."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        # Future-proofing hook
        pass
    return data


# ------------------------------------------------------------------
# Minimal CLI for human convenience
# ------------------------------------------------------------------

def _cmd_inspect(path: str) -> None:
    data = load_repro_snapshot(path)
    print("=== Repro Snapshot ===")
    print(f"Turn: {data.get('turn')}")
    print(f"Command: {data.get('command')}")
    print(f"Level: {data.get('level_name')}")
    print(f"Player state: {data.get('player_state')}")
    print("\n--- Simulator Prompt (truncated) ---")
    prompt = data.get("simulator_prompt", "")
    print(prompt[:800] + ("..." if len(prompt) > 800 else ""))
    print("\n--- Simulator Response (truncated) ---")
    resp = data.get("simulator_response", "")
    print(resp[:800] + ("..." if len(resp) > 800 else ""))
    print(f"\nFile: {path}")


async def _cmd_load(path: str) -> None:
    """Load a snapshot and drop into a tiny interactive session."""
    from core.engine import GameSession, TurnOrchestrator
    from core.levels import LevelRepository
    from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client

    data = load_repro_snapshot(path)

    repo = LevelRepository("levels")
    session = GameSession(repo)
    llm = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)

    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id="repro-snapshot-load")

    # Use the single strict canonical restore path (GameSession).
    # Snapshots store the Markov state under the "state" key.
    state = data.get("state", data) if isinstance(data, dict) else {}
    session.restore_markov_state(state)
    if "level_name" in data:
        session.current_level_name = data["level_name"]

    # Best-effort restore of last prompt/response for debug commands
    orchestrator._last_prompt_sent = data.get("simulator_prompt", "")
    orchestrator._last_response_text = data.get("simulator_response", "")

    print("\n" + "=" * 60)
    print(f"[LOADED SNAPSHOT] Turn {data.get('turn')} — {data.get('command')}")
    print("=" * 60)
    print("Type commands normally. Special: quit / help")
    print("This is a lightweight session started from the snapshot.\n")

    # Prefer legacy top-level player_view, otherwise extract the clean
    # human-visible "Player View" section from the stored full response.
    from core.parser import ResponseParser
    parser = ResponseParser()
    raw_resp = data.get("simulator_response", "") or ""
    view = data.get("player_view") or parser.extract_player_view(raw_resp)

    if view:
        print(view)
        print()
    elif raw_resp:
        # Fallback for debug use: show the full raw trace if no clean view could be extracted
        print(raw_resp)
        print()
    else:
        print("(No view or simulator response recorded in this snapshot.)\n")

    try:
        while True:
            try:
                user_input = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nExiting snapshot session.")
                break

            if not user_input:
                continue
            lower = user_input.lower()
            if lower in ("quit", "exit", "q"):
                break
            if lower in ("help", "?"):
                print("Just type normal game commands. 'quit' to leave.")
                continue

            # Process against the restored state (must await because process_command is async)
            result = await orchestrator.process_command(user_input, use_mock=False)
            print("\n" + result.get("player_view", "(no output)"))
            if result.get("has_ended"):
                print("\n[Session ended]")
                break
    finally:
        # Ensure the LLM client is closed even on KeyboardInterrupt or exceptions
        try:
            await llm.close()
        except Exception:
            pass


def main(argv: Optional[list[str]] = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m core.headless.repro_snapshot",
        description="Inspect or load Turn Repro Snapshots from the Grok Build Tester."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inspect = sub.add_parser("inspect", help="Pretty-print key parts of a snapshot")
    p_inspect.add_argument("path", help="Path to the .json snapshot file")

    p_load = sub.add_parser("load", help="Load snapshot and start a tiny interactive session")
    p_load.add_argument("path", help="Path to the .json snapshot file")

    args = parser.parse_args(argv)

    if args.cmd == "inspect":
        _cmd_inspect(args.path)
    elif args.cmd == "load":
        import asyncio
        asyncio.run(_cmd_load(args.path))


if __name__ == "__main__":
    main()