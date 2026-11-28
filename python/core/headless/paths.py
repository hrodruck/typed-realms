"""
Centralized path resolution for the Grok Build Tester system (and headless tools).

This ensures that no matter where the current working directory is when
`uv run python -m ...` or direct python invocation happens, we always find
the correct Python project root (the directory containing pyproject.toml
and the `core/` package).

Write-heavy runtime artifacts (LLM logs, sprite cache, metrics/obs) can be
redirected to a persistent storage location via the PERSISTENT_DATA_DIR
environment variable. This is required for platforms like Render.com that
provide an instance disk mounted at a non-root path (e.g. /data).

By default (no env var), artifacts live inside the project tree (convenient
for local development and the Grok Build Tester).

All generated control files for the tester still default under the project:
  - grok_tester_control/
  - agent_runs/

Data files (levels/, data/) always stay under the project root.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def find_python_root() -> Path:
    """
    Find the Python project root directory.

    This is the directory that contains:
    - pyproject.toml
    - core/ (the package)

    It is the directory you normally `cd` into before running `uv run ...`
    commands for this project.
    """
    # 1. Best: use this module's file location (works when run as -m or installed)
    here = Path(__file__).resolve().parent  # .../headless/
    for candidate in [here] + list(here.parents):
        if (candidate / "pyproject.toml").exists() and (candidate / "core").is_dir():
            return candidate
        # Also accept a pyproject that has a sibling "core" one level up (defensive)
        if (candidate / "pyproject.toml").exists() and (candidate / "headless").is_dir():
            # we're already inside core/headless, so parent is core, grandparent should be it
            pass

    # 2. Walk upward from CWD (handles running from git root or elsewhere)
    cwd = Path.cwd().resolve()
    for candidate in [cwd] + list(cwd.parents):
        if (candidate / "pyproject.toml").exists() and (candidate / "core").is_dir():
            return candidate

    # 3. Common case: we were invoked from inside the python/ dir itself
    if cwd.name == "python" and (cwd / "pyproject.toml").exists():
        return cwd

    # 4. Last resort fallback
    # Try going up one level from cwd in case CWD was a subdir
    parent = cwd.parent
    if (parent / "pyproject.toml").exists() and (parent / "core").is_dir():
        return parent

    return cwd  # may be wrong, but better than crashing; caller can handle


PYTHON_ROOT: Path = find_python_root()

# ------------------------------------------------------------------
# Persistent data directory support (for Render.com instance disks etc.)
# ------------------------------------------------------------------
# Set PERSISTENT_DATA_DIR=/data (the absolute mount path you chose when
# attaching a disk in Render) to move the following to persistent storage:
#   - llm_logs/          (raw LLM prompts/responses per session)
#   - sprites/           (generated image cache from Grok Imagine - expensive to lose)
#   - obs/               (metrics snapshots)
#
# If unset, these default under PYTHON_ROOT (current behavior, fine locally).
# The env var is checked at import time; restart the process after changing it.
_persistent_env = (
    os.getenv("PERSISTENT_DATA_DIR")
    or os.getenv("RENDER_DISK_PATH")
    or os.getenv("DISK_MOUNT_PATH")
)


_WRITABLE_CACHE: dict[str, bool] = {}


def writable_dir(path: Path | str, create: bool = True) -> bool:
    """True if `path` is a directory this process can write to (cached per path).

    With create=True the directory is made first (parents included). With create=False a
    missing directory is simply not writable. Never raises.
    """
    p = Path(path)
    key = f"{p}|{create}"
    if key in _WRITABLE_CACHE:
        return _WRITABLE_CACHE[key]
    ok = False
    try:
        if create:
            p.mkdir(parents=True, exist_ok=True)
        if p.is_dir():
            with tempfile.NamedTemporaryFile(dir=p, prefix=".write_test_"):
                pass
            ok = True
    except OSError:
        ok = False
    _WRITABLE_CACHE[key] = ok
    return ok


def _local_fallback_dir() -> Path:
    """Writable local dir for runtime data when no persistent disk is usable."""
    if writable_dir(PYTHON_ROOT, create=False):
        return PYTHON_ROOT
    tmp = Path(tempfile.gettempdir()) / "prompt-warrior"
    tmp.mkdir(parents=True, exist_ok=True)
    return tmp


if _persistent_env and writable_dir(Path(_persistent_env).resolve()):
    PERSISTENT_DIR: Path = Path(_persistent_env).resolve()
elif _persistent_env:
    # Env points at a disk this instance does not have (e.g. a copied env on a service
    # without a disk): fall back to local, ephemeral storage instead of failing every write.
    PERSISTENT_DIR: Path = _local_fallback_dir()
    print(
        f"[paths] WARNING: persistent data dir {_persistent_env} is not writable; "
        f"using {PERSISTENT_DIR} (ephemeral)"
    )
else:
    PERSISTENT_DIR: Path = _local_fallback_dir()

# --- Standard locations for Grok Build Tester artifacts ---
GROK_TESTER_CONTROL_DIR: Path = PYTHON_ROOT / "grok_tester_control"
GROK_TESTER_REQUESTS_DIR: Path = GROK_TESTER_CONTROL_DIR / "requests"
GROK_TESTER_PROCESSED_DIR: Path = GROK_TESTER_REQUESTS_DIR / "processed"
GROK_TESTER_STATUS_DIR: Path = GROK_TESTER_CONTROL_DIR / "status"

AGENT_RUNS_DIR: Path = PYTHON_ROOT / "agent_runs"  # user-specified for these paper-metrics independent runs (was agent_runs_sequential)

# These three are the ones that benefit from living on a persistent disk in prod.
# They are written to at runtime by the live game server (thin client backend).
LLM_LOGS_DIR: Path = PERSISTENT_DIR / "llm_logs"
SPRITE_CACHE_DIR: Path = PERSISTENT_DIR / "sprites"
OBS_DIR: Path = PERSISTENT_DIR / "obs"

# One-time visibility for operators (shows up in Render deploy logs / console).
# This is especially useful after attaching a disk: confirm the data dirs moved.
if PERSISTENT_DIR != PYTHON_ROOT:
    print(f"[paths] PERSISTENT_DATA_DIR active -> {PERSISTENT_DIR}")
    print(f"[paths]   LLM logs: {LLM_LOGS_DIR}")
    print(f"[paths]   Sprite cache: {SPRITE_CACHE_DIR}")
    print(f"[paths]   Obs/metrics: {OBS_DIR}")
# (no spam in normal local runs where it stays under project root)

DATA_DIR: Path = PYTHON_ROOT / "data"
DEFAULT_GOALS_FILE: Path = DATA_DIR / "agent_goals.txt"

# Runner resume state (Markov snapshot for seamless relaunch across tool bg timeouts / kills)
LAST_STATE_NAME: str = "last_state.json"

# Note: SPRITE_CACHE_DIR may point to a different location than any checked-in
# sprites/ dir in the source tree. This is intentional for prod deploys so that
# the (paid) generated sprites survive code deploys.


def ensure_grok_tester_dirs() -> None:
    """Create the control and runs directories if they do not exist."""
    GROK_TESTER_REQUESTS_DIR.mkdir(parents=True, exist_ok=True)
    GROK_TESTER_PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    GROK_TESTER_STATUS_DIR.mkdir(parents=True, exist_ok=True)
    AGENT_RUNS_DIR.mkdir(parents=True, exist_ok=True)


def ensure_sprite_cache_dir() -> None:
    """Create the sprite cache directory (used by the Python-owned image generation manager)."""
    SPRITE_CACHE_DIR.mkdir(parents=True, exist_ok=True)


__all__ = [
    "find_python_root",
    "PYTHON_ROOT",
    "PERSISTENT_DIR",
    "GROK_TESTER_CONTROL_DIR",
    "GROK_TESTER_REQUESTS_DIR",
    "GROK_TESTER_PROCESSED_DIR",
    "GROK_TESTER_STATUS_DIR",
    "AGENT_RUNS_DIR",
    "LLM_LOGS_DIR",
    "SPRITE_CACHE_DIR",
    "OBS_DIR",
    "DATA_DIR",
    "DEFAULT_GOALS_FILE",
    "LAST_STATE_NAME",
    "ensure_grok_tester_dirs",
    "ensure_sprite_cache_dir",
]
