"""
Minimal in-process metrics + structured event logging for observability.

- Counters are cheap and always available.
- snapshot() is used by /health and /metrics.
- Persistence: best-effort append of timestamped snapshots to obs/metrics.jsonl
  and latest.json.
  Location respects PERSISTENT_DATA_DIR (see core/headless/paths.py) so that
  on Render (with a mounted instance disk at e.g. /data) the obs/ data survives
  deploys. Falls back to project root for local/dev.
- log_structured(): JSON lines to stderr for key events (errors, retries,
  expirations, paid-API calls). Never raises; safe for hot paths.
- Reused by sprite pipeline, LLM client, session lifecycle, and API routes.

No new runtime dependencies.
"""

from __future__ import annotations

import json
import os
import random
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict


# ------------------------------------------------------------------
# Persistence location (best-effort, co-located with llm_logs / sprites)
# ------------------------------------------------------------------

def _get_obs_dir() -> Path:
    """Return (and ensure) the obs/ directory (under PERSISTENT_DIR if configured)."""
    try:
        from core.headless.paths import OBS_DIR as _OBS_DIR
        d = _OBS_DIR
    except Exception:
        # Last resort: relative to CWD (should rarely happen)
        d = Path("obs")
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------
# Metrics collector (thread-safe counters; async-safe for our use)
# ------------------------------------------------------------------

class Metrics:
    """Lightweight counter collector. Snapshots are cheap dict copies."""

    def __init__(self) -> None:
        self._counters: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._persist_every = int(os.getenv("METRICS_PERSIST_EVERY_N", "10"))
        self._inc_count = 0

    def inc(self, name: str, value: int = 1) -> None:
        """Increment a counter. Triggers occasional best-effort persistence."""
        if not name:
            return
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + int(value)
            self._inc_count += 1
            do_persist = (self._inc_count % max(1, self._persist_every)) == 0
        if do_persist:
            self._persist_snapshot()

    def get(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    def snapshot(self) -> Dict[str, Any]:
        """Return a copy suitable for JSON /health and /metrics."""
        with self._lock:
            snap = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "counters": dict(self._counters),
            }
        return snap

    def _persist_snapshot(self) -> None:
        """Best-effort: write latest.json + append jsonl line (timestamped).

        Also writes an occasional dated file under obs/snapshots/YYYYMMDD/ for
        "timestamped folder" style persistence (per final-phase feedback).
        """
        try:
            snap = self.snapshot()
            obs_dir = _get_obs_dir()

            # latest (easy for humans / tail -f in ops)
            latest = obs_dir / "latest.json"
            latest.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")

            # jsonl for history (one line per snapshot)
            log_path = obs_dir / "metrics.jsonl"
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(snap, ensure_ascii=False) + "\n")

            # Occasional dated snapshot in a timestamped folder (e.g. for long-running servers)
            if random.random() < 0.15:  # ~15% of persist triggers get a dated file
                ts = datetime.now(timezone.utc)
                day_dir = obs_dir / "snapshots" / ts.strftime("%Y%m%d")
                day_dir.mkdir(parents=True, exist_ok=True)
                dated = day_dir / f"metrics-{ts.strftime('%H%M%S')}.json"
                dated.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            # Metrics persistence must never affect gameplay or hot paths.
            pass


# Module singleton (like the sprite manager singleton pattern)
_metrics: Metrics | None = None
_metrics_lock = threading.Lock()


def get_metrics() -> Metrics:
    global _metrics
    if _metrics is None:
        with _metrics_lock:
            if _metrics is None:
                _metrics = Metrics()
    return _metrics


# ------------------------------------------------------------------
# Structured events (for "structured errors + some metrics" requirement)
# ------------------------------------------------------------------

def log_structured(event: str, **fields: Any) -> None:
    """
    Emit a single-line JSON structured event to stderr.

    Examples:
      log_structured("sprite_api_call", status=429, attempt=2, latency_ms=123)
      log_structured("session_expired", session_id=sid, idle_seconds=1900)

    Always best-effort; never raises to caller.
    """
    if not event:
        event = "unknown_event"
    try:
        rec: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
        }
        rec.update(fields)
        # Use stderr for errors/warns so they don't pollute normal stdout logs.
        # (Matches existing pattern of surfacing important diagnostics.)
        import sys
        line = json.dumps(rec, ensure_ascii=False, default=str)
        print(line, file=sys.stderr, flush=True)
    except Exception:
        # Last-ditch: never break the caller
        try:
            print(f"[structured] {event} {fields}", file=__import__("sys").stderr)
        except Exception:
            pass


# Convenience for common error taxonomy (used by resilience code)
def log_error(event: str, err: BaseException | str, **fields: Any) -> None:
    """Structured error with exc info flattened."""
    try:
        msg = str(err) if not isinstance(err, str) else err
        etype = type(err).__name__ if not isinstance(err, str) else "str"
        log_structured(event, error=msg, error_type=etype, **fields)
    except Exception:
        pass
