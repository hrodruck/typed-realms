"""
Grok Build Tester Companion (Phase D)

This is the key piece that makes "tell Grok and that's it" possible.

The human starts this **once**:

    uv run python -m core.headless.grok_build_tester_companion

After that, they can simply tell Grok in natural language:

    "Test the game with the goals in python/data/agent_goals.txt"

Grok then drops a request file into the control directory, and this companion
orchestrates everything:
- Starting the bridge (if needed)
- Starting the game engine in agent mode (if needed)
- Initializing the run directory
- Launching the file-based tester runner
- Reporting status back via files

Grok continues to drive the actual gameplay using the rich file protocol
in the individual run directories (latest_context.json, decisions/, etc.).

This keeps the bridge simple and all Grok-specific orchestration logic here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List

# --- Configuration ---
from .paths import (
    PYTHON_ROOT,
    GROK_TESTER_REQUESTS_DIR as REQUESTS_DIR,
    GROK_TESTER_PROCESSED_DIR as PROCESSED_DIR,
    GROK_TESTER_STATUS_DIR as STATUS_DIR,
    GROK_TESTER_CONTROL_DIR as CONTROL_BASE,
    AGENT_RUNS_DIR as RUNS_BASE,
    ensure_grok_tester_dirs,
    DEFAULT_GOALS_FILE,
)

# Load .env early so child processes we spawn inherit a complete environment
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=PYTHON_ROOT / ".env")
except Exception:
    pass

BRIDGE_PORT = 8766
DEFAULT_BRIDGE_URL = f"http://localhost:{BRIDGE_PORT}"

# Paths to the tools we already have
INIT_MODULE = "core.headless.grok_build_tester_init"
TESTER_MODULE = "core.headless.grok_file_agent_client"


def _drain_process_output(pipe, log_path: Path, prefix: str = ""):
    """Background thread target that drains a Popen pipe into a log file.
    This directly fixes the 'all rich runner output disappears into the void' problem.
    Uses errors='replace' so Windows mojibake doesn't kill the thread.
    """
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            for line in iter(pipe.readline, ""):
                if line:
                    f.write(f"{prefix}{line}")
                    f.flush()
    except Exception as e:
        # Last-ditch: try to log the logger failure itself
        try:
            with log_path.open("a", encoding="utf-8", errors="replace") as f:
                f.write(f"\n[Companion pipe reader ERROR] {e}\n")
        except Exception:
            pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def _bridge_is_healthy(url: str = "http://localhost:8766/health", timeout: float = 3.0) -> bool:
    """HTTP health check against the bridge /health endpoint."""

    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


class GrokBuildTesterCompanion:
    def __init__(self):
        ensure_grok_tester_dirs()
        self.active_processes: Dict[str, subprocess.Popen] = {}
        self.bridge_process: Optional[subprocess.Popen] = None
        self.game_process: Optional[subprocess.Popen] = None

    def write_status(self, data: Dict[str, Any]):
        """Write current status so Grok can read it."""
        status_file = STATUS_DIR / "companion_status.json"
        data["updated_at"] = datetime.now().isoformat()
        status_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def get_current_status(self) -> Dict[str, Any]:
        """Read current status (for internal use)."""
        status_file = STATUS_DIR / "companion_status.json"
        if status_file.exists():
            try:
                return json.loads(status_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"state": "idle", "active_runs": []}

    def _get_recently_finished_runs(self, max_count: int = 5) -> List[Dict[str, Any]]:
        """Lightweight scan for recently completed test runs.
        Returns basic info from final_report.json when present.
        This gives the brain a single place to see outcomes of previous sessions
        without having to discover run IDs manually.
        """
        finished = []
        try:
            run_dirs = sorted(RUNS_BASE.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
            for run_dir in run_dirs[:20]:  # cheap bound
                report_path = run_dir / "final_report.json"
                if report_path.exists():
                    try:
                        report = json.loads(report_path.read_text(encoding="utf-8"))
                        finished.append({
                            "run_id": run_dir.name,
                            "final_goal_index": report.get("final_goal_index"),
                            "goals_completed": report.get("goals_completed"),
                            "bugs_found": report.get("bugs_found", 0),
                            "turns_played": report.get("turns_played"),
                        })
                        if len(finished) >= max_count:
                            break
                    except Exception:
                        continue
        except Exception:
            pass
        return finished

    def start_bridge_if_needed(self) -> bool:
        """Start the HTTP bridge if it's not already running."""
        # Robust check: if something is already answering /health, we are good.
        if _bridge_is_healthy():
            # If we don't own the proc, just note it (external bridge is fine).
            return True

        # Our managed process died or was never started; clear it.
        if self.bridge_process and self.bridge_process.poll() is not None:
            self.bridge_process = None

        if self.bridge_process and self.bridge_process.poll() is None:
            # We own a live child, but health failed above — kill and restart.
            try:
                self.bridge_process.terminate()
            except Exception:
                pass
            self.bridge_process = None

        print("[Companion] Starting HTTP bridge...")
        cmd = [
            sys.executable, "-m", "uvicorn",
            "core.headless.bridge_server:app",
            "--port", str(BRIDGE_PORT),
            # No --reload: writing request/status/run files inside the watched python/
            # tree would constantly trigger worker restarts during test startup.
            # (Manual `uvicorn ... --reload` is still fine for bridge dev work.)
        ]
        try:
            self.bridge_process = subprocess.Popen(
                cmd,
                cwd=PYTHON_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )

            bridge_log = CONTROL_BASE / "bridge.log"
            t = threading.Thread(
                target=_drain_process_output,
                args=(self.bridge_process.stdout, bridge_log, "[bridge] "),
                daemon=True
            )
            t.start()

            # Normal uvicorn startup is fast; give it a small safety window for
            # process creation + socket bind (especially on Windows).
            print("[Companion] Waiting for bridge to become healthy...")
            time.sleep(0.8)

            for attempt in range(12):  # ~6s total max
                if _bridge_is_healthy():
                    print("[Companion] Bridge started and healthy. Output ->", bridge_log)
                    return True
                time.sleep(0.5)

            # Still not healthy — capture diagnostics.
            print("[Companion] Bridge process started but /health never responded within timeout.")
            try:
                if self.bridge_process.poll() is None:
                    self.bridge_process.terminate()
            except Exception:
                pass
            self.bridge_process = None
            # Best-effort: show last lines of the bridge log
            try:
                if bridge_log.exists():
                    tail = bridge_log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
                    print("[Companion] Last bridge.log lines:\n" + "\n".join(tail))
            except Exception:
                pass
            return False
        except Exception as e:
            print(f"[Companion] Failed to start bridge: {e}")
            return False

    def start_game_engine_if_needed(self, bridge_url: str) -> bool:
        """Start the game in agent mode if not already running."""
        if self.game_process and self.game_process.poll() is None:
            return True

        print("[Companion] Starting game engine in agent mode...")
        cmd = [
            sys.executable, "-m", "core.headless.run",
            "--mode", "agent",
            "--agent-endpoint", bridge_url,
            "--max-turns", "200"
        ]
        try:
            self.game_process = subprocess.Popen(
                cmd,
                cwd=PYTHON_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )

            # Drain game engine output too (useful when the file-runner is not the only consumer)
            game_log = RUNS_BASE / "_game_engine.log"   # shared for now; per-run is better when we have the run dir
            t = threading.Thread(
                target=_drain_process_output,
                args=(self.game_process.stdout, game_log, "[game] "),
                daemon=True
            )
            t.start()

            time.sleep(2)
            print("[Companion] Game engine started. Output ->", game_log)
            return True
        except Exception as e:
            print(f"[Companion] Failed to start game engine: {e}")
            return False

    def process_start_test_request(self, request: Dict[str, Any], request_file: Path) -> Dict[str, Any]:
        """Handle a request from Grok to start a new test run."""
        goals_file = request.get("goals_file", str(DEFAULT_GOALS_FILE))
        bridge_url = request.get("bridge_url", DEFAULT_BRIDGE_URL)
        max_turns = request.get("max_turns", 60)
        run_id = request.get("run_id")  # optional (enables exact paper_goals_testNN naming for sequential tests)

        print(f"[Companion] Received start_test request for goals: {goals_file}")

        # 1. Make sure infrastructure is up
        if not self.start_bridge_if_needed():
            return {"status": "error", "message": "Could not start bridge"}

        if not self.start_game_engine_if_needed(bridge_url):
            return {"status": "error", "message": "Could not start game engine"}

        # 2. Run the existing initializer
        print("[Companion] Running initializer...")
        init_cmd = [
            sys.executable, "-m", INIT_MODULE,
            "--goals-file", goals_file,
            "--bridge-url", bridge_url,
            "--max-turns", str(max_turns)
        ]
        if run_id:
            init_cmd += ["--run-id", run_id]

        try:
            result = subprocess.run(
                init_cmd,
                cwd=PYTHON_ROOT,
                capture_output=True,
                text=True,
                timeout=30
            )
            # The initializer prints the run directory and the runner command.
            # For now we parse the output crudely or just let it create the dir.
            print(result.stdout)
            if result.returncode != 0:
                return {
                    "status": "error",
                    "message": "Init script failed",
                    "returncode": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                }
        except Exception as e:
            return {"status": "error", "message": f"Init failed: {e}", "traceback": traceback.format_exc()}

        # 3. Determine the exact run directory.
        # Prefer explicit run_id (for paper sequential named runs like paper_goals_test01).
        # Fall back to "latest by mtime" only for legacy/unnamed requests.
        if run_id:
            candidate = RUNS_BASE / run_id
            if candidate.exists():
                latest_run_dir = candidate
            else:
                # Init should have created it; last-resort glob
                run_dirs = sorted(RUNS_BASE.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
                latest_run_dir = run_dirs[0] if run_dirs else None
        else:
            run_dirs = sorted(RUNS_BASE.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
            latest_run_dir = run_dirs[0] if run_dirs else None

        if not latest_run_dir:
            return {"status": "error", "message": "No run directory was created by init"}

        print(f"[Companion] Using run directory: {latest_run_dir}")

        # 4. Launch the actual tester runner as a managed process
        # Use long decision timeout so the managed runner survives long brain think times
        # or slow Mercury calls without artificial 5-min death (the key speed win for
        # sequential paper tests that used to rely on repeated TUI bg-task kills + relaunch).
        runner_cmd = [
            sys.executable, "-m", TESTER_MODULE,
            "--bridge-url", bridge_url,
            "--run-dir", str(latest_run_dir),
            "--max-turns", str(max_turns),
            "--decision-timeout", "1800"
        ]

        try:
            logs_dir = latest_run_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            runner_log = logs_dir / "runner.log"

            runner_proc = subprocess.Popen(
                runner_cmd,
                cwd=PYTHON_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1
            )
            run_key = latest_run_dir.name
            self.active_processes[run_key] = runner_proc

            # === KEY FIX: drain the pipe so the brain doesn't go blind ===
            t = threading.Thread(
                target=_drain_process_output,
                args=(runner_proc.stdout, runner_log, "[runner] "),
                daemon=True
            )
            t.start()

            print(f"[Companion] Launched tester for run: {run_key}")
            print(f"[Companion] Runner stdout/stderr being tee'd to: {runner_log}")
        except Exception as e:
            return {"status": "error", "message": f"Failed to launch tester: {e}", "traceback": traceback.format_exc()}

        return {
            "status": "started",
            "run_dir": str(latest_run_dir),
            "run_id": latest_run_dir.name,
            "message": "Test run launched. Grok can now drive via the file protocol."
        }

    def run(self):
        print("=" * 70)
        print("GROK BUILD TESTER COMPANION (Phase D)")
        print("=" * 70)
        print("Watching for requests from Grok in:")
        print(f"  {REQUESTS_DIR}")
        print()
        print("Start this once (from the python/ directory, in a shell with the LLM_PROVIDER key or python/.env),")
        print("then just talk to Grok normally. Grok will only ever tell you to run the tiny request helper.")
        print("Example message to Grok:")
        print('  "Test the game with the goals in python/data/agent_goals.txt"')
        print("=" * 70)

        # Helpful diagnostic at startup
        from core.llm import HEADLESS_DEFAULT_PROVIDER, llm_key_env_for_provider, llm_provider
        key_env = llm_key_env_for_provider(llm_provider(HEADLESS_DEFAULT_PROVIDER))
        has_key = bool(os.getenv(key_env))
        print(f"[Companion] {key_env} present in environment: {has_key}")
        if not has_key:
            print("[Companion] WARNING: No key found. Either export it or put it in python/.env before starting me.")

        self.write_status({"state": "running", "active_runs": [], "recently_finished": []})

        # Best-effort cleanup of any orphaned .processing-* files left from previous crashes/restarts.
        # These are safe to treat as failed requests.
        try:
            for orphan in list(REQUESTS_DIR.glob("*.processing-*")):
                try:
                    bad_path = PROCESSED_DIR / f"error_{orphan.name}"
                    orphan.rename(bad_path)
                    print(f"[Companion] Cleaned up orphaned processing file: {orphan.name}")
                except Exception:
                    try:
                        orphan.unlink(missing_ok=True)
                    except Exception:
                        pass
        except Exception:
            pass

        try:
            while True:
                # Look for new request files.
                # Snapshot + defensive exists check + atomic "claim" rename prevents
                # races (multiple companions, restarts, Windows timing) that lead to
                # FileNotFoundError on the final rename.
                for request_file in sorted(REQUESTS_DIR.glob("*.json")):
                    if not request_file.exists():
                        continue

                    original_name = request_file.name
                    # Atomic claim: move to a unique .processing name.
                    # Only the process that succeeds owns this request exclusively.
                    processing_suffix = datetime.now().strftime("%Y%m%d%H%M%S%f")
                    processing_path = REQUESTS_DIR / f"{original_name}.processing-{processing_suffix}"

                    try:
                        request_file.rename(processing_path)
                    except FileNotFoundError:
                        # Another instance claimed it between glob and here.
                        continue
                    except Exception as claim_err:
                        print(f"[Companion] Failed to claim request {original_name}: {claim_err}")
                        continue

                    # From here on we exclusively own `processing_path`.
                    try:
                        request = json.loads(processing_path.read_text(encoding="utf-8"))
                        action = request.get("action", "start_test")

                        if action == "start_test":
                            result = self.process_start_test_request(request, processing_path)
                        else:
                            result = {"status": "error", "message": f"Unknown action: {action}"}

                        # Move the claimed file to its final processed location using the *original* name.
                        processed_path = PROCESSED_DIR / original_name
                        processing_path.rename(processed_path)

                        # Write result for Grok to see (use original stem for the result file name).
                        result_file = STATUS_DIR / f"last_result_{Path(original_name).stem}.json"
                        result_file.write_text(json.dumps(result, indent=2), encoding="utf-8")

                        print(f"[Companion] Processed request → {result.get('status')}")

                    except Exception as e:
                        error_result = {
                            "status": "error",
                            "message": f"Exception while processing request: {e}",
                            "traceback": traceback.format_exc(),
                            "request_file": str(original_name),
                        }
                        print(f"[Companion] Error processing {original_name}: {e}")
                        print(traceback.format_exc())

                        # ALWAYS write a machine-readable result file so the AI can see what went wrong
                        try:
                            result_file = STATUS_DIR / f"last_result_{Path(original_name).stem}.json"
                            result_file.write_text(json.dumps(error_result, indent=2, ensure_ascii=False), encoding="utf-8")
                        except Exception as write_err:
                            print(f"[Companion] CRITICAL: Could not even write error result file: {write_err}")

                        # Move the claimed (processing) file to processed with error prefix.
                        bad_path = PROCESSED_DIR / f"error_{original_name}"
                        try:
                            processing_path.rename(bad_path)
                        except Exception:
                            # Last resort: try to remove the orphan so it doesn't get re-scanned forever.
                            try:
                                processing_path.unlink(missing_ok=True)
                            except Exception:
                                pass

                # Update high-level status
                active = [name for name, proc in self.active_processes.items() if proc.poll() is None]
                recently_finished = self._get_recently_finished_runs(max_count=5)
                self.write_status({
                    "state": "running",
                    "active_runs": active,
                    "recently_finished": recently_finished,
                    "bridge_running": _bridge_is_healthy() or (self.bridge_process is not None and self.bridge_process.poll() is None),
                    "game_running": self.game_process is not None and self.game_process.poll() is None,
                })

                time.sleep(1.0)

        except KeyboardInterrupt:
            print("\n[Companion] Shutting down...")
            self._cleanup()

    def _cleanup(self):
        for name, proc in list(self.active_processes.items()):
            if proc.poll() is None:
                print(f"  Terminating tester {name}...")
                proc.terminate()
        if self.game_process and self.game_process.poll() is None:
            print("  Terminating game engine...")
            self.game_process.terminate()
        if self.bridge_process and self.bridge_process.poll() is None:
            print("  Terminating bridge...")
            self.bridge_process.terminate()


def main():
    companion = GrokBuildTesterCompanion()
    companion.run()


if __name__ == "__main__":
    main()
