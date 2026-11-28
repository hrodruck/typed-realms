"""
Grok File Agent Client

This implements BaseAgentClient using a file-based protocol.

It is the core piece that lets Grok (in a Grok Build session) act as the
brain for a test run by reading and writing files.

This keeps Grok-specific behavior completely separate from the game engine,
the bridge, and the generic AgentTester.

Usage (typical):
    client = GrokFileAgentClient(run_dir=Path("agent_runs/my_run_001"))
    tester = AgentTester(..., agent_client=client)
    await tester.run(...)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .agent_client import BaseAgentClient
from .paths import LAST_STATE_NAME


def _safe_print(*args, **kwargs) -> None:
    """
    Print that is guaranteed never to raise UnicodeEncodeError on Windows
    (cp1252 console) when LLM output contains fancy characters (U+2011, curly
    quotes, ≥, etc.).
    Falls back to UTF-8 bytes written directly to stdout.buffer.
    """
    try:
        print(*args, **kwargs)
    except UnicodeEncodeError:
        try:
            text = " ".join(str(a) for a in args)
            # Always end with newline unless flush or end= was overridden
            end = kwargs.get("end", "\n")
            data = (text + end).encode("utf-8", errors="replace")
            sys.stdout.buffer.write(data)
            if kwargs.get("flush", True):
                sys.stdout.flush()
        except Exception:
            # Last-ditch: do nothing rather than crash the test run
            pass


class GrokFileAgentClient(BaseAgentClient):
    """
    An agent client that communicates with an external brain (primarily Grok Build)
    via a directory of files instead of HTTP or a direct LLM call.

    Phase A behavior:
    - On each decision request, writes the full rich context (including the exact
      last_simulator_prompt and last_simulator_response) to latest_context.json.
    - Polls the decisions/ directory for a decision file written by the external brain.
    - Returns the command + reasoning from that file.
    """

    def __init__(
        self,
        run_dir: Path,
        poll_interval: float = 0.5,
        timeout: float = 1800.0,  # 30 minutes max wait per decision (long-lived runners via companion or tolerant direct use for paper tests)
    ):
        self.run_dir = Path(run_dir).resolve()
        self.poll_interval = poll_interval
        self.timeout = timeout

        self.decisions_dir = self.run_dir / "decisions"
        self.latest_context_path = self.run_dir / "latest_context.json"
        self.current_goal_index_path = self.run_dir / "current_goal_index"

        self._ensure_directories()
        self._decision_counter = 0
        self._last_handled_decision_num: int = -1  # makes restarts + late-written decisions robust to consume

    def _ensure_directories(self) -> None:
        self.decisions_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)

    async def decide_next_action(
        self,
        current_state: Dict[str, Any],
        last_simulator_prompt: str,
        last_simulator_response: str,
        goals: List[str],
        transcript: List[Dict[str, Any]],
        current_goal_index: int = 0,
    ) -> Dict[str, Any]:
        """
        Called by AgentTester when the game needs a decision.

        Writes rich context (including the full untruncated simulator prompt/response)
        and waits for a decision file to appear.
        """
        self._write_current_goal_index(current_goal_index)

        # Phase B: richer context for Grok
        recent_transcript = transcript[-8:] if transcript else []

        # Best-effort: surface the last player-visible narrative so the brain
        # doesn't have to parse giant simulator responses or hunt through transcript.
        last_player_view = ""
        try:
            transcript_path = self.run_dir / "transcript.jsonl"
            if transcript_path.exists():
                lines = transcript_path.read_text(encoding="utf-8").strip().splitlines()
                for line in reversed(lines):
                    if line.strip():
                        entry = json.loads(line)
                        if entry.get("player_view"):
                            last_player_view = entry["player_view"]
                            break
        except Exception:
            pass

        context = {
            "current_state": current_state,
            "last_simulator_prompt": last_simulator_prompt,
            "last_simulator_response": last_simulator_response,
            "goals": goals,
            "current_goal_index": current_goal_index,
            "current_goal": goals[current_goal_index] if current_goal_index < len(goals) else None,
            "recent_transcript": recent_transcript,
            "bugs": self._load_existing_bugs(),
            "last_player_view": last_player_view,
            "timestamp": time.time(),
        }

        # Write the rich context so Grok can read everything it needs
        self.latest_context_path.write_text(
            json.dumps(context, indent=2, ensure_ascii=False),
            encoding="utf-8"
        )

        _safe_print(f"[GrokFileAgentClient] Wrote context to {self.latest_context_path}")
        _safe_print(f"[GrokFileAgentClient] Waiting for decision in {self.decisions_dir} ...")

        decision = self._wait_for_next_decision()

        _safe_print(f"[GrokFileAgentClient] Received decision: {decision.get('command')}")

        # Handle bug reporting from Grok (Phase B)
        if "bug" in decision and decision["bug"]:
            self._append_bug(decision["bug"])

        return {
            "command": decision.get("command", "wait"),
            "reasoning": decision.get("reasoning", ""),
            "issues": decision.get("issues", []),
            "goal_progress": decision.get("goal_progress"),
            # Phase B extensions - Grok can request these
            "advance_goal": bool(decision.get("advance_goal", False)),
            "meta_action": decision.get("meta_action"),  # e.g. "recompute", "pause", "abort", "snapshot"
            "bug": decision.get("bug"),  # structured bug if included this turn
        }

    def _write_current_goal_index(self, index: int) -> None:
        self.current_goal_index_path.write_text(str(index), encoding="utf-8")

    def _append_bug(self, bug: Dict[str, Any]) -> None:
        """Append a structured bug report written by Grok."""
        bugs_path = self.run_dir / "bugs.json"

        if bugs_path.exists():
            try:
                existing = json.loads(bugs_path.read_text(encoding="utf-8"))
            except Exception:
                existing = []
        else:
            existing = []

        # Add timestamp if not present
        if "timestamp" not in bug:
            bug["timestamp"] = time.time()

        existing.append(bug)
        bugs_path.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False),
            encoding="utf-8"
        )
        _safe_print(f"[GrokFileAgentClient] Bug recorded: {bug.get('title', bug.get('description', 'unknown'))}")

    def _load_existing_bugs(self) -> List[Dict[str, Any]]:
        bugs_path = self.run_dir / "bugs.json"
        if not bugs_path.exists():
            return []
        try:
            return json.loads(bugs_path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _get_last_handled_from_disk(self) -> int:
        """Seed what we have already processed by scanning .consumed files + the hint.
        This is what makes a fresh runner process (after relaunch, sweep, or previous
        decision timeout) able to immediately pick up a decision the brain wrote for the
        dead/stalled previous runner instance.
        """
        max_n = -1
        for f in self.decisions_dir.glob("*.consumed.json"):
            try:
                max_n = max(max_n, int(f.stem))
            except ValueError:
                continue
        hint_path = self.run_dir / "next_expected_decision.txt"
        if hint_path.exists():
            try:
                txt = hint_path.read_text(encoding="utf-8").strip()
                if txt.endswith(".json"):
                    hinted = int(txt[:-5])
                    max_n = max(max_n, hinted - 1)
            except Exception:
                pass
        return max_n

    @staticmethod
    def suggest_decision_filename(run_dir: Path) -> str:
        """For external brains, subagents, or your PowerShell sweep scripts:
        returns the exact zero-padded filename (e.g. '00007.json') that the *next*
        decision file should be written under.

        Usage from a brain or one-liner:
            next_name = GrokFileAgentClient.suggest_decision_filename(run_dir)
            (run_dir / "decisions" / next_name).write_text(json.dumps({...}), encoding="utf-8")

        Priority order:
          1. The value in next_expected_decision.txt (authoritative, written by runner after consume)
          2. 1 + the highest stem number among any *.json / *.consumed.json present
        """
        run_dir = Path(run_dir).resolve()
        ddir = run_dir / "decisions"
        ddir.mkdir(exist_ok=True)

        hint_path = run_dir / "next_expected_decision.txt"
        if hint_path.exists():
            try:
                txt = hint_path.read_text(encoding="utf-8").strip()
                if txt.endswith(".json"):
                    int(txt[:-5])  # validate
                    return txt
            except Exception:
                pass

        # Fallback: 1 + max existing
        max_n = 0
        for pat in ("*.json", "*.consumed.json"):
            for f in ddir.glob(pat):
                try:
                    max_n = max(max_n, int(f.stem))
                except ValueError:
                    continue
        return f"{max_n + 1:05d}.json"

    def _wait_for_next_decision(self) -> Dict[str, Any]:
        """Poll for the next decision file written by the external brain (Grok).

        ROBUST RESTART-SAFE VERSION (the main fix for "decisions not being consumed"):
        - Every poll iteration we compute the absolute highest unconsumed NNNN.json
          whose stem number is > _last_handled_decision_num.
        - We seed _last_handled from disk (.consumed + next_expected hint) on entry.
        - Consequence: after you kill + Start-Process a new runner (the common
          pattern for the 10 parallel paper runs), any decision the brain already
          wrote will be found and renamed to .consumed on the very next poll.
        - Old "only files that appeared after this exact wait started" behavior
          is gone for the main path (it was the source of the stuck pending files).
        - With companion-managed runners (recommended for sequential paper tests)
          the long default timeout (1800s) means far fewer artificial kills.
        """
        start_time = time.time()
        signals_dir = self.run_dir / "signals"
        signals_dir.mkdir(exist_ok=True)

        # Seed from disk (critical for post-relaunch consumption of pending decisions)
        if self._last_handled_decision_num < 0:
            self._last_handled_decision_num = self._get_last_handled_from_disk()

        # For a friendly log message only
        initial_highest_pending = None
        try:
            cands = []
            for f in self.decisions_dir.glob("*.json"):
                if f.name.endswith((".consumed.json", ".tmp")):
                    continue
                try:
                    n = int(f.stem)
                    if n > self._last_handled_decision_num:
                        cands.append((n, f))
                except ValueError:
                    continue
            if cands:
                initial_highest_pending = max(cands, key=lambda x: x[0])[1]
        except Exception:
            pass

        while True:
            # --- Side-channel signals (unchanged behavior) ---
            signal_file = signals_dir / "recompute"
            if signal_file.exists():
                try:
                    signal_file.unlink()
                    print("[GrokFileAgentClient] External recompute signal received.")
                    return {"command": "", "reasoning": "External recompute signal from brain", "meta_action": "recompute"}
                except Exception:
                    pass

            snap_file = signals_dir / "snapshot"
            if snap_file.exists():
                try:
                    snap_file.unlink()
                    print("[GrokFileAgentClient] External snapshot signal received.")
                    return {"command": "", "reasoning": "Explicit snapshot requested via signal", "meta_action": "snapshot"}
                except Exception:
                    pass

            load_file = signals_dir / "load_snapshot"
            if load_file.exists():
                try:
                    payload = {}
                    try:
                        payload = json.loads(load_file.read_text(encoding="utf-8"))
                    except Exception:
                        pass
                    load_file.unlink()
                    snap_path = payload.get("path") or payload.get("snapshot")
                    print(f"[GrokFileAgentClient] External load_snapshot signal received for {snap_path}")
                    return {
                        "command": "",
                        "reasoning": f"Load snapshot requested: {snap_path}",
                        "meta_action": "load_snapshot",
                        "load_snapshot_path": snap_path,
                    }
                except Exception:
                    pass

            abort_file = signals_dir / "abort_turn"
            if abort_file.exists():
                try:
                    abort_file.unlink()
                    print("[GrokFileAgentClient] External abort signal received.")
                    return {"command": "wait", "reasoning": "External abort signal", "meta_action": "pause"}
                except Exception:
                    pass

            # --- The robust consumption scan (replaces the old last_seen / new_files logic) ---
            candidates = []
            for f in self.decisions_dir.glob("*.json"):
                if f.name.endswith((".consumed.json", ".tmp")):
                    continue
                try:
                    n = int(f.stem)
                    if n > self._last_handled_decision_num:
                        candidates.append((n, f))
                except ValueError:
                    continue

            if candidates:
                n, decision_file = max(candidates, key=lambda x: x[0])
                try:
                    data = json.loads(decision_file.read_text(encoding="utf-8"))
                    consumed = decision_file.with_suffix(".consumed.json")
                    decision_file.rename(consumed)

                    self._last_handled_decision_num = n

                    next_num = n + 1
                    hint = f"{next_num:05d}.json"
                    (self.run_dir / "next_expected_decision.txt").write_text(hint, encoding="utf-8")

                    if initial_highest_pending and decision_file.name == initial_highest_pending.name:
                        print(f"[GrokFileAgentClient] Recovered and consumed pre-existing pending decision "
                              f"{decision_file.name} (brain wrote it for a previous runner instance or "
                              f"between relaunches / after a timeout).")
                    else:
                        print(f"[GrokFileAgentClient] Consumed decision {decision_file.name}")

                    return data
                except Exception as e:
                    print(f"[GrokFileAgentClient] Failed to read/rename decision {decision_file}: {e}")
                    # Leave last_handled alone; the file might be partially written or Windows-locked briefly.
                    pass

            if time.time() - start_time > self.timeout:
                print("[GrokFileAgentClient] Timeout waiting for decision. Returning 'wait'.")
                return {"command": "wait", "reasoning": "Timeout waiting for Grok decision"}

            time.sleep(self.poll_interval)

    async def close(self):
        pass


# ------------------------------------------------------------------
# Observability helpers (directly address the "brain goes blind during
# slow turns" and "weak initial state" feedback).
# These write small, frequently-updated status files that the external
# brain (Grok) can poll without depending on the (often undrained) stdout.
# ------------------------------------------------------------------

def _atomic_write_text(target: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Best-effort atomic write (tmp + replace) with direct fallback.
    Never raises. Cleans conventional stale .tmp first. Used for
    current_turn_status.json and last_state.json (Windows robustness
    for the harness bug where Permission denied on .tmp could kill runs).
    """
    tmp = target.with_suffix(".tmp")
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        tmp.write_text(text, encoding=encoding)
        tmp.replace(target)
        return
    except Exception:
        pass  # fall through to direct fallback
    try:
        target.write_text(text, encoding=encoding)
    except Exception:
        pass  # observability / resume data is best-effort; do not kill run


def _write_turn_status(
    run_dir: Path,
    turn: int,
    goal_index: int,
    phase: str,
    command: Optional[str] = None,
    started_at: Optional[float] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Write a lightweight live status file so the brain has signal while
    a mercury-3 call is in progress.
    """
    status_path = run_dir / "current_turn_status.json"
    data = {
        "turn": turn,
        "goal_index": goal_index,
        "phase": phase,  # e.g. "awaiting_brain", "calling_simulator_llm", "parsing", "applying", "complete"
        "command": command,
        "started_at": started_at or time.time(),
        "updated_at": time.time(),
    }
    if extra:
        data.update(extra)

    text = json.dumps(data, indent=2, ensure_ascii=False)
    _atomic_write_text(status_path, text, encoding="utf-8")


def _append_transcript_entry(run_dir: Path, entry: Dict[str, Any]) -> None:
    """Append a structured turn record to transcript.jsonl.
    The file-runner path now actually populates this (was previously empty).
    """
    path = run_dir / "transcript.jsonl"
    entry = dict(entry)  # copy
    if "timestamp" not in entry:
        entry["timestamp"] = time.time()
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(line)


def _append_play_log(run_dir: Path, text: str) -> None:
    """Append a simple human-readable running log of commands and the resulting
    player views (narratives). This produces an easy-to-skim alternating record
    for humans (or the driving brain) to follow the session without parsing
    JSONL or giant context files.
    """
    path = run_dir / "play_log.txt"
    if not text.endswith("\n"):
        text += "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(text)


def _write_initial_rich_context(
    run_dir: Path,
    start_result: Dict[str, Any],
    goals: List[str],
    current_goal_index: int,
    orchestrator: Any,  # has _last_prompt_sent / _last_response_text
) -> None:
    """Give the brain a proper opening state instead of empty transcript + '{}'.
    This is written immediately after start_run, before any decisions.
    """
    context = {
        "current_state": {
            "current_level": start_result.get("current_level", "initial"),
            "objects": start_result.get("objects", []),
            "player_state": start_result.get("player_state"),
        },
        "last_simulator_prompt": getattr(orchestrator, "_last_prompt_sent", ""),
        "last_simulator_response": getattr(orchestrator, "_last_response_text", start_result.get("raw_response", "{}")),
        "goals": goals,
        "current_goal_index": current_goal_index,
        "current_goal": goals[current_goal_index] if current_goal_index < len(goals) else None,
        "recent_transcript": [],
        "bugs": [],
        "player_view": start_result.get("player_view", ""),
        "opening_narrative": start_result.get("player_view", "")[:800],
        "timestamp": time.time(),
        "is_initial": True,
    }

    (run_dir / "latest_context.json").write_text(
        json.dumps(context, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )
    _safe_print("[GrokFileAgentClient] Wrote rich initial context (with real opening player_view)")


def _write_resumed_rich_context(
    run_dir: Path,
    snapshot: Dict[str, Any],
    goals: List[str],
    current_goal_index: int,
    orchestrator: Any,
) -> None:
    """Write a rich context after a successful resume from last_state so the
    brain immediately sees the restored world (analogous to the fresh-start
    _write_initial_rich_context).
    """
    context = {
        "current_state": {
            "current_level": snapshot.get("level_name", "resumed"),
            "objects": list(snapshot.get("state", {}).get("objects", {}).keys()),
            "player_state": snapshot.get("player_state"),
        },
        "last_simulator_prompt": snapshot.get("simulator_prompt", "") or getattr(orchestrator, "_last_prompt_sent", ""),
        "last_simulator_response": snapshot.get("simulator_response", "") or getattr(orchestrator, "_last_response_text", ""),
        "goals": goals,
        "current_goal_index": current_goal_index,
        "current_goal": goals[current_goal_index] if current_goal_index < len(goals) else None,
        "recent_transcript": [],
        "bugs": [],
        "player_view": snapshot.get("player_view") or snapshot.get("simulator_response", "")[:800],
        "timestamp": time.time(),
        "is_resumed": True,
        "resumed_from_turn": snapshot.get("turn"),
    }

    (run_dir / "latest_context.json").write_text(
        json.dumps(context, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )
    _safe_print("[GrokFileAgentClient] Wrote rich resumed context (restored world view)")


def _save_last_state(
    run_dir: Path,
    turn: int,
    command: str,
    session: Any,
    orchestrator: Any,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist the current Markov state (plus simulator I/O) so a later
    relaunch of the *same* --run-dir can restore the world instead of resetting
    to the fountain. Uses the same snapshot shape as repros for reuse of the
    load/restore paths.
    """
    from . import repro_snapshot as rs

    try:
        snap = rs.build_snapshot_dict(turn, command or "unknown", session, orchestrator, extra)
        target = run_dir / LAST_STATE_NAME
        text = json.dumps(snap, indent=2, ensure_ascii=False)
        _atomic_write_text(target, text, encoding="utf-8")
    except Exception as e:
        _safe_print(f"[Grok Build Tester] WARNING: failed to save last_state: {e}")


# ------------------------------------------------------------------
# Convenience runner for Phase A / early use
# ------------------------------------------------------------------

async def run_grok_build_tester(
    bridge_url: str,
    run_dir: Path,
    goals_file: Optional[Path] = None,
    max_turns: int = 30,
    poll_interval: float = 0.5,
    decision_timeout: float = 1800.0,
) -> None:
    """
    Phase B runner for Grok Build Tester.

    Supports:
    - advance_goal from Grok decisions
    - meta_action: "recompute"
    - Structured bug reporting from Grok
    """
    from core.engine import GameSession, TurnOrchestrator
    from core.levels import LevelRepository
    from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client

    _safe_print(f"[Grok Build Tester] Starting with run_dir = {run_dir}")
    _safe_print(f"[Grok Build Tester] Bridge: {bridge_url}")

    repo = LevelRepository("levels")
    session = GameSession(repo)
    llm = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)

    # Descriptive session id so LLM interaction logs land in llm_logs/agent-<runname>/
    # alongside the existing transcript.jsonl, decisions/, repros/, etc.
    sid = f"agent-{run_dir.name}"
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=sid)
    file_client = GrokFileAgentClient(run_dir=run_dir, poll_interval=poll_interval, timeout=decision_timeout)

    # Load goals for this run
    goals = []
    if goals_file and goals_file.exists():
        with open(goals_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    goals.append(line)
    elif (run_dir / "goals.txt").exists():
        with open(run_dir / "goals.txt", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    goals.append(line)

    current_goal_index = 0
    if (run_dir / "current_goal_index").exists():
        try:
            current_goal_index = int((run_dir / "current_goal_index").read_text().strip())
        except Exception:
            pass

    _safe_print(f"[Grok Build Tester] Loaded {len(goals)} goals. Starting at goal #{current_goal_index}")

    # Ensure directories the brain and companion expect
    (run_dir / "logs").mkdir(exist_ok=True)
    (run_dir / "signals").mkdir(exist_ok=True)

    # Early cleanup of any stale status .tmp (prevents the Permission denied on
    # current_turn_status.tmp that killed run 01 on first calling_simulator_llm
    # status write). Good for fresh starts and especially re-launches/resumes
    # of the same --run-dir.
    try:
        (run_dir / "current_turn_status.tmp").unlink(missing_ok=True)
    except Exception:
        pass

    # ------------------------------------------------------------------
    # Stable resume support (new): if a last_state.json from a prior run of
    # this exact --run-dir exists, restore the Markov world instead of
    # resetting to the initial fountain. This makes relaunch after tool
    # bg-task kills (legacy direct launches) / long decision timeouts / user
    # stops / companion restart seamless for the game state.
    # The brain still drives via the normal file protocol and sees a
    # continuous latest_context + transcript.
    # ------------------------------------------------------------------
    resumed = False
    try:
        from . import repro_snapshot as rs
        last_path = run_dir / LAST_STATE_NAME
        if last_path.exists():
            data = rs.load_repro_snapshot(last_path)
            state = data.get("state", data) if isinstance(data, dict) else {}
            if state:
                orchestrator.restore_from_snapshot(data)
                if "level_name" in data:
                    session.current_level_name = data["level_name"]
                # Mirror load hygiene from the load_snapshot meta path and human "load"
                session.clear_recompute_backup()
                orchestrator._last_completed_turn_snapshot = data
                orchestrator._penultimate_turn_snapshot = None
                # Restore turn accounting best-effort
                try:
                    last_completed_turn = int(data.get("turn", 0))
                except Exception:
                    last_completed_turn = 0
                _safe_print(f"[Grok Build Tester] RESUMED from last_state (turn ~{last_completed_turn}, goal #{current_goal_index})")
                # Write a resumed context so the brain sees the restored view immediately
                _write_resumed_rich_context(run_dir, data, goals, current_goal_index, orchestrator)
                _append_transcript_entry(run_dir, {
                    "turn": last_completed_turn,
                    "type": "resumed",
                    "player_view": data.get("player_view") or data.get("simulator_response", "")[:400],
                    "goal_index": current_goal_index,
                })
                # Human running log
                restored_view = data.get("player_view") or data.get("simulator_response", "") or "(restored state)"
                _append_play_log(run_dir, f"=== RESUMED (turn ~{last_completed_turn}, goal {current_goal_index}) ===\n{restored_view}\n")
                resumed = True
    except Exception as e:
        _safe_print(f"[Grok Build Tester] WARNING: resume from last_state failed, falling back to fresh start: {e}")

    if not resumed:
        # Start the game (fresh)
        start_result = await orchestrator.start_run(use_mock=False)
        _safe_print("\n=== GAME STARTED ===")
        _safe_print(start_result.get("player_view", "")[:400])

        # === rich initial context so the brain doesn't start blind ===
        _write_initial_rich_context(run_dir, start_result, goals, current_goal_index, orchestrator)
        _append_transcript_entry(run_dir, {
            "turn": 0,
            "type": "game_start",
            "player_view": start_result.get("player_view", ""),
            "simulator_response": getattr(orchestrator, "_last_response_text", ""),
            "goal_index": current_goal_index,
        })
        # Human running log: opening narrative
        opening_view = start_result.get("player_view", "")
        goal_note = f" (goal {current_goal_index})" if goals else ""
        _append_play_log(run_dir, f"=== GAME START{goal_note} ===\n{opening_view}\n")
        last_completed_turn = 0
    else:
        # For resumed runs we still want a clean "last view" for the first decide
        start_result = {"player_view": getattr(orchestrator, "_last_response_text", "")[:400] or "RESUMED"}
        last_completed_turn = 0  # will be overwritten from the snapshot in the loop context

    turn = 0
    # Ensure last_completed_turn is always bound for auto-snapshot bookkeeping
    if "last_completed_turn" not in dir():
        last_completed_turn = 0
    try:
        while turn < max_turns:
            if current_goal_index >= len(goals):
                _safe_print("\n=== ALL GOALS COMPLETED ===")
                _append_play_log(run_dir, "\n=== ALL GOALS COMPLETED ===\n")
                break

            current_goal = goals[current_goal_index] if goals else None
            _safe_print(f"\n[Turn {turn+1}] Pursuing goal #{current_goal_index}: {current_goal}")

            # === NEW: status before we even ask the brain (liveness signal) ===
            _write_turn_status(run_dir, turn + 1, current_goal_index, "awaiting_brain", None, time.time())

            # Ask Grok (via files) what to do
            agent_decision = await file_client.decide_next_action(
                current_state={
                    "current_level": session.current_level_name,
                    "objects": list(session.current_objects.keys()),
                    "player_state": session.current_states.get("PlayerBody"),
                },
                last_simulator_prompt=getattr(orchestrator, "_last_prompt_sent", ""),
                last_simulator_response=getattr(orchestrator, "_last_response_text", ""),
                goals=goals,
                transcript=[],  # We rely on files for full history (now also appended below)
                current_goal_index=current_goal_index,
            )

            command = agent_decision.get("command", "wait")
            reasoning = agent_decision.get("reasoning", "")
            meta_action = agent_decision.get("meta_action")
            advance_goal = agent_decision.get("advance_goal", False)
            bug = agent_decision.get("bug")

            _safe_print(f"  Grok decides: {command}")
            _safe_print(f"  Reasoning: {reasoning[:200]}...")

            # Auto-capture repro snapshot when the brain reports a bug.
            # The bug report refers to the *previous* turn (the one whose result the brain
            # just saw and objected to). We use the exact same human-style previous-turn
            # capture as the `snapshot` meta-command in human mode (capture_previous_turn_snapshot
            # from the penultimate post-turn stored snapshot, not the recompute backup path).
            if bug:
                try:
                    from . import repro_snapshot as rs
                    extra = {
                        "captured_by": "brain",
                        "associated_bug_title": bug.get("title", ""),
                        "bug": bug,
                    }
                    snap = orchestrator.capture_previous_turn_snapshot(extra=extra)
                    if snap:
                        # Match human adjustment: the snapshot represents the turn before the
                        # most recent completed turn the brain has seen.
                        snap_turn = last_completed_turn or (turn + 1)
                        snap["turn"] = max(0, snap_turn - 1)
                        snap_path = rs.write_snapshot_dict(run_dir=run_dir, snapshot=snap)
                        _safe_print(f"  [AUTO-SNAPSHOT on bug] {snap_path.name}")
                    else:
                        _safe_print("  [AUTO-SNAPSHOT on bug SKIPPED] No previous turn snapshot available (human-style previous-turn policy).")
                except Exception as e:
                    _safe_print(f"  [Auto-snapshot on bug failed] {e}")

            # Goal selection from brain (robust approach): the agent receives the *full* goals list
            # in every context and is expected to inspect game state (player_view, inventory, position,
            # transcript) and declare the appropriate active goal index (0-based). The runner
            # now enforces *strictly one goal at a time* (+0 stay or +1 only). Larger jumps and
            # regressions are ignored. "goal_index" takes precedence. Falls back to legacy
            # advance_goal (+1) for compatibility.
            goal_index_declared = agent_decision.get("goal_index")
            if goal_index_declared is not None:
                try:
                    new_idx = int(goal_index_declared)
                    if 0 <= new_idx < len(goals):
                        if new_idx == current_goal_index + 1:
                            current_goal_index = new_idx
                            (run_dir / "current_goal_index").write_text(str(current_goal_index), encoding="utf-8")
                            _safe_print(f"  [Grok] Advanced to goal_index #{current_goal_index} (of {len(goals)})")
                        elif new_idx == current_goal_index:
                            pass  # stay on current (no file write needed)
                        else:
                            _safe_print(f"  [Grok] Ignored out-of-sequence goal_index {new_idx} (current={current_goal_index}; only +0/+1 allowed)")
                    else:
                        _safe_print(f"  [Grok] Ignored out-of-range goal_index {new_idx} (have {len(goals)} goals)")
                except (ValueError, TypeError):
                    _safe_print(f"  [Grok] Ignored non-integer goal_index value: {goal_index_declared}")
            elif advance_goal and current_goal_index < len(goals):
                # Legacy path (still works, effectively +1)
                current_goal_index += 1
                (run_dir / "current_goal_index").write_text(str(current_goal_index), encoding="utf-8")
                _safe_print(f"  [Grok] Advanced to goal #{current_goal_index}")

            # Handle meta actions
            if meta_action == "recompute":
                _safe_print("  [META] Recomputing last turn...")
                _write_turn_status(run_dir, turn + 1, current_goal_index, "recomputing", command, time.time())
                recompute_result = await orchestrator.recompute_last_turn()
                _safe_print("  Recompute result:", recompute_result.get("player_view", "")[:200])

                # Capture the actual prompt/response used for this recompute so the
                # transcript entry has the same richness as normal player_turn entries.
                # (recompute_last_turn calls process_command, which populates these.)
                recompute_prompt = getattr(orchestrator, "_last_prompt_sent", "")
                recompute_response = getattr(orchestrator, "_last_response_text", "")

                _append_transcript_entry(run_dir, {
                    "turn": turn + 1,
                    "type": "recompute",
                    "command": command,
                    "player_view": recompute_result.get("player_view", ""),
                    "simulator_prompt": recompute_prompt,
                    "simulator_response": recompute_response,
                    "goal_index": current_goal_index,
                })
                # Human running log for recompute (produces a fresh view of the prior command)
                recompute_view = recompute_result.get("player_view", "")
                _append_play_log(run_dir,
                    f"--- Turn {turn + 1:03d} | RECOMPUTE | goal {current_goal_index} ---\n"
                    f"COMMAND: {command}\n"
                    f"{recompute_view}\n")
                continue

            if meta_action == "pause":
                _safe_print("  [META] Paused by Grok. Waiting for next decision...")
                _write_turn_status(run_dir, turn + 1, current_goal_index, "paused_by_brain", command, time.time())
                _append_play_log(run_dir, f"--- META: pause (goal {current_goal_index}) ---\nBrain requested pause. No command executed this turn.\n")
                continue

            if meta_action == "abort":
                _safe_print("  [META] Brain aborted the run early due to severe problem (e.g. impossible-to-win state).")
                _write_turn_status(run_dir, turn + 1, current_goal_index, "aborted_by_brain", command, time.time())
                _append_play_log(run_dir, f"--- META: ABORT (goal {current_goal_index}) ---\nBrain requested early termination of the test run.\nReasoning: {reasoning}\n")
                _append_transcript_entry(run_dir, {
                    "turn": turn + 1,
                    "type": "run_aborted",
                    "command": command,
                    "reasoning_from_brain": reasoning,
                    "goal_index": current_goal_index,
                })
                # Write final_report immediately so post-processing (analyzer) and archiving can proceed exactly as for normal completion.
                try:
                    await _write_final_report(run_dir, turn, current_goal_index, goals)
                except Exception:
                    pass
                break

            # New snapshot meta actions (from signal or explicit decision)
            # Use the exact same mechanism as human `snapshot` in run.py:
            # capture_previous_turn_snapshot (penultimate post-turn state captured at
            # completion time). This makes agent tester snapshot behavior identical to human.
            # Strict: if no previous turn available, skip (no live fallback for explicit).
            if meta_action == "snapshot":
                _safe_print("  [META] Capturing repro snapshot (explicit, previous turn)...")
                try:
                    from . import repro_snapshot as rs
                    extra = {"captured_by": "brain_via_signal"}
                    snap = orchestrator.capture_previous_turn_snapshot(extra=extra)
                    if snap:
                        snap_turn = last_completed_turn or (turn + 1)
                        snap["turn"] = max(0, snap_turn - 1)
                        snap_path = rs.write_snapshot_dict(run_dir=run_dir, snapshot=snap)
                        _safe_print(f"  [SNAPSHOT] {snap_path.name}")
                        _append_transcript_entry(run_dir, {
                            "turn": turn + 1,
                            "type": "snapshot",
                            "command": command,
                            "path": str(snap_path),
                            "goal_index": current_goal_index,
                        })
                    else:
                        _safe_print("  [SNAPSHOT FAILED] No previous turn snapshot available. Explicit snapshot requires a prior turn.")
                except Exception as e:
                    _safe_print(f"  [Snapshot via meta failed] {e}")
                continue

            if meta_action == "load_snapshot":
                load_path = agent_decision.get("load_snapshot_path") or command
                _safe_print(f"  [META] Loading repro snapshot: {load_path}")
                try:
                    from . import repro_snapshot as rs
                    data = rs.load_repro_snapshot(load_path)
                    orchestrator.restore_from_snapshot(data)
                    # Clear backup so any later auto-snapshot or meta snapshot reflects the loaded state
                    session.clear_recompute_backup()
                    # Mirror human load hygiene exactly: treat loaded data as the new "last completed"
                    # so that subsequent agent snapshot metas (or auto bugs) use the same previous-turn
                    # capture logic and shifting behavior as human `snapshot` / `load` in run.py.
                    orchestrator._last_completed_turn_snapshot = data
                    orchestrator._penultimate_turn_snapshot = None
                    _safe_print("  [LOADED] Markov state restored from snapshot.")
                    _append_transcript_entry(run_dir, {
                        "turn": turn + 1,
                        "type": "snapshot_load",
                        "path": str(load_path),
                        "goal_index": current_goal_index,
                    })
                    _append_play_log(run_dir,
                        f"--- META: loaded snapshot {load_path} (goal {current_goal_index}) ---\n"
                        "State restored. Next player command(s) will act on the loaded world state.\n")
                    # Refresh context so the brain immediately sees the loaded state
                    # (the normal context write at top of next loop will pick it up)
                except Exception as e:
                    _safe_print(f"  [Load snapshot failed] {e}")
                continue

            # === NEW: mark that we are about to do the expensive mercury-3 call ===
            _write_turn_status(
                run_dir, turn + 1, current_goal_index,
                phase="calling_simulator_llm",
                command=command,
                started_at=time.time(),
                extra={"note": "This is the slow part - brain may not see updated latest_context until this finishes"}
            )

            # Execute the actual game command (this does the real LLM call)
            result = await orchestrator.process_command(command, use_mock=False)
            _safe_print(f"\n  Result: {result.get('player_view', '')[:300]}...")

            # === NEW: post-LLM status + transcript append ===
            _write_turn_status(run_dir, turn + 1, current_goal_index, "complete", command, time.time())
            _append_transcript_entry(run_dir, {
                "turn": turn + 1,
                "type": "player_turn",
                "command": command,
                "reasoning_from_brain": reasoning[:500] if reasoning else "",
                "player_view": result.get("player_view", ""),
                "simulator_prompt": getattr(orchestrator, "_last_prompt_sent", ""),
                "simulator_response": getattr(orchestrator, "_last_response_text", ""),
                "new_level": result.get("new_level"),
                "has_ended": result.get("has_ended"),
                "goal_index": current_goal_index,
            })

            # Human-readable running log: alternating command + resulting player view
            player_view = result.get("player_view", "")
            _append_play_log(run_dir,
                f"--- Turn {turn + 1:03d} | goal {current_goal_index} ---\n"
                f"COMMAND: {command}\n"
                f"{player_view}\n")

            # Track for "previous turn" snapshots (bug reports, explicit last-turn captures)
            last_completed_turn = turn + 1

            # Persist Markov state for stable resume on next runner (re)launch
            _save_last_state(run_dir, turn + 1, command, session, orchestrator, {"goal_index": current_goal_index})

            if result.get("new_level"):
                _safe_print(f"  *** TRANSITIONED TO {result['new_level']} ***")

            if result.get("has_ended"):
                _safe_print("\n=== RUN ENDED ===")
                _append_play_log(run_dir, "\n=== GAME ENDED (has_ended) ===\n")
                break

            # Note: advance_goal is now handled immediately after reading the decision
            # (before meta branches) so that {meta_action: "...", advance_goal: true}
            # combinations work as expected. The old block was removed to eliminate
            # duplication.

            turn += 1
    except Exception as e:
        # Resilience: never leave the run in a broken "still calling" state.
        # Record what we can and exit cleanly so the brain can still inspect transcript + bugs.
        _safe_print(f"\n[Grok Build Tester] ERROR in turn {turn+1}: {e}")
        _append_transcript_entry(run_dir, {
            "turn": turn + 1,
            "type": "error",
            "error": str(e),
            "goal_index": current_goal_index,
        })
        _append_play_log(run_dir, f"\n=== ERROR on/after turn {turn+1}: {e} ===\n")
        # Best-effort persist so a relaunch can at least resume from the last good turn
        try:
            _save_last_state(run_dir, turn + 1, command if 'command' in dir() else "", session, orchestrator, {"goal_index": current_goal_index, "error": str(e)})
        except Exception:
            pass
        # Still attempt to write a final report if possible
        try:
            await _write_final_report(run_dir, turn, current_goal_index, goals)
        except Exception:
            pass
    finally:
        # Always clean up the live status file (and any stale .tmp) so the brain
        # doesn't think we're still running. Also handles the .tmp that could
        # cause Permission denied on subsequent writes (the harness bug from run 01).
        for p in (
            run_dir / "current_turn_status.json",
            run_dir / "current_turn_status.tmp",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        # Best-effort final save on any exit path
        try:
            _save_last_state(run_dir, turn, "final", session, orchestrator, {"goal_index": current_goal_index})
        except Exception:
            pass

    # Generate basic final report (Phase B) - best effort
    try:
        await _write_final_report(run_dir, turn, current_goal_index, goals)
    except Exception:
        pass

    # Final state snapshot for any future resume / analysis
    try:
        _save_last_state(run_dir, turn, "run_finished", session, orchestrator, {"goal_index": current_goal_index})
    except Exception:
        pass

    _append_transcript_entry(run_dir, {
        "turn": turn,
        "type": "run_finished",
        "final_goal_index": current_goal_index,
        "turns_played": turn,
    })

    # Final human log footer (appears for normal completion, max-turns, all-goals, has_ended, etc.)
    footer = (
        f"\n=== RUN FINISHED ===\n"
        f"Turns played: {turn}\n"
        f"Final goal index: {current_goal_index} (of {len(goals)})\n"
    )
    _append_play_log(run_dir, footer)

    _safe_print("\n=== GROK BUILD TESTER FINISHED ===")
    _safe_print(f"Turns played: {turn}")
    _safe_print(f"Final goal index: {current_goal_index}")

    await llm.close()
    await file_client.close()


async def _write_final_report(run_dir: Path, turns: int, final_goal_index: int, goals: list) -> None:
    """Very basic final report for Phase B."""
    report_path = run_dir / "final_report.json"

    bugs = []
    bugs_path = run_dir / "bugs.json"
    if bugs_path.exists():
        try:
            bugs = json.loads(bugs_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    report = {
        "turns_played": turns,
        "final_goal_index": final_goal_index,
        "total_goals": len(goals),
        "goals_completed": final_goal_index,
        "bugs_found": len(bugs),
        "bugs": bugs,
        "transcript_file": "transcript.jsonl",
        "generated_at": time.time(),
    }

    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    _safe_print(f"[Grok Build Tester] Wrote basic final report to {report_path}")


if __name__ == "__main__":
    # Best-effort: force UTF-8 on Windows consoles so even non-_safe_print
    # code has a better chance.
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8:surrogateescape")

    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Grok Build Tester Runner (Phase A)")
    parser.add_argument("--bridge-url", required=True)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--goals-file", type=Path, default=None)
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--poll-interval", type=float, default=0.5)
    parser.add_argument("--decision-timeout", type=float, default=1800.0,
                        help="Max seconds to wait for a brain decision before returning 'wait' (default 1800s/30min for long paper test runs)")

    args = parser.parse_args()

    asyncio.run(run_grok_build_tester(
        bridge_url=args.bridge_url,
        run_dir=args.run_dir,
        goals_file=args.goals_file,
        max_turns=args.max_turns,
        poll_interval=args.poll_interval,
        decision_timeout=args.decision_timeout,
    ))
