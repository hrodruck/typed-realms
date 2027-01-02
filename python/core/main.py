"""Main FastAPI application for Prompt Warrior Core (Phase 3 Thin Godot).

This is the HTTP surface consumed by the thin Godot frontend.

Design rules (strictly followed):
- No new methods added to GameSession or TurnOrchestrator for the API.
- All RenderState shaping happens in core.api.render_adapter (pure).
- Thin client only sees the public contract — no raw LLM output, no meta commands.
- In-memory multi-session store (naturally supports multiple clients).
- Real LLM used by default when credentials are present (same as headless).
- Placeholder image endpoint returns 204 (no content) → Godot draws white square.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Literal, Tuple

from pydantic import BaseModel, Field

from fastapi import Body, FastAPI, HTTPException, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator
from core.engine.timeline import is_timeline_level
from core.engine.timeline_runner import TimelineSessionRunner
from core.engine.lockstep import is_lockstep_level
from core.engine.lockstep.runner import LockstepSessionRunner
from core.engine.tick_chain import (
    create_arrival_client,
    create_tick_router,
    LIVE_CLOCK_WAIT,
    live_clock as realm_live_clock,
    live_clock_wait as realm_live_clock_wait,
    fixed_tick as realm_fixed_tick,
    fixed_tick_ms as realm_fixed_tick_ms,
    grid_wait_s,
    next_reaction_window_ms,
    realm_max_ticks,
    recompute_enabled as realm_recompute_enabled,
    background_enabled as tick_background_enabled,
    speculation_enabled as tick_speculation_enabled,
    tick_chain_enabled,
)
from core.llm import BaseLLMClient, create_llm_client, llm_key_env_for_provider, llm_provider

# For runtime reporting of where persistent data lives (llm_logs, sprites cache, obs)
from core.headless import paths as _path_config

from .api import (
    RenderState,
    SessionCreateRequest,
    SessionCreateResponse,
    CommandRequest,
    StepRequest,
    build_render_state,
    new_session_id,
    BehaviorsResponse,
    BehaviorsUpdateRequest,
    BehaviorsRejectedResponse,
    LevelSnapshotResponse,
    LevelApplyRequest,
    LevelValidateRequest,
    LevelValidateResponse,
    LevelCatalogResponse,
    LevelCatalogEntry,
    LevelSyncRequest,
    LevelSyncResponse,
    LevelRegisterResponse,
)
from .api.behaviors_validation import BehaviorsValidationError, validate_behaviors_dict
from .api.level_validation import LevelStructureError, validate_level_structure
from .api.level_sync import level_record, register_library_levels
from .api import multiplayer as mp
from .api.models import MAX_COMMAND_CHARS
from .api import hotkeys as hk
from .api import persistent_runtime as pw
from .api import persistent_world as pw_world
from .api.language import is_english, normalize_language, translate_render_fields
from .api.persistent_world import (
    ENTRY_FALLBACK_ROOM,
    new_private_world_id,
    player_appearance_spec,
    realm_default_access,
    requested_world_explicit,
    resolve_world_id,
    trusted_persistent_world_config,
    world_belongs_to_realm,
)
from .persistence.world_store import DuplicateDisplayNameError, get_world_store
from .engine.session import ROOM_GAP_NOTE_SEC, is_room_gap_note, room_gap_note
from .api.live_edit import compute_live_patch, designer_note as live_designer_note, remember_base as remember_live_base
from .api.patch_notes import load_patch_notes
from .api.playtest_logs import register_playtest_logs_routes
from core.engine.player_debug import drain as _drain_debug
from .logging.trajectory import (
    PLAYTEST_TAG_KEYS,
    anonymous_member_label,
    is_telemetry_enabled,
    log_lifecycle_event,
    log_screen_size,
    log_session_meta,
    log_turn_trajectory,
    parse_screen_metrics,
    warm_provenance_cache,
)
from .logging.model_errors import log_model_error, note_attempt, note_success
from .api.session_store import SessionStore, restore_into as _session_store_restore
from .api.models import PlayFromStartRequest, PlayFromStartResponse, SessionStartRequest, LanguageUpdateRequest
from core.levels.dungeon import (
    DUNGEON_MAX_LEVELS,
    check_dungeon_change,
    entrypoint_warning,
    merge_levels,
    resolve_play_from_start,
)
from .api.behaviors_moderation import (
    ModerationUnavailableError,
    ModerationResult,
    moderate_behaviors,
)
from core.sprites.sprite_manager import get_sprite_manager
from core.sprites import preview as sprite_preview
from core.logging.call_log import log_call
from core.logging import llm_interactions as ledger
from core.assistant.models import AssistantRequest, AssistantResponse
from core.assistant.quota import DailyQuota, QuotaExhaustedError, get_daily_quota
from core.assistant.service import (
    AssistantRequestError,
    AssistantUnavailableError,
    run_assistant,
)
from core.llm.celeris_client import CelerisClient, api_url_for_model

# Lazy + best-effort observability (final phase)
try:
    from core.logging.metrics import get_metrics, log_structured, log_error
except Exception:  # pragma: no cover
    get_metrics = None  # type: ignore
    log_structured = None  # type: ignore
    log_error = None  # type: ignore

# One-time diagnostic so developers know why llm_logs/ stays empty
_MOCK_MODE_WARNED = False

# ------------------------------------------------------------------
# Session lifecycle helpers (defined early so lifespan= can reference them)
# ------------------------------------------------------------------

_CLEANUP_TASK: asyncio.Task | None = None
_BACKUP_TASK: asyncio.Task | None = None


def _get_session_ttl() -> float:
    return float(os.getenv("SESSION_TTL_SECONDS", "1800"))  # 30 min default


def _get_cleanup_interval() -> float:
    return float(os.getenv("SESSION_CLEANUP_INTERVAL", "60"))


async def _cleanup_inactive_sessions_once() -> int:
    """Single pass: expire sessions idle > TTL. Returns number expired."""
    ttl = _get_session_ttl()
    now = time.time()
    to_expire: list[str] = []
    for sid, entry in list(_sessions.items()):
        last = entry.get("last_activity", entry.get("created_at", 0))
        if now - last > ttl:
            to_expire.append(sid)

    expired = 0
    for sid in to_expire:
        entry = _sessions.pop(sid, None)
        _turn_locks.pop(sid, None)
        _mp_inbox.pop(sid, None)
        _client_seen.pop(sid, None)
        _session_store.delete(sid)
        if not entry:
            _mp_disarm(sid)
            _mp_paused.pop(sid, None)
            continue
        try:
            remaining_occupants: list[str] = []
            persistent = bool(entry.get("persistent"))
            room_sid = _room_id(sid, entry) if persistent else sid
            if persistent:
                remaining_occupants = _leave_persistent_player(sid, entry)
                if remaining_occupants:
                    pass  # the room clock stays with the occupants still here
                else:
                    _mp_disarm(room_sid)
                    _mp_paused.pop(room_sid, None)
            else:
                _mp_disarm(sid)
                _mp_paused.pop(sid, None)
            orch: TurnOrchestrator = entry.get("orchestrator")
            llm = getattr(orch, "llm_client", None) if orch else None
            # Persistent player sessions share the room orchestrator. Closing it here
            # would break every other occupant still in that room.
            if persistent and remaining_occupants:
                pass
            elif orch is not None and hasattr(orch, "close_llm_clients"):
                try:
                    await asyncio.wait_for(orch.close_llm_clients(), timeout=2.0)
                except Exception:
                    pass
            elif llm is not None and hasattr(llm, "close"):
                # Best-effort async close (don't block cleanup loop)
                try:
                    await asyncio.wait_for(llm.close(), timeout=2.0)
                except Exception:
                    pass
            if remaining_occupants:
                _ws_push_sessions(remaining_occupants)
            if get_metrics is not None:
                get_metrics().inc("sessions_expired_total", 1)
            if log_structured is not None:
                idle = now - entry.get("last_activity", entry.get("created_at", now))
                log_structured(
                    "session_expired",
                    session_id=sid,
                    idle_seconds=round(idle, 1),
                    had_real_llm=llm is not None,
                )
            expired += 1
        except Exception as e:
            if log_error is not None:
                log_error("session_expire_error", e, session_id=sid)
    try:
        await asyncio.to_thread(_session_store.sweep, ttl, frozenset(_sessions))
    except Exception:
        pass
    return expired


async def _session_cleanup_loop() -> None:
    """Background loop. Runs for the lifetime of the app process."""
    interval = _get_cleanup_interval()
    while True:
        try:
            await asyncio.sleep(interval)
            await _cleanup_inactive_sessions_once()
        except asyncio.CancelledError:
            break
        except Exception:
            # Never let cleanup kill the server
            await asyncio.sleep(5)


async def _world_backup_loop() -> None:
    """Daily persistent-world SQLite backup around 04:00, plus a startup catch-up."""
    from core.persistence.world_store import (
        backup_world_store_if_needed,
        seconds_until_backup_hour,
    )

    try:
        await asyncio.to_thread(backup_world_store_if_needed)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        print(f"[persistent] world DB backup failed: {exc!r}")
    while True:
        try:
            await asyncio.sleep(seconds_until_backup_hour())
            await asyncio.to_thread(lambda: backup_world_store_if_needed(force=True))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[persistent] world DB backup failed: {exc!r}")
            await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start background cleanup task on app startup; cancel on shutdown."""
    global _CLEANUP_TASK, _BACKUP_TASK
    _CLEANUP_TASK = asyncio.create_task(_session_cleanup_loop())
    _BACKUP_TASK = asyncio.create_task(_world_backup_loop())
    try:
        # One-time cache migrations (magenta fringe re-clean, then crop-to-fill); never blocks startup.
        from core.headless.paths import SPRITE_CACHE_DIR
        from core.sprites.rekey import start_sprite_cache_jobs_in_background

        start_sprite_cache_jobs_in_background(SPRITE_CACHE_DIR)
    except Exception as exc:
        print(f'[SpriteManager] sprite cache jobs not started: {exc!r}')
    try:
        if is_telemetry_enabled():
            warm_provenance_cache()
    except Exception as exc:
        print(f'[PlaytestTelemetry] provenance cache not warmed: {exc!r}')
    try:
        # The MCP endpoint's session manager needs its task group for the app's lifetime.
        # A manager runs only once, so each app start gets a fresh one (tests start the app often).
        async with _fresh_mcp_endpoint().run():
            yield
    finally:
        for sid in list(_sessions):
            await _persist_session(sid)
        if _CLEANUP_TASK is not None:
            _CLEANUP_TASK.cancel()
            try:
                await _CLEANUP_TASK
            except asyncio.CancelledError:
                pass
        _CLEANUP_TASK = None
        if _BACKUP_TASK is not None:
            _BACKUP_TASK.cancel()
            try:
                await _BACKUP_TASK
            except asyncio.CancelledError:
                pass
        _BACKUP_TASK = None


# ------------------------------------------------------------------
# Production hardening for public thin-client exposure only
# (we want to expose the Godot frontend, not the raw API surface)
# ------------------------------------------------------------------

ENV = os.getenv("ENV", "development").lower()
DISABLE_DOCS = os.getenv("DISABLE_API_DOCS", "false").lower() in ("1", "true", "yes") or ENV == "production"

app_kwargs = {
    "title": "Prompt Warrior Core",
    "description": "Python game core for Prompt Warrior — Thin Godot frontend contract",
    "version": "0.4-robust",
    "lifespan": lifespan,
}
if DISABLE_DOCS:
    app_kwargs.update({
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    })

app = FastAPI(**app_kwargs)
register_playtest_logs_routes(app)

# ------------------------------------------------------------------
# Zero-downtime deploys: versioning, draining, per-request persistence
# ------------------------------------------------------------------
# PROTOCOL_VERSION: bump when the client/server contract changes.
# MIN_CLIENT_PROTOCOL: oldest client still served. Keep it one behind on a breaking change,
# so pages loaded before a deploy keep working; raise it once those are gone.
# Clients that send no X-Client-Protocol header are protocol 1.
PROTOCOL_VERSION = 2
MIN_CLIENT_PROTOCOL = 1
SERVER_BUILD = (os.getenv("RENDER_GIT_COMMIT") or "dev")[:12]

# Set on SIGTERM (see __main__): no new turns start; in-flight ones finish.
_draining = False
_TURN_START_RE = re.compile(r"^/sessions(/[^/]+/(start|command|recompute))?$")
_SESSION_PATH_RE = re.compile(r"^/sessions/([^/]+)/")

# Presence: when each member's client last sent any request for a session (/state polls and the
# web client's heartbeat included). Server-driven ticks only run while a client is around; they
# never refresh the session's idle TTL on their own (last_activity).
MP_PRESENCE_SEC = float(os.getenv("MP_PRESENCE_SEC", "10"))
BACKGROUND_PRESENCE_SEC = float(os.getenv("BACKGROUND_PRESENCE_SEC", "75"))
_client_seen: Dict[str, Dict[str, float]] = {}


def _note_client_seen(session_id: str, member_id: str = "") -> None:
    entry = _sessions.get(session_id)
    if entry is None:
        return
    members = entry.get("members") or []
    if member_id and members and not any(m.get("member_id") == member_id for m in members):
        return  # not a player in this session
    seen = _client_seen.setdefault(session_id, {})
    now = time.monotonic()
    _note_absence_gap(session_id, entry, seen, now)
    seen[member_id or "host"] = now
    pause_key = _clock_owner_id(session_id)
    if pause_key in _mp_paused or session_id in _mp_paused:
        _mp_resume(session_id)
    if session_id in _live_clock_paused:
        _live_clock_resume(session_id)


def _note_absence_gap(session_id: str, entry: Dict[str, Any], seen: Dict[str, float], now: float) -> None:
    """Nobody's client was around for a while (and no tick ran): the world stood frozen, so the next
    tick gets the same catch-up note as a room entered again after being empty."""
    room = _room_entry(entry, session_id) or entry
    if not seen or entry.get("run_ended") or not int(room.get("turn", entry.get("turn", 0)) or 0):
        return
    session = entry["orchestrator"].session
    if not (mp.is_multiplayer(entry) or entry.get("shared")
            or realm_live_clock(session.current_level_template())):
        return  # a turn-based realm: no time passes between commands anyway
    gap = now - max(max(seen.values()), float(room.get("last_tick_mono") or entry.get("last_tick_mono") or 0.0))
    if gap < ROOM_GAP_NOTE_SEC:
        return
    notes = session.prompt_notes
    if not any(is_room_gap_note(n) for n in notes):
        notes.append(room_gap_note(gap))


def _client_recent(session_id: str, within_sec: float) -> bool:
    seen = _client_seen.get(session_id) or {}
    return bool(seen) and time.monotonic() - max(seen.values()) <= within_sec


def _client_protocol(request: Request) -> int:
    try:
        return int(request.headers.get("x-client-protocol", "1"))
    except ValueError:
        return 1


@app.middleware("http")
async def _deploy_safety_middleware(request: Request, call_next):
    headers = {"X-Protocol-Version": str(PROTOCOL_VERSION), "X-Server-Build": SERVER_BUILD}
    path = request.url.path
    if request.method != "OPTIONS" and path.startswith("/sessions"):
        if _client_protocol(request) < MIN_CLIENT_PROTOCOL:
            return JSONResponse(
                status_code=426,
                content={"detail": "A new version of the game is available. Reload the page."},
                headers=headers,
            )
        if _draining and request.method == "POST" and _TURN_START_RE.match(path):
            # The replacement instance takes it; the client retries quietly.
            return JSONResponse(
                status_code=503,
                content={"detail": "Server is restarting. Retrying shortly."},
                headers={**headers, "Retry-After": "3"},
            )
    if request.method != "OPTIONS":
        m = _SESSION_PATH_RE.match(path)
        if m:
            _note_client_seen(m.group(1), request.headers.get("x-member-id") or "")
    response = await call_next(request)
    response.headers.update(headers)
    if request.method in ("POST", "PUT") and response.status_code < 400:
        m = _SESSION_PATH_RE.match(path)
        if m:
            await _persist_session(m.group(1))
    return response

# CORS: restrict to the thin Godot static site origin(s) only.
# Set ALLOWED_ORIGINS to the exact browser origin(s) of the page(s) hosting the thin client.
# Example: https://www.rodmel.me,https://rodmel.me
#
# When doing manual deploys (current setup), this value comes only from the
# Render service Environment tab. render.yaml is used as a reference only.
_ALLOWED_ORIGINS_RAW = os.getenv("ALLOWED_ORIGINS", "")
_ALLOWED_ORIGINS_PARSED: list[str] = []
for o in _ALLOWED_ORIGINS_RAW.split(","):
    o = o.strip()
    if not o:
        continue
    # Defensively strip surrounding single or double quotes. These sometimes
    # leak in when copy-pasting the yaml example or dashboard values, and would
    # cause exact-origin matching to fail (no ACAO header on preflight).
    if len(o) >= 2 and ((o[0] == o[-1] == '"') or (o[0] == o[-1] == "'")):
        o = o[1:-1].strip()
    if o:
        _ALLOWED_ORIGINS_PARSED.append(o)

if _ALLOWED_ORIGINS_PARSED:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_ALLOWED_ORIGINS_PARSED,
        allow_credentials=False,  # we don't use cookies
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Protocol-Version", "X-Server-Build", "Retry-After"],
    )
    print(
        f"[PromptWarrior] CORS restricted to: {_ALLOWED_ORIGINS_PARSED} "
        f"(raw ALLOWED_ORIGINS env: {_ALLOWED_ORIGINS_RAW!r})"
    )
else:
    print(
        "[PromptWarrior] WARNING: No ALLOWED_ORIGINS set "
        f"(raw env value was {_ALLOWED_ORIGINS_RAW!r}). "
        "API will be callable from any origin."
    )

# Optional simple shared secret for the thin client (baked into the Godot build).
# If set, most non-public routes require the header X-Game-Token to match.
GAME_CLIENT_TOKEN = os.getenv("GAME_CLIENT_TOKEN") or os.getenv("CLIENT_TOKEN")
CHEAT_MODE_ENABLED = os.getenv("CHEAT_MODE_ENABLED", "").lower() in ("1", "true", "yes")
_STARTING_LEVEL_RAW = os.getenv("STARTING_LEVEL", "").strip()
DEFAULT_STARTING_LEVEL: str | None = _STARTING_LEVEL_RAW or None


def _require_client_token() -> None:
    """If GAME_CLIENT_TOKEN is set, callers must provide a matching X-Game-Token header.
    This is a lightweight way to make the backend callable only by your built thin client.
    The token is embedded in the Godot export (not secret from determined inspectors, but
    prevents casual curl usage and search-engine discovery).
    """
    if not GAME_CLIENT_TOKEN:
        return
    # We will call this inside routes that need protection.
    # (For full middleware it would inspect all, but per-route is explicit and fine here.)
    # Actual check is done inside the protected endpoints below.

# ------------------------------------------------------------------
# In-memory session store (multi-session capable)
# ------------------------------------------------------------------
# Each entry: {"session": GameSession, "orchestrator": TurnOrchestrator, "turn": int}
_sessions: Dict[str, Dict[str, Any]] = {}
# Durable copy of every session (on the Render disk when PERSISTENT_DATA_DIR is set).
_session_store = SessionStore(_path_config.PERSISTENT_DIR / "sessions")
# One turn at a time per session; a retried turn waits for the original and gets its answer.
_turn_locks: Dict[str, asyncio.Lock] = {}
# Serialize persistent-world name claims so two rooms cannot take the same name at once.
_world_name_locks: Dict[str, asyncio.Lock] = {}


def _turn_lock(session_id: str) -> asyncio.Lock:
    return _turn_locks.setdefault(session_id, asyncio.Lock())


def _world_name_lock(world_id: str) -> asyncio.Lock:
    return _world_name_locks.setdefault(world_id, asyncio.Lock())


def _persistent_room_lock_id(session_id: str) -> str:
    """Persistent ticks share the room session lock so two occupants cannot interleave."""
    return _room_id(session_id)


def _room_id(session_id: str, entry: Dict[str, Any] | None = None) -> str:
    """Shared room session id for persistent occupants; otherwise this session id."""
    if entry is None:
        entry = _sessions.get(session_id)
    return pw.room_sid_of(session_id, entry)


def _room_entry(entry: Dict[str, Any] | None, session_id: str = "") -> Dict[str, Any] | None:
    """Shared room entry for persistent sessions; the session entry itself otherwise."""
    if entry is None:
        return None
    return pw.room_entry_of(entry, session_id) or entry


def _clock_owner_id(session_id: str) -> str:
    """Clock, pause, and timer maps are keyed by the room for persistent worlds."""
    return _room_id(session_id)


def _clock_tick_session(session_id: str) -> str:
    """A live occupant session that can run the room tick (the armer may have left)."""
    owner = _clock_owner_id(session_id)
    if pw.live_room_entry(owner) is not None:
        living = ""
        for sid in pw.occupants(owner):
            other = _sessions.get(sid)
            if other is None:
                continue
            if not other.get("run_ended"):
                return sid
            if not living:
                living = sid
        return living or session_id
    return session_id


def _all_room_members(entry: Dict[str, Any], session_id: str = "") -> List[Dict[str, Any]]:
    """Every live member of this room (all persistent occupants, or this session's seats)."""
    if entry.get("persistent") or (session_id and pw.player_meta(session_id)):
        room_sid = _room_id(session_id, entry) if session_id else str((entry.get("persistent") or {}).get("room_session_id") or "")
        members = pw.occupant_members(room_sid, _sessions.get) if room_sid else []
        return members or mp.ensure_members(entry)
    if entry.get("persistent_room"):
        room_sid = ""
        info = entry.get("persistent_room") or {}
        if info.get("world_id") and info.get("room_id"):
            from core.api.persistent_world import room_session_id as _pw_room_sid
            room_sid = _pw_room_sid(str(info["world_id"]), str(info["room_id"]))
        members = pw.occupant_members(room_sid, _sessions.get) if room_sid else []
        return members
    return mp.ensure_members(entry)


def _room_occupant_sessions(entry: Dict[str, Any], session_id: str = "") -> List[str]:
    if entry.get("persistent") or (session_id and pw.player_meta(session_id)):
        room_sid = _room_id(session_id, entry) if session_id else str((entry.get("persistent") or {}).get("room_session_id") or "")
        ids = pw.occupants(room_sid) if room_sid else []
        if session_id and session_id not in ids:
            ids.append(session_id)
        return ids
    return [session_id] if session_id else []


def _room_client_recent(session_id: str, within_sec: float) -> bool:
    owner = _clock_owner_id(session_id)
    if pw.live_room_entry(owner) is not None:
        return any(_client_recent(sid, within_sec) for sid in pw.occupants(owner))
    return _client_recent(session_id, within_sec)


def _entry_world_version(entry: Dict[str, Any]) -> int:
    """Persistent occupants share one world-wide version; other sessions keep their own."""
    local = int(entry.get("world_version", 0) or 0)
    if entry.get("persistent"):
        return max(local, pw.world_version())
    return local


async def _persist_session(session_id: str) -> None:
    """Save a live session. Encoded on the event loop, written in a thread. Never raises."""
    entry = _sessions.get(session_id)
    if entry is None:
        return
    try:
        payload = _session_store.encode(entry)
        await asyncio.to_thread(_session_store.write, session_id, payload)
    except Exception as e:
        try:
            if log_error is not None:
                log_error("session_persist_failed", e, session_id=session_id)
        except Exception:
            pass


PERSISTENT_JOIN_DISABLED_DETAIL = (
    "This realm is a shared persistent world. Open the realm directly instead of using a join link."
)


def _is_persistent_shared_room(entry: Dict[str, Any] | None) -> bool:
    """True when this session is a persistent shared-world player or room."""
    if not entry:
        return False
    if entry.get("persistent"):
        return True
    orchestrator = entry.get("orchestrator")
    session = getattr(orchestrator, "session", None) if orchestrator is not None else entry.get("session")
    return bool(getattr(session, "persistent_shared_room", False))


def _leave_persistent_player(session_id: str, entry: Dict[str, Any]) -> List[str]:
    """Remove this player from their shared room. Returns remaining occupant session ids."""
    meta = entry.get("persistent") or pw.player_meta(session_id) or {}
    room_sid = str(meta.get("room_session_id") or "")
    try:
        pw.leave_room(session_id, entry, remove_body=False)
    except Exception:
        pass
    return pw.occupants(room_sid) if room_sid else []


async def _evict_duplicate_persistent_sessions(
    session_id: str,
    *,
    player_token: str = "",
    resume_code: str = "",
) -> None:
    """Drop an earlier live session for the same character so two devices never spawn two bodies."""
    for sid in pw.live_sessions_for_identity(player_token=player_token, resume_code=resume_code):
        if sid == session_id:
            continue
        other = _sessions.get(sid)
        if other is None:
            continue
        remaining = _leave_persistent_player(sid, other)
        _sessions.pop(sid, None)
        _turn_locks.pop(sid, None)
        if not remaining:
            _mp_disarm(sid)
            _mp_paused.pop(_clock_owner_id(sid), None)
        _mp_inbox.pop(sid, None)
        _client_seen.pop(sid, None)
        _narration_feeds.pop(sid, None)
        for sockets in (_ws_clients.pop(sid, None) or {}).values():
            for ws in list(sockets):
                await _ws_close(ws)
        try:
            await asyncio.to_thread(_session_store.delete, sid)
        except Exception:
            pass
        if remaining:
            _ws_push_sessions(remaining)


def _ensure_persistent_bound(session_id: str, entry: Dict[str, Any]) -> bool:
    """Rejoin a restored persistent player to the live shared room after a restart."""
    meta = entry.get("persistent")
    if not isinstance(meta, dict) or not meta:
        return True
    live_meta = pw.player_meta(session_id)
    room = pw.room_entry_for(session_id) if live_meta else None
    if live_meta and room is not None:
        pw.bind_player_session(entry, room, live_meta)
        return True
    token = str(meta.get("player_token") or entry.get("player_token") or "").strip()
    code = str(meta.get("resume_code") or entry.get("resume_code") or "").strip()
    identity = get_world_store().get_player(token) if token else None
    if identity is None and code:
        identity = get_world_store().get_player_by_resume_code(code)
    if not identity:
        return False
    world_id = str(meta.get("world_id") or identity.get("world_id") or "")
    room_id = str(meta.get("room_id") or identity.get("current_room") or "")
    if not room_id:
        room_id = pw.starting_room_for(identity, ENTRY_FALLBACK_ROOM, _get_repo(), world_id)
    if not world_id:
        return False
    try:
        pw.join_room(
            player_session_id=session_id,
            player_entry=entry,
            world_id=world_id,
            room_id=room_id,
            identity=identity,
            repo=_get_repo(),
            make_entry=_make_persistent_room_entry,
        )
    except Exception:
        return False
    return True


def _find_session(session_id: str) -> Dict[str, Any] | None:
    """The live entry, or one rebuilt from the store (after a restart or deploy), or None."""
    entry = _sessions.get(session_id)
    if entry is not None:
        if not _ensure_persistent_bound(session_id, entry):
            _sessions.pop(session_id, None)
            return None
        return entry
    data = _session_store.load(session_id)
    if data is None:
        return None
    session = GameSession(_get_repo())
    orchestrator = TurnOrchestrator(session, llm_client=_create_llm_client(), session_id=session_id)
    try:
        fields = _session_store_restore(data, session, orchestrator)
    except Exception as e:
        try:
            if log_error is not None:
                log_error("session_restore_failed", e, session_id=session_id)
        except Exception:
            pass
        return None
    entry = {**fields, "session": session, "orchestrator": orchestrator, "last_activity": time.time()}
    _sessions[session_id] = entry
    if entry.get("timeline_session") and entry.get("timeline_runner") is None:
        level = str(entry.get("timeline_level") or getattr(session, "current_level_name", "") or "")
        if level and is_timeline_level(_get_repo().get_level(level)):
            runner = TimelineSessionRunner(
                session_id=session_id,
                entry=entry,
                start_level=level,
                use_mock=bool(entry.get("use_mock")),
                on_state_changed=_timeline_push,
            )
            entry["timeline_runner"] = runner
            runner.start()
    if entry.get("lockstep_session") and entry.get("lockstep_runner") is None:
        level = str(entry.get("lockstep_level") or getattr(session, "current_level_name", "") or "")
        if level and is_lockstep_level(_get_repo().get_level(level)):
            ls_runner = LockstepSessionRunner(
                session_id=session_id,
                entry=entry,
                start_level=level,
                repo=_get_repo(),
                on_state_changed=_timeline_push,
            )
            entry["lockstep_runner"] = ls_runner
            ls_runner.start()
    try:
        if log_structured is not None:
            log_structured("session_restored", session_id=session_id, turn=entry.get("turn", 0))
    except Exception:
        pass
    if not _ensure_persistent_bound(session_id, entry):
        _sessions.pop(session_id, None)
        return None
    return entry


def _get_repo() -> LevelRepository:
    # Levels live at the migration root /levels (same as headless and tests)
    return LevelRepository("levels")


def _hidden_levels() -> set[str]:
    """Levels hidden from public play by the comma-separated HIDDEN_ENTRYPOINTS env var."""
    hidden = {
        GameSession.normalize_level_stem(n.strip())
        for n in os.getenv("HIDDEN_ENTRYPOINTS", "").split(",")
        if n.strip()
    }
    hidden.discard("")
    if not hidden:
        return hidden
    repo = _get_repo()
    worlds = set()
    for name in hidden:
        data = repo.get_level(name) or {}
        cfg = trusted_persistent_world_config(repo, name)
        if cfg and data.get("Entrypoint"):
            worlds.add(cfg["world"])
    if worlds:
        for name in repo.list_levels():
            cfg = trusted_persistent_world_config(repo, name)
            if cfg and cfg["world"] in worlds:
                hidden.add(name)
    return hidden


def _require_visible_level(name: Any) -> None:
    if os.getenv("HIDDEN_ENTRYPOINTS", "").strip() and (
        GameSession.normalize_level_stem(str(name or "")) in _hidden_levels()
    ):
        raise HTTPException(status_code=403, detail="This realm is not available on this server.")


def _validate_starting_level_config() -> None:
    if not DEFAULT_STARTING_LEVEL:
        return
    repo = _get_repo()
    if repo.get_level(DEFAULT_STARTING_LEVEL):
        return
    available = ", ".join(sorted(repo.list_levels()))
    raise RuntimeError(
        f"STARTING_LEVEL={DEFAULT_STARTING_LEVEL!r} not found. "
        f"Available levels: {available or '(none)'}"
    )


_validate_starting_level_config()

_starting_level_display = DEFAULT_STARTING_LEVEL or "00_prompt_warrior (default)"
print(
    f"[PromptWarrior] Starting in {ENV} mode. "
    f"Docs disabled: {DISABLE_DOCS}. "
    f"Client token required: {bool(GAME_CLIENT_TOKEN)}. "
    f"Cheat mode enabled: {CHEAT_MODE_ENABLED}. "
    f"Starting level: {_starting_level_display}."
)


def _reset_run_flags(entry: Dict[str, Any]) -> None:
    entry["run_ended"] = False
    entry["run_won"] = False
    entry["run_lost"] = False


def _mark_persistent_deaths(entry: Dict[str, Any], result: Dict[str, Any], session_id: str = "") -> None:
    """EndedPlayers from the model ends only those occupants' runs. The room clock keeps going."""
    room_sid = _room_id(session_id, entry) if session_id else str((entry.get("persistent") or {}).get("room_session_id") or "")
    occupants = pw.occupant_entries(room_sid, _sessions.get) if room_sid else []
    if not occupants and session_id:
        occupants = [(session_id, entry)]
    ended_keys = {str(k) for k in (result.get("ended_players") or []) if k}
    leaving_keys: set[str] = set()
    for item in result.get("transitions") or []:
        if not isinstance(item, dict):
            continue
        for key in item.get("persistency_keys") or []:
            if key:
                leaving_keys.add(str(key))
        dest = str(item.get("target_level") or item.get("new_level") or "").strip()
        if dest:
            for key in item.get("PersistencyKeys") or []:
                if key:
                    leaving_keys.add(str(key))
    dead_sids: list[str] = []
    for sid, other in occupants:
        member = (mp.ensure_members(other) or [{}])[0]
        body = str(member.get("body") or "")
        inventory = str(member.get("inventory") or "")
        if body and body in ended_keys and body not in leaving_keys and inventory not in leaving_keys:
            dead_sids.append(sid)
    narrative = result.get("player_view", "") or ""
    for sid, other in occupants:
        if sid not in dead_sids:
            continue
        other["run_ended"] = True
        other["run_won"] = bool(result.get("has_won", False))
        other["run_lost"] = True if result.get("has_lost") or not result.get("has_won") else bool(result.get("has_lost", False))
        if narrative:
            other["last_narrative"] = narrative
        if other.get("run_lost") or other.get("run_won"):
            # A winner is reset the same way as a dead player: fresh character at the entry room.
            meta = other.get("persistent") or pw.player_meta(sid) or {}
            if meta:
                pw.reset_lost_character(meta)
            other["character_reset"] = True
            _remove_dead_character(sid, other)


def _remove_dead_character(sid: str, other: Dict[str, Any]) -> None:
    """Take the dead character's body and inventory off the room and the board, and drop its sprite."""
    try:
        room = _room_entry(other, sid) or other
        session = room.get("session")
        member = (mp.ensure_members(other) or [{}])[0]
        body = str(member.get("body") or "")
        inventory = str(member.get("inventory") or "")
        if session is not None and body:
            pw_world.remove_player_from_room(session, body, inventory)
        token = str((other.get("persistent") or {}).get("player_token") or "")
        if token:
            from core.sprites import player_sprites

            player_sprites.forget_player_sprite(token)
    except Exception:
        print("[PromptWarrior] dead character removal failed")


def _apply_run_result(entry: Dict[str, Any], result: Dict[str, Any], session_id: str = "") -> None:
    """Persist win/loss on the session when the run ends (not level transitions)."""
    room = _room_entry(entry, session_id) or entry
    narrative = result.get("player_view", "") or ""
    if narrative:
        room["last_narrative"] = narrative
        if room is not entry:
            entry["last_narrative"] = narrative
    if entry.get("persistent") or (session_id and pw.player_meta(session_id)):
        _mark_persistent_deaths(entry, result, session_id)
        return
    if result.get("has_ended") and (result.get("has_won") or result.get("has_lost")):
        entry["run_ended"] = True
        entry["run_won"] = bool(result.get("has_won", False))
        entry["run_lost"] = bool(result.get("has_lost", False))
    if narrative:
        entry["last_narrative"] = narrative


def _run_flags_from_entry(entry: Dict[str, Any]) -> Dict[str, bool]:
    return {
        "has_ended": bool(entry.get("run_ended", False)),
        "has_won": bool(entry.get("run_won", False)),
        "has_lost": bool(entry.get("run_lost", False)),
    }


async def _adopt_sprite_descriptions(orchestrator: TurnOrchestrator) -> None:
    """Rewrite sprite_description to the sentence of the cached image, when one is reused.

    Jev is awaited here, before Imagine. A turn still returns without waiting
    for a new image to finish.
    """
    try:
        from core.sprites.sprite_manager import (
            bind_sprite_style,
            get_sprite_manager,
            reset_sprite_style,
            sprite_style_from_level,
        )

        mgr = get_sprite_manager()
        objects = orchestrator.session.current_objects or {}
        # A designer-picked sprite keeps its own description (see core/sprites/preview.py).
        pinned = sprite_preview.pinned_names(objects)
        style_token = bind_sprite_style(sprite_style_from_level(orchestrator.session.current_level_template()))
        try:
            await mgr.adopt_cached_descriptions({k: v for k, v in objects.items() if k not in pinned})
        finally:
            reset_sprite_style(style_token)
    except Exception as e:
        try:
            if log_error is not None:
                log_error("sprite_adopt_failed", e)
        except Exception:
            pass


def _ended_render_state(
    entry: Dict[str, Any],
    session_id: str,
    orchestrator: TurnOrchestrator,
    *,
    error: str = "Run has ended",
) -> RenderState:
    flags = _run_flags_from_entry(entry)
    room = _room_entry(entry, session_id) or entry
    return build_render_state(
        session_id=session_id,
        turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
        session_data=orchestrator.session.get_render_data(),
        narrative=entry.get("last_narrative", "") or room.get("last_narrative", "") or "",
        error=error,
        **flags,
    )


def _llm_provider() -> str:
    return llm_provider()


def _llm_key_env_for_provider(provider: str) -> str:
    return llm_key_env_for_provider(provider)


def _create_llm_client() -> BaseLLMClient | None:
    """Create a real LLM client for the /sessions turn loop if credentials exist."""
    try:
        return create_llm_client()
    except Exception:
        return None


def _get_or_create_session(session_id: str) -> Dict[str, Any]:
    entry = _find_session(session_id)
    if entry is not None:
        entry["last_activity"] = time.time()
        return entry

    repo = _get_repo()
    session = GameSession(repo)
    llm = _create_llm_client()
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=session_id)

    global _MOCK_MODE_WARNED
    if llm is None and not _MOCK_MODE_WARNED:
        provider = _llm_provider()
        key_env = _llm_key_env_for_provider(provider)
        print(
            f"[PromptWarrior] No {key_env} (or .env) found for LLM_PROVIDER={provider}.\n"
            "           → All new sessions will use MOCK responses (canned text).\n"
            "           → No real LLM calls → llm_logs/<session_id>/ will contain only an explanation file.\n"
            "           → To get real simulator output + full prompt/response logs, set the key and restart the backend."
        )
        _MOCK_MODE_WARNED = True

    if llm is None:
        # Proactively create the session's log directory with a clear marker.
        # This makes it obvious why the directory exists but has no real interactions.
        try:
            from core.logging.llm_interactions import get_session_log_dir
            d = get_session_log_dir(session_id)
            marker = d / "MOCK_MODE_NO_LLM_LOGS.txt"
            provider = _llm_provider()
            key_env = _llm_key_env_for_provider(provider)
            marker.write_text(
                "This session ran in MOCK mode (no real game LLM calls were made).\n\n"
                f"Reason: {key_env} was not available when the Python backend\n"
                f"created this orchestrator (LLM_PROVIDER={provider}).\n\n"
                "The thin Godot client (and any player) will see only canned mock responses.\n"
                "Real incoming/outgoing simulator prompts and responses are only logged\n"
                "when a valid key is present and the configured LLM client is used.\n\n"
                "To enable real LLM + logging:\n"
                f"  - Put {key_env}=... in python/.env (next to pyproject.toml), or\n"
                "  - Export it in the environment before starting the backend server.\n"
                "Then restart the core (uvicorn / python -m core.main) and create a new session.\n"
            )
        except Exception:
            pass  # Never break session creation because of logging setup

    now = time.time()
    entry = {
        "session": session,
        "orchestrator": orchestrator,
        "turn": 0,
        "created_at": now,
        "last_activity": now,
        "run_ended": False,
        "run_won": False,
        "run_lost": False,
        "last_narrative": "",
    }
    _sessions[session_id] = entry

    try:
        if get_metrics is not None:
            get_metrics().inc("sessions_created_total", 1)
        if log_structured is not None:
            log_structured("session_created", session_id=session_id, has_real_llm=llm is not None)
    except Exception:
        pass

    return entry


# ------------------------------------------------------------------
# Endpoints
# ------------------------------------------------------------------

@app.get("/health")
async def health_check() -> JSONResponse:
    """Liveness only. Paths and counters stay off this response."""
    return JSONResponse(
        content={
            "status": "healthy",
            "service": "prompt-warrior-core",
        }
    )


@app.get("/healthz")
@app.head("/healthz")
async def healthz() -> JSONResponse:
    """Render health check: cheap, no LLM. 503 while draining so traffic moves on."""
    return JSONResponse(
        status_code=503 if _draining else 200,
        content={
            "status": "draining" if _draining else "ok",
            "protocol_version": PROTOCOL_VERSION,
            "min_client_protocol": MIN_CLIENT_PROTOCOL,
            "build": SERVER_BUILD,
        },
    )


@app.get("/metrics")
async def metrics_endpoint(
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> JSONResponse:
    """Simple JSON metrics snapshot (counters). Use /health for combined view.
    When GAME_CLIENT_TOKEN is set (recommended for public deploys), the thin Godot
    client must send the token either as query param x_game_token or as header X-Game-Token.
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    try:
        snap = get_metrics().snapshot() if get_metrics is not None else {"counters": {}}
    except Exception:
        snap = {"counters": {}, "error": "metrics_unavailable"}
    return JSONResponse(content=snap)


@app.get("/")
@app.head("/")
async def root() -> dict:
    # In production (docs disabled) this is the only thing a direct visitor sees.
    # We explicitly support HEAD because Render's port scanner / health checks
    # often use HEAD / to verify the service is listening.
    return {
        "message": "Prompt Warrior backend. The game is played via the thin client.",
        "health": "/health",
    }


def _remember_screen_metrics(entry: Dict[str, Any], body: Any) -> None:
    """Keep the first valid client display size on the session. Invalid or missing values are ignored."""
    if body is None:
        return
    parsed = parse_screen_metrics(
        {
            "viewport_width": getattr(body, "viewport_width", None),
            "viewport_height": getattr(body, "viewport_height", None),
            "screen_width": getattr(body, "screen_width", None),
            "screen_height": getattr(body, "screen_height", None),
            "device_pixel_ratio": getattr(body, "device_pixel_ratio", None),
        }
    )
    if parsed:
        entry["screen_metrics"] = parsed


@app.post("/sessions", response_model=SessionCreateResponse)
async def create_session(
    body: SessionCreateRequest | None = Body(default=None),
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> SessionCreateResponse:
    """Create a new game session. The client must store the returned session_id.
    When GAME_CLIENT_TOKEN is configured, the (thin) client must send it.
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    sid = new_session_id()
    entry = _get_or_create_session(sid)  # eagerly create so /start works immediately
    entry["playtest_tags"] = {
        k: (getattr(body, k, None) if body is not None else None)
        for k in PLAYTEST_TAG_KEYS
    }
    host = mp.ensure_members(entry)[0]
    if body is not None:
        if body.language:
            lang = normalize_language(body.language)
            entry["language"] = lang
            host["language"] = lang
        if body.player_token:
            entry["player_token"] = str(body.player_token).strip()
        if body.resume_code:
            entry["resume_code"] = str(body.resume_code).strip().upper()
        if body.world:
            entry["requested_world"] = str(body.world).strip()
        if body.display_name:
            host["name"] = mp.clean_name(body.display_name, host.get("name", mp.HOST_DEFAULT_NAME))
        _remember_screen_metrics(entry, body)
    await _persist_session(sid)
    return SessionCreateResponse(
        session_id=sid,
        member_id=host["member_id"],
        player_token=str(entry.get("player_token") or ""),
        resume_code=str(entry.get("resume_code") or ""),
        language=str(entry.get("language") or "English"),
    )


def _make_persistent_room_entry(room_sid: str) -> Dict[str, Any]:
    """A live shared-room loop. Kept out of the per-player session store."""
    repo = _get_repo()
    session = GameSession(repo)
    llm = _create_llm_client()
    orchestrator = TurnOrchestrator(session, llm_client=llm, session_id=room_sid)
    orchestrator.arrival_client = _get_arrival_client()
    return {
        "session": session,
        "orchestrator": orchestrator,
        "turn": 0,
        "last_activity": time.time(),
        "world_version": 0,
        "edit_version": 0,
        "chain_pending": "",
        "chain_tick": 0,
        "room_history": [],
        "mp_pending": {},
        "mp_pending_ts": {},
        "mp_playing": False,
        "mp_seq": 0,
        "mp_steps": {},
        "open_notes": [],
        "live_edit_bases": {},
        "last_narrative": "",
    }


def _player_language(entry: Dict[str, Any], member: Dict[str, Any] | None = None) -> str:
    """This player's language: persistent save, then seat, then the session default."""
    meta = entry.get("persistent") or {}
    if isinstance(meta, dict) and meta.get("language"):
        return normalize_language(meta.get("language"))
    if member and member.get("language"):
        return normalize_language(member.get("language"))
    return normalize_language(entry.get("language") or "English")


async def _apply_player_language(
    state: RenderState,
    entry: Dict[str, Any],
    member: Dict[str, Any] | None = None,
) -> RenderState:
    meta = entry.get("persistent") or {}
    language = _player_language(entry, member)
    state.language = language
    state.player_token = str(meta.get("player_token") or entry.get("player_token") or "")
    state.resume_code = str(meta.get("resume_code") or entry.get("resume_code") or "")
    wid = str(meta.get("world_id") or "")
    state.persistent_world = wid
    state.persistent_world_shared = pw.is_world_shared(wid) if wid else True
    from core.api.language import is_english, sprite_view_source

    if is_english(language):
        state.sprite_view = sprite_view_source(state.objects or {})
        return state
    localized = await translate_render_fields(
        narrative=state.narrative or "",
        player_instructions=state.player_instructions or "",
        objects=state.objects or {},
        language=language,
        level_name=str(state.level_name or ""),
        suggestion=state.suggestion or "",
        pending_actions=state.pending_actions or "",
        store=get_world_store(),
    )
    state.narrative = localized["narrative"]
    state.player_instructions = localized["player_instructions"]
    state.sprite_view = localized["sprite_view"]
    state.suggestion = localized.get("suggestion", state.suggestion)
    state.pending_actions = localized.get("pending_actions", state.pending_actions)
    return state


async def _start_persistent_world(
    session_id: str,
    entry: Dict[str, Any],
    *,
    chosen_level: str,
    identity_src: Dict[str, Any],
    use_mock: bool,
) -> RenderState:
    _require_visible_level(chosen_level)
    repo = _get_repo()
    cfg = trusted_persistent_world_config(repo, chosen_level)
    if not cfg:
        raise HTTPException(status_code=400, detail="That scene is not a persistent world.")
    base_world = cfg["world"]
    default_access = realm_default_access(repo, base_world, chosen_level)
    requested_world = identity_src.get("world")
    if requested_world is None or str(requested_world).strip() == "":
        requested_world = entry.get("requested_world")
    explicit_world = requested_world_explicit(requested_world)
    resume_code = str(identity_src.get("resume_code") or entry.get("resume_code") or "").strip().upper()
    token = str(identity_src.get("player_token") or entry.get("player_token") or "").strip()
    store = get_world_store()
    saved = store.get_player_by_resume_code(resume_code) if resume_code else None
    if resume_code and saved is None:
        raise HTTPException(status_code=404, detail="Resume code not found")
    if saved is None and token:
        saved = store.get_player(token)
    if explicit_world:
        world_id = resolve_world_id(base_world, requested_world)
        existing_world = store.get_world(world_id)
        if existing_world is None:
            store.ensure_world(world_id, {"world": world_id, "shared": True})
        elif not store.is_world_shared(world_id):
            same_world_owner = bool(saved and str(saved.get("world_id") or "") == world_id)
            if not same_world_owner:
                pw.mark_world_shared(world_id, store=store)
    elif saved and world_belongs_to_realm(str(saved.get("world_id") or ""), base_world):
        # Resume without ?world= returns the player to the world they last saved.
        world_id = str(saved.get("world_id") or base_world)
    elif default_access == "private":
        world_id = new_private_world_id(base_world, store)
        store.ensure_world(world_id, {"world": world_id, "shared": False})
    else:
        world_id = base_world
        store.ensure_world(world_id, {"world": world_id, "shared": True})

    existing_same_world = bool(saved and str(saved.get("world_id") or "") == world_id)
    if existing_same_world:
        from core.sprites import player_sprites as _player_sprites

        if _player_sprites.player_sprite_regen_pending(str(saved.get("player_token") or "")):
            existing_same_world = False
    async with _world_name_lock(world_id):
        try:
            identity = pw.resolve_identity(
                player_token=str(identity_src.get("player_token") or entry.get("player_token") or ""),
                resume_code=resume_code,
                language=str(identity_src.get("language") or entry.get("language") or "English"),
                display_name=str(identity_src.get("display_name") or ""),
                world_id=world_id,
            )
        except (pw.DisplayNameTaken, DuplicateDisplayNameError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    room_id = pw.starting_room_for(identity, chosen_level, repo, world_id)
    room_sid = pw.room_session_id(world_id, room_id)
    async with _turn_lock(room_sid):
        state = await _start_persistent_world_locked(
            session_id,
            entry,
            world_id=world_id,
            room_id=room_id,
            identity=identity,
            use_mock=use_mock,
        )
    _schedule_player_sprite(session_id, new_player=not existing_same_world)
    return state


async def _start_persistent_world_locked(
    session_id: str,
    entry: Dict[str, Any],
    *,
    world_id: str,
    room_id: str,
    identity: Dict[str, Any],
    use_mock: bool,
) -> RenderState:
    repo = _get_repo()
    await _evict_duplicate_persistent_sessions(
        session_id,
        player_token=str(identity.get("player_token") or ""),
        resume_code=str(identity.get("resume_code") or ""),
    )
    if entry.get("persistent"):
        pw.leave_room(session_id, entry, remove_body=False)
    try:
        room = pw.join_room(
            player_session_id=session_id,
            player_entry=entry,
            world_id=world_id,
            room_id=room_id,
            identity=identity,
            repo=repo,
            make_entry=_make_persistent_room_entry,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    orchestrator: TurnOrchestrator = room["orchestrator"]
    orchestrator.session.hold_shared_transition = True
    orchestrator.session.persistent_shared_room = True
    room["use_mock"] = bool(use_mock)
    entry["use_mock"] = bool(use_mock)
    if int(room.get("turn", 0) or 0) <= 0:
        intro = orchestrator.session._level_initial_message or ""
        room["turn"] = 1
        room["last_narrative"] = intro
        pw.checkpoint_room(world_id, room_id)
        window = FIRST_LIVE_WINDOW_MS
        room["chain_pending"] = realm_live_clock_wait(orchestrator.session.current_level_template())
        room["chain_tick"] = 0
        room["last_reaction_window_ms"] = window
        room["window_opened_at"] = time.time()
        room["live_opening_used"] = True
    join_arrival_debug: List[Dict[str, Any]] = []
    entry["language"] = identity.get("language") or "English"
    entry["player_token"] = identity["player_token"]
    entry["resume_code"] = identity["resume_code"]
    _mp_sync_party(entry)
    if entry.get("pending_join_arrival") and entry.get("pending_arrival"):
        arrival_state = build_render_state(
            session_id=session_id,
            turn_number=int(room.get("turn", 1) or 1),
            session_data=orchestrator.session.get_render_data(),
            narrative=room.get("last_narrative") or orchestrator.session._level_initial_message or "",
        )
        dest = str((entry.get("pending_arrival") or {}).get("dest") or room_id)
        finished = await _finish_persistent_transition(
            session_id, entry, arrival_state, dest, use_mock=use_mock,
        )
        entry.pop("pending_join_arrival", None)
        room["last_narrative"] = finished.narrative or room.get("last_narrative") or ""
        pw.checkpoint_room(world_id, room_id)
        join_arrival_debug = list(finished.debug or [])
    session_data = orchestrator.session.get_render_data()
    narrative = room.get("last_narrative") or orchestrator.session._level_initial_message or ""
    state = build_render_state(
        session_id=session_id,
        turn_number=int(room.get("turn", 1) or 1),
        session_data=session_data,
        narrative=narrative,
    )
    state.live_clock = realm_live_clock(orchestrator.session.current_level_template()) or True
    pending = room.get("chain_pending", "") or ""
    if pending:
        state.pending_actions = pending
        state.chain_tick = int(room.get("chain_tick", 0) or 0)
        state.reaction_window_ms = int(room.get("last_reaction_window_ms", 0) or 0)
    if pending and not _mp_armed(session_id):
        window = int(room.get("last_reaction_window_ms", 0) or 0) or FIRST_LIVE_WINDOW_MS
        _mp_arm(session_id, window / 1000.0)
    member = mp.ensure_members(entry)[0]
    if join_arrival_debug:
        state.debug = list(state.debug or []) + join_arrival_debug
    stamped = _stamp_versions(state, entry, member)
    localized = await _apply_player_language(stamped, entry, member)
    meta = entry.get("persistent") or {}
    room_sid = str(meta.get("room_session_id") or "")
    others = [sid for sid in (pw.occupants(room_sid) if room_sid else []) if sid != session_id]
    if others:
        _ws_push_sessions(others)
    _reapply_player_sprites(session_id, entry)
    log_screen_size(session_id, entry=entry)
    return localized


@app.post("/sessions/{session_id}/start", response_model=RenderState)
async def start_session(
    session_id: str,
    use_mock: bool = False,
    starting_level: str | None = None,
    name: str | None = None,
    player_token: str | None = None,
    resume_code: str | None = None,
    language: str | None = None,
    body: SessionStartRequest | None = Body(default=None),
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Start a fresh run on the requested or configured starting level."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    _require_visible_level((starting_level or DEFAULT_STARTING_LEVEL or "00_prompt_warrior").strip())
    entry = _get_or_create_session(session_id)
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()
    member = _member_or_403(entry, x_member_id)
    if mp.is_multiplayer(entry) and not member.get("host"):
        raise HTTPException(status_code=403, detail="Only the host can start a new run.")
    if name:
        member["name"] = mp.clean_name(name, member.get("name", mp.HOST_DEFAULT_NAME))
    explicit_display = ""
    if body is not None:
        if body.display_name and str(body.display_name).strip():
            explicit_display = str(body.display_name).strip()
        elif body.name and str(body.name).strip():
            explicit_display = str(body.name).strip()
    if not explicit_display and name and str(name).strip():
        explicit_display = str(name).strip()
    identity_src = {
        "player_token": (body.player_token if body and body.player_token else player_token) or entry.get("player_token"),
        "resume_code": (body.resume_code if body and body.resume_code else resume_code) or entry.get("resume_code"),
        "language": (body.language if body and body.language else language) or entry.get("language"),
        # Do not fall back to the seat default "Player 1": that would overwrite a saved name on reload.
        "display_name": explicit_display,
        "name": name,
        "world": (body.world if body and body.world else None) or entry.get("requested_world"),
    }
    _remember_screen_metrics(entry, body)
    if identity_src.get("language"):
        lang = normalize_language(identity_src["language"])
        entry["language"] = lang
        member["language"] = lang
    chosen_preview = (starting_level or DEFAULT_STARTING_LEVEL or "00_prompt_warrior").strip()
    if trusted_persistent_world_config(_get_repo(), chosen_preview):
        return await _start_persistent_world(
            session_id, entry, chosen_level=chosen_preview, identity_src=identity_src, use_mock=use_mock
        )
    if is_lockstep_level(_get_repo().get_level(chosen_preview)):
        return await _start_lockstep_session(
            session_id, entry, chosen_level=chosen_preview, member=member, use_mock=use_mock
        )
    if is_timeline_level(_get_repo().get_level(chosen_preview)):
        return await _start_timeline_session(
            session_id, entry, chosen_level=chosen_preview, member=member, use_mock=use_mock
        )
    old_ls = entry.pop("lockstep_runner", None)
    if old_ls is not None:
        await old_ls.stop()
    old_tl = entry.pop("timeline_runner", None)
    if old_tl is not None:
        await old_tl.stop()
    _mp_reset(session_id, entry)
    orchestrator.session.prompt_notes = []
    entry["open_notes"] = []
    if len(mp.ensure_members(entry)) == 1:
        entry.pop("shared", None)  # a new run alone is single-player again
    _mp_sync_party(entry)

    _reset_run_flags(entry)
    entry["chain_pending"] = ""
    entry["chain_tick"] = 0
    _cancel_speculation(session_id)
    _forget_background_chain(session_id)
    orchestrator.session.designer_note = ""

    chosen_level = (starting_level or DEFAULT_STARTING_LEVEL or "00_prompt_warrior").strip()
    if not orchestrator.session._resolve_level_template(chosen_level):
        raise HTTPException(status_code=400, detail=f"Unknown starting level: {chosen_level}")

    tags_token = ledger.set_ledger_tags(_cost_tags(session_id, entry, "start"))
    buf = ledger.start_ledger_buffer()
    if is_telemetry_enabled():
        log_session_meta(session_id, entry=entry)
        note_attempt(session_id, entry=entry)
    try:
        result = await orchestrator.start_run(
            use_mock=use_mock,
            starting_level=chosen_level,
        )
    except Exception as exc:
        log_model_error(
            session_id,
            entry=entry,
            turn=None,
            level=chosen_level,
            trigger="start",
            commands=[],
            exc=exc,
        )
        raise
    finally:
        ledger.flush_ledger_buffer(buf, arrival_room=str(orchestrator.session.current_level_name or ""))
        ledger.reset_ledger_tags(tags_token)
    arrival = result.get("arrival") if isinstance(result, dict) else None
    if isinstance(arrival, dict) and arrival.get("ok") is False:
        log_model_error(
            session_id,
            entry=entry,
            turn=None,
            level=str(orchestrator.session.current_level_name or chosen_level),
            trigger="start",
            commands=[],
            message=str(arrival.get("error") or "Arrival model call failed"),
        )
    elif is_telemetry_enabled():
        note_success(session_id)

    entry["turn"] = 1
    entry["world_version"] = int(entry.get("world_version", 0)) + 1
    entry["recompute_blocked"] = False
    entry["live_edit_bases"] = {}
    _apply_run_result(entry, result, session_id)
    _mp_claim_bodies(entry)  # the level's body is ControlledBy the host
    hk.reset_session(entry, mp.ensure_members(entry), orchestrator.session.current_level_template())

    # Bind reused sprites to the description that was actually drawn, then render.
    await _adopt_sprite_descriptions(orchestrator)
    session_data = orchestrator.session.get_render_data()
    narrative = result.get("player_view", "") or ""
    flags = _run_flags_from_entry(entry)

    state = build_render_state(
        session_id=session_id,
        turn_number=entry["turn"],
        session_data=session_data,
        narrative=narrative,
        has_ended=flags["has_ended"],
        has_won=flags["has_won"],
        has_lost=flags["has_lost"],
        new_level=result.get("new_level", ""),
    )
    state.live_clock = realm_live_clock(orchestrator.session.current_level_template())
    state.debug = _drain_debug(orchestrator.debug_calls)
    # A restarted multiplayer run: the room is fresh, so each guest's body is added again.
    members = mp.ensure_members(entry)
    start = mp.starting_states(orchestrator.session.current_level_template())
    for m in members[1:]:
        m["in_room"] = False
        _open_note(entry, "join", mp.join_note(m["name"], m["body"], m["inventory"], members[0]["body"], start),
                   name=m["name"], body=m["body"])
    _live_clock_forget(session_id)
    entry["mp_steps"] = {}
    if state.live_clock and not flags["has_ended"]:
        # The live clock starts as soon as the game loads: the first tick is queued as "wait" and its
        # window is the opening window (no model output exists yet) or the model's last window.
        window = FIRST_LIVE_WINDOW_MS if not entry.get("live_opening_used") else \
            int(entry.get("last_reaction_window_ms", 0) or 0) or FIRST_LIVE_WINDOW_MS
        entry["live_opening_used"] = True
        idle_cmd = realm_live_clock_wait(orchestrator.session.current_level_template())
        entry["chain_pending"] = idle_cmd
        entry["chain_tick"] = 0
        entry["last_reaction_window_ms"] = window
        state.pending_actions = idle_cmd
        state.chain_tick = 0
        state.reaction_window_ms = window
        now_ts = time.time()
        entry["window_opened_at"] = now_ts
        entry["sp_deadline"] = now_ts + window / 1000.0
        if mp.is_multiplayer(entry):
            _mp_arm(session_id, window / 1000.0)
        else:
            _live_clock_arm(session_id, window / 1000.0 + OPENING_SLACK_SEC)
    if not entry.get("window_opened_at"):
        entry["window_opened_at"] = time.time()
    log_session_meta(session_id, entry=entry)
    log_screen_size(session_id, entry=entry)
    _ws_push(session_id, skip=member["member_id"])
    return await _apply_player_language(_stamp_versions(state, entry, member), entry, member)


@app.post("/sessions/{session_id}/close")
async def close_session(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """The player left the run (main menu, quit): forget it in memory and on disk."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    remaining_occupants: List[str] = []
    persistent_close = bool(entry is not None and entry.get("persistent"))
    if persistent_close:
        room_sid = _persistent_room_lock_id(session_id)
        async with _turn_lock(room_sid):
            remaining_occupants = _leave_persistent_player(session_id, entry)
    if entry is not None and mp.is_multiplayer(entry):
        async with _turn_lock(_mp_lock_id(session_id, entry)):
            entry = _find_session(session_id) or entry
            member = mp.find_member(entry, x_member_id or None)
            if member is None:
                return {"closed": False}
            if len(entry.get("members") or []) > 1:
                # Slot freed; the model removes their body. The session belongs to the server: it ends only
                # when the last member leaves (a leaving host passes the role on).
                _mp_leave(session_id, entry, member)
                return {"closed": False}
    if entry is not None:
        room = _room_entry(entry, session_id) or entry
        log_lifecycle_event(
            session_id, event="leave", turn=int(room.get("turn", entry.get("turn", 0)) or 0), entry=entry, member="Player"
        )
        if persistent_close:
            if not remaining_occupants:
                _mp_reset(room_sid if persistent_close else session_id, room)
        else:
            _mp_reset(session_id, entry)
    closed_entry = _sessions.pop(session_id, None)
    closed = closed_entry is not None
    if closed_entry is not None:
        tl_runner = closed_entry.pop("timeline_runner", None)
        if tl_runner is not None:
            try:
                await asyncio.wait_for(tl_runner.stop(), timeout=2.0)
            except Exception:
                pass
        ls_runner = closed_entry.pop("lockstep_runner", None)
        if ls_runner is not None:
            try:
                await asyncio.wait_for(ls_runner.stop(), timeout=2.0)
            except Exception:
                pass
        orch = closed_entry.get("orchestrator")
        # Shared room LLM clients stay open while other occupants remain.
        if not (persistent_close and remaining_occupants) and orch is not None and hasattr(orch, "close_llm_clients"):
            try:
                await asyncio.wait_for(orch.close_llm_clients(), timeout=2.0)
            except Exception:
                pass
    if remaining_occupants:
        _ws_push_sessions(remaining_occupants)
    _cancel_speculation(session_id)
    _forget_background_chain(session_id)
    _narration_feeds.pop(session_id, None)
    _turn_locks.pop(session_id, None)
    for sockets in (_ws_clients.pop(session_id, None) or {}).values():
        for ws in list(sockets):
            await _ws_close(ws)
    await asyncio.to_thread(_session_store.delete, session_id)
    return {"closed": closed}


@app.post("/sessions/{session_id}/step", response_model=RenderState)
async def step_player(
    session_id: str,
    body: StepRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Instant one-tile player step in Timeline primitives mode (no model call)."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id. Create one first.")
    ls_runner = entry.get("lockstep_runner")
    if ls_runner is not None:
        member = _member_or_403(entry, x_member_id)
        entry["last_activity"] = time.time()
        actor_key = str((member or {}).get("body") or "")
        res = await ls_runner.step_player(body.direction, actor=actor_key)
        state = await _lockstep_render_state(session_id, entry, member)
        state.step_cooldown_ms = int(res.get("cooldown_ms") or 0)
        state.step_blocked = bool(res.get("blocked", False))
        if res.get("step_seq") is not None:
            state.step_seq = int(res.get("step_seq") or 0)
        if res.get("step_result"):
            state.step_result = str(res.get("step_result"))
        return state
    runner = entry.get("timeline_runner")
    if runner is None or not runner.is_primitives_mode:
        raise HTTPException(status_code=400, detail="Instant step is only available in Timeline primitives or Lockstep mode.")
    member = _member_or_403(entry, x_member_id)
    entry["last_activity"] = time.time()
    actor_key = (member or {}).get("body") or "PlayerBody"
    res = await runner.step_player(body.direction, actor=actor_key)
    state = await _timeline_render_state(session_id, entry, member)
    state.step_cooldown_ms = int(res.get("cooldown_ms") or 0)
    state.step_blocked = bool(res.get("blocked", False))
    return state


@app.post("/sessions/{session_id}/command", response_model=RenderState)
async def send_command(
    session_id: str,
    body: CommandRequest,
    use_mock: bool = False,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Send a normal player command. This is the main game loop entry point."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    arrived_at = time.time()
    first = _find_session(session_id)
    if first is None:
        raise HTTPException(status_code=404, detail="Unknown session_id. Create one first.")
    if first.get("lockstep_runner") is not None:
        ls_runner: LockstepSessionRunner = first["lockstep_runner"]
        member = _member_or_403(first, x_member_id)
        first["last_activity"] = arrived_at
        if not body.continue_chain:
            actor_key = str((member or {}).get("body") or "")
            ls_runner.enqueue_player_command(body.command, actor=actor_key)
        return await _lockstep_render_state(session_id, first, member)
    if first.get("timeline_runner") is not None:
        runner: TimelineSessionRunner = first["timeline_runner"]
        member = _member_or_403(first, x_member_id)
        first["last_activity"] = arrived_at
        if not body.continue_chain:
            actor_key = (member or {}).get("body") or "PlayerBody"
            runner.enqueue_player_command(body.command, actor=actor_key)
        return await _timeline_render_state(session_id, first, member)
    if mp.is_multiplayer(first):
        return await _mp_command(session_id, first, body, use_mock, x_member_id, arrived_at=arrived_at)

    async with _turn_lock(session_id):
        entry = _find_session(session_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Unknown session_id. Create one first.")
        if body.request_id and entry.get("last_request_id") == body.request_id:
            # A retry of a turn that already finished (e.g. its connection dropped in a deploy).
            cached = entry.get("last_request_state")
            if cached:
                return RenderState(**cached)
        state = _stamp_versions(await _play_command(session_id, entry, body, use_mock, arrived_at=arrived_at), entry)
        if entry.get("persistent"):
            state = await _apply_persistent_tick_moves(
                session_id, entry, state,
                command=body.command, use_mock=use_mock, held_lock=session_id,
            )
            state = _stamp_versions(state, entry, _member_or_403(entry, x_member_id))
        state = await _apply_player_language(state, entry, _member_or_403(entry, x_member_id))
        if body.request_id:
            entry["last_request_id"] = body.request_id
            entry["last_request_state"] = state.model_dump()
        return state


async def _play_command(
    session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool,
    arrived_at: float | None = None,
) -> RenderState:
    """A command from the client. It takes the chain back from the server's background play:
    ticks the server played meanwhile come back in missed_ticks (a continue_chain with such
    ticks plays nothing new; it only hands them over)."""
    _disarm_chain_watch(session_id)
    _live_clock_disarm(session_id)  # the client takes the opening clock over
    _chain_hold.pop(session_id, None)
    if body.background_chain:
        _chain_clients.add(session_id)
    else:
        _chain_clients.discard(session_id)
    missed = _live_clock_missed.pop(session_id, []) + _chain_missed.pop(session_id, [])
    if missed and body.continue_chain and not entry.get("run_ended"):
        state = missed.pop()
        if not entry.get("chain_pending"):  # stopped after that tick was played
            state.pending_actions = ""
        state.debug = _missed_debug(missed) + list(state.debug or [])
        _arm_chain_watch(session_id, state, use_mock)  # still pending: the client may leave again
        return state
    state = await _play_tick(session_id, entry, body, use_mock, arrived_at=arrived_at)
    state.debug = _missed_debug(missed) + list(state.debug or [])  # the debug panel keeps every tick
    return state


def _mp_trigger(session_id: str, entry: Dict[str, Any], pending: Dict[str, str], chain: str,
                requester: str | None, steps_queued: bool = False) -> str:
    if pending:
        return "command"
    trigger = _chain_trigger(session_id, entry, chain, requester is None)
    if trigger == "timer" and steps_queued:
        return "queued step"  # nobody typed, but players' own queued steps play
    return trigger


def _cost_tags(session_id: str, entry: Dict[str, Any], trigger: str) -> Dict[str, Any]:
    """Tags written on every paid game call of this tick (costs.jsonl)."""
    members = _all_room_members(entry, session_id)
    return {
        "trigger": trigger,
        "multiplayer": bool(mp.is_multiplayer(entry) or len(members) > 1),
        "members": len(members),
        "room": str(getattr(entry["orchestrator"].session, "current_level_name", "") or ""),
    }


def _chain_trigger(session_id: str, entry: Dict[str, Any], pending: str, fired_by_timer: bool) -> str:
    """Why a chain tick (continue_chain) ran: catch-up (a room re-entered after being empty),
    queued step (the player's remaining steps), or timer (the clock's "wait" tick)."""
    session = entry["orchestrator"].session
    room = _room_entry(entry, session_id) or entry
    notes = list(getattr(session, "prompt_notes", []) or []) + [n.get("text", "") for n in room.get("open_notes") or []]
    if any(is_room_gap_note(n) for n in notes):
        return "catch-up"
    text = (pending or "").strip().lower()
    if text and not text.startswith(("wait", "i wait")):
        return "queued step"
    return "timer" if fired_by_timer else "command"


async def _play_tick(
    session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool,
    log_kind: str = "tick", speculate: bool = True, trigger: str | None = None,
    skip_member: str | None = None, arrived_at: float | None = None,
    telemetry_commands: list[dict[str, Any]] | None = None,
) -> RenderState:
    if trigger is None:
        if log_kind == "recompute":
            trigger = "recompute"
        elif body.continue_chain:
            trigger = _chain_trigger(
                session_id, entry, (_room_entry(entry, session_id) or entry).get("chain_pending", ""),
                log_kind == "background",
            )
        else:
            trigger = "command"
    tags_token = ledger.set_ledger_tags(_cost_tags(session_id, entry, trigger))
    buf = ledger.start_ledger_buffer()
    try:
        return await _play_tick_inner(
            session_id, entry, body, use_mock, log_kind, speculate, skip_member,
            trigger=trigger, arrived_at=arrived_at, telemetry_commands=telemetry_commands,
        )
    finally:
        room = _room_entry(entry, session_id) or entry
        room["last_tick_mono"] = time.monotonic()
        if room is not entry:
            entry["last_tick_mono"] = room["last_tick_mono"]
        ledger.flush_ledger_buffer(buf, arrival_room=str(entry["orchestrator"].session.current_level_name or ""))
        ledger.reset_ledger_tags(tags_token)


async def _play_tick_inner(
    session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool,
    log_kind: str = "tick", speculate: bool = True, skip_member: str | None = None,
    trigger: str = "command", arrived_at: float | None = None,
    telemetry_commands: list[dict[str, Any]] | None = None,
) -> RenderState:
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    room = _room_entry(entry, session_id) or entry
    if log_kind not in ("background", "multiplayer"):
        entry["last_activity"] = time.time()  # server-driven ticks never keep a session alive

    if entry.get("run_ended"):
        await _adopt_sprite_descriptions(orchestrator)
        return _ended_render_state(entry, session_id, orchestrator)
    prev_window_ms = int(room.get("last_reaction_window_ms", 0) or 0) or None
    prev_opened_at = room.get("window_opened_at")

    # Important: the thin client only sends normal game commands here.
    # Meta commands (snapshot, load, status, etc.) are intentionally unavailable.
    level_tpl = orchestrator.session.current_level_template()
    live = realm_live_clock(level_tpl)
    chain = tick_chain_enabled() or live  # a live-clock realm always plays in ticks
    command = body.command
    tick = 1
    if body.continue_chain:
        pending = room.get("chain_pending", "") if chain else ""
        if not pending:
            # Nothing queued (chain finished, replaced, or mode off): no turn is played.
            return _idle_render_state(entry, session_id, orchestrator)
        command = pending
        tick = int(room.get("chain_tick", 0)) + 1
    room["chain_pending"] = ""
    room["chain_tick"] = 0
    fixed = realm_fixed_tick(level_tpl)
    fixed_ms = realm_fixed_tick_ms(level_tpl)
    if fixed and not use_mock and log_kind != "multiplayer":
        # Single player: a tick starts on the global grid. A command waits for the next boundary;
        # a chain tick that arrives just after its boundary (grace) starts at once.
        wait = grid_wait_s(time.time(), fixed_ms, grace_s=0.25 if body.continue_chain else 0.0)
        if wait > 0:
            await asyncio.sleep(wait)
    # What a recompute needs to replay this tick as it was played (see recompute()).
    room["recompute_tick"] = {"continue_chain": body.continue_chain, "tick": tick}

    spec = _speculations.pop(session_id, None)
    accepted_speculation = False
    feed = _open_feed(session_id, body.request_id)
    publish = _narration_publisher(session_id, entry, feed, skip_member)
    if fixed:
        publish = None  # nothing shows before the boundary; the padded state carries the result
    orchestrator.arrival_client = _get_arrival_client()
    if is_telemetry_enabled() and trigger == "command":
        note_attempt(session_id, entry=entry)
    try:
        result = None
        if spec is not None:
            if body.continue_chain and spec.matches(command, orchestrator):
                # The tick was computed during the reaction window: show what it has narrated
                # so far, wait for the rest, and apply it.
                spec.attach(feed)
                try:
                    call = await spec.task
                except Exception:
                    call = None  # fall back to computing it now
                if call is not None:
                    accepted_speculation = True
                    orchestrator.session.backup_for_recompute(command)
                    result = await orchestrator.apply_turn(command, call, on_narration=publish)
            else:
                spec.cancel()  # the player typed something else (or the world changed)
        if result is None:
            result = await orchestrator.process_command(
                command,
                use_mock=use_mock,
                chain=chain,
                tick_router=None if (use_mock or not chain) else _get_tick_router(),
                on_narration=publish,
                log_kind=log_kind,
            )
    except Exception as exc:
        tel_commands = telemetry_commands
        if tel_commands is None:
            tel_commands = [{"member": "Player", "text": command, "reaction_ms": None}]
        log_model_error(
            session_id,
            entry=entry,
            turn=int(room.get("turn", entry.get("turn", 0)) or 0) or None,
            level=str(orchestrator.session.current_level_name or ""),
            trigger=trigger,
            commands=tel_commands,
            queued_input=command if (body.continue_chain or trigger == "queued step") else None,
            exc=exc,
        )
        raise
    finally:
        feed.finish()

    # Debug list labels: a used precompute looks like a tick; an unused one is marked discarded.
    for call in orchestrator.debug_calls:
        if call.get("kind") == "speculation":
            call["kind"] = "tick (precomputed)" if accepted_speculation else "speculation (discarded)"
    if spec is not None:
        _speculation_outcome(session_id, spec, "used" if accepted_speculation else "discarded")

    if result.get("safety_rejected"):
        session_data = orchestrator.session.get_render_data()
        state = build_render_state(
            session_id=session_id,
            turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
            session_data=session_data,
            narrative=result.get("player_view", "") or "",
            narrative_tone="safety",
            has_ended=False,
            has_won=False,
            has_lost=False,
        )
        state.debug = _drain_debug(orchestrator.debug_calls)
        return state

    if result.get("parse_failed"):
        log_model_error(
            session_id,
            entry=entry,
            turn=int(room.get("turn", entry.get("turn", 0)) or 0) or None,
            level=str(orchestrator.session.current_level_name or ""),
            trigger=trigger,
            commands=telemetry_commands or [{"member": "Player", "text": command}],
            queued_input=command if (body.continue_chain or trigger == "queued step") else None,
            parse_failed=True,
        )
        session_data = orchestrator.session.get_render_data()
        state = build_render_state(
            session_id=session_id,
            turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
            session_data=session_data,
            narrative=result.get("player_view", "") or "",
            has_ended=False,
            has_won=False,
            has_lost=False,
        )
        state.debug = _drain_debug(orchestrator.debug_calls)
        return state

    room["turn"] = int(room.get("turn", 0) or 0) + 1
    if room is not entry:
        entry["turn"] = room["turn"]
    room["world_version"] = int(room.get("world_version", 0) or 0) + 1
    room["recompute_blocked"] = False  # this tick's backup comes after any edit
    _apply_run_result(entry, result, session_id)
    try:
        if get_metrics is not None:
            get_metrics().inc("turns_processed_total", 1)
    except Exception:
        pass

    _after_tick_notes(entry)
    await _adopt_sprite_descriptions(orchestrator)
    session_data = orchestrator.session.get_render_data()
    narrative = result.get("player_view", "") or ""
    flags = _run_flags_from_entry(entry)

    state = build_render_state(
        session_id=session_id,
        turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
        session_data=session_data,
        narrative=narrative,
        has_ended=flags["has_ended"],
        has_won=flags["has_won"],
        has_lost=flags["has_lost"],
        new_level=result.get("new_level", ""),
    )
    state.debug = _drain_debug(orchestrator.debug_calls)
    if chain:
        level = orchestrator.session.current_level_template()  # the room after this tick
        state.live_clock = realm_live_clock(level)
        next_actions = (result.get("next_actions") or "").strip()
        if not next_actions and state.live_clock:
            next_actions = realm_live_clock_wait(level)  # the world does not wait for the player
        tick_cap = 10**9 if entry.get("persistent") or getattr(orchestrator.session, "persistent_shared_room", False) else realm_max_ticks(level)
        room_continues = not flags["has_ended"]
        if entry.get("persistent"):
            room_continues = any(
                not (_sessions.get(sid) or {}).get("run_ended")
                for sid in _room_occupant_sessions(entry, session_id)
            )
        if next_actions and tick < tick_cap and room_continues:
            room["chain_pending"] = next_actions
            room["chain_tick"] = tick
            state.pending_actions = next_actions
            state.chain_tick = tick
            # After a transition, the arrival tick's window replaces the departing tick's.
            # An arrival that left the section empty keeps the departing value. The cap is unchanged.
            window_ms = result.get("reaction_window_ms")
            arrival_window = (result.get("arrival") or {}).get("reaction_window_ms")
            if arrival_window is not None:
                window_ms = arrival_window
            state.reaction_window_ms = next_reaction_window_ms(window_ms)
            if realm_fixed_tick(level):
                # The next tick starts on the next boundary of the global grid.
                state.reaction_window_ms = max(0, int(grid_wait_s(time.time(), realm_fixed_tick_ms(level)) * 1000))
            room["last_reaction_window_ms"] = state.reaction_window_ms
            next_opened_at = time.time()
            room["window_opened_at"] = next_opened_at
            room["sp_deadline"] = next_opened_at + state.reaction_window_ms / 1000.0
            # No speculation after a level transition: the arrival just changed the room.
            if (
                speculate
                and not use_mock
                and tick_speculation_enabled(level)
                and not result.get("new_level")
            ):
                _start_speculation(session_id, orchestrator, next_actions)
    if not chain:
        room["window_opened_at"] = time.time()
    if fixed and not use_mock:
        # Updates land on the grid: an early result waits for the next boundary; a result that
        # missed its boundary (normal turn or arrival) waits for the following one.
        landing_level = orchestrator.session.current_level_template()
        if realm_fixed_tick(landing_level):
            pad = grid_wait_s(time.time(), realm_fixed_tick_ms(landing_level))
            if pad > 0:
                await asyncio.sleep(pad)
            if chain:
                state.reaction_window_ms = max(0, int(grid_wait_s(time.time() + 0.01, realm_fixed_tick_ms(landing_level)) * 1000))
                room["last_reaction_window_ms"] = state.reaction_window_ms
                room["sp_deadline"] = time.time() + state.reaction_window_ms / 1000.0
    if is_telemetry_enabled():
        tel = result.get("_telemetry") or {}
        timed_out = (trigger == "timer")
        if telemetry_commands is not None:
            tel_commands = telemetry_commands
            r_vals = [c["reaction_ms"] for c in tel_commands if c.get("reaction_ms") is not None]
            reaction_ms = None if (timed_out or not r_vals) else max(r_vals)
        elif timed_out or body.continue_chain:
            tel_commands = []
            reaction_ms = None
        else:
            if arrived_at is not None and prev_opened_at is not None:
                reaction_ms = max(0, round((arrived_at - float(prev_opened_at)) * 1000))
            else:
                reaction_ms = None
            tel_commands = [{"member": "Player", "text": body.command, "reaction_ms": reaction_ms}]
        win_ms = prev_window_ms if prev_window_ms is not None else (state.reaction_window_ms or None)
        queued_input = command if (body.continue_chain or trigger == "queued step") else None
        log_turn_trajectory(
            session_id,
            entry=entry,
            turn=int(room.get("turn", entry.get("turn", 0)) or 0),
            level=str(orchestrator.session.current_level_name or ""),
            trigger=trigger,
            window_ms=win_ms,
            reaction_ms=reaction_ms,
            timed_out=timed_out,
            commands=tel_commands,
            queued_input=queued_input,
            state_before_sha=tel.get("state_before_sha"),
            state_after_sha=tel.get("state_after_sha"),
            reasoning=tel.get("reasoning", ""),
            player_view=narrative,
            object_updates=tel.get("object_updates") or {},
            grid_delta=tel.get("grid_delta") or {},
            has_ended=flags["has_ended"],
            has_won=flags["has_won"],
            has_lost=flags["has_lost"],
            latency_ms=result.get("game_llm_latency_ms"),
        )
        note_success(session_id)
        arrival = result.get("arrival") if isinstance(result, dict) else None
        if isinstance(arrival, dict) and arrival.get("ok") is False:
            log_model_error(
                session_id,
                entry=entry,
                turn=int(room.get("turn", entry.get("turn", 0)) or 0) or None,
                level=str(orchestrator.session.current_level_name or ""),
                trigger=trigger,
                commands=telemetry_commands or [],
                message=str(arrival.get("error") or "Arrival model call failed"),
            )
    hold = _chain_hold.get(session_id)
    if hold == "stop":  # stopped while this tick was in flight: the tick stands, the rest is dropped
        room["chain_pending"] = ""
        room["chain_tick"] = 0
        state.pending_actions = ""
        _cancel_speculation(session_id)
    elif not hold:
        _arm_chain_watch(session_id, state, use_mock)
    return state


# ----------------------------------------------------------------------------
# Streamed narration and speculative chain ticks (runtime only, never persisted)
# ----------------------------------------------------------------------------

NARRATION_WAIT_SEC = 120.0


class _NarrationFeed:
    """The Player View of one turn as it streams in, for GET /sessions/{id}/narration."""

    def __init__(self, request_id: str | None):
        self.request_id = request_id
        self.text = ""
        self.done = False
        self.changed = asyncio.Event()

    def _wake(self) -> None:
        event, self.changed = self.changed, asyncio.Event()
        event.set()

    def publish(self, text: str) -> None:
        if text and text != self.text and not self.done:
            self.text = text
            self._wake()

    def finish(self) -> None:
        if not self.done:
            self.done = True
            self._wake()


_narration_feeds: Dict[str, _NarrationFeed] = {}
_feed_opened: Dict[str, asyncio.Event] = {}


def _open_feed(session_id: str, request_id: str | None) -> _NarrationFeed:
    old = _narration_feeds.get(session_id)
    if old is not None:
        old.finish()
    feed = _NarrationFeed(request_id)
    _narration_feeds[session_id] = feed
    event = _feed_opened.pop(session_id, None)
    if event is not None:
        event.set()
    return feed


class _Speculation:
    """The next chain tick's LLM call, started as soon as the previous tick is shown.

    Applied only if the player lets the chain go on and the world is unchanged; its
    narration reaches the client only after that (never during the reaction window).
    """

    def __init__(self, command: str, fingerprint: str):
        self.command = command
        self.fingerprint = fingerprint
        self.text = ""
        self.feed: _NarrationFeed | None = None
        self.task: asyncio.Task | None = None

    def on_narration(self, text: str) -> None:
        self.text = text
        if self.feed is not None:
            self.feed.publish(text)

    def matches(self, command: str, orchestrator: TurnOrchestrator) -> bool:
        return (self.task is not None and not self.task.cancelled() and self.command == command
                and self.fingerprint == orchestrator.state_fingerprint())

    def attach(self, feed: _NarrationFeed) -> None:
        self.feed = feed
        if self.text:
            feed.publish(self.text)

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()


_speculations: Dict[str, _Speculation] = {}


def _speculation_outcome(session_id: str, spec: "_Speculation", outcome: str) -> None:
    """Ledger follow-up: whether the speculative calls of this speculation were used or discarded."""
    if getattr(spec, "outcome_written", False):
        return
    spec.outcome_written = True

    async def write_when_done() -> None:
        task = spec.task
        if task is not None:
            await asyncio.wait([task])
        refs = list(getattr(spec, "ledger_ts", []) or [])
        if refs:
            ledger.write_ledger_event("speculation_outcome", session_id, outcome=outcome, refs=refs)

    try:
        asyncio.get_running_loop().create_task(write_when_done())
    except RuntimeError:
        pass


def _cancel_speculation(session_id: str) -> None:
    spec = _speculations.pop(session_id, None)
    if spec is not None:
        spec.cancel()
        _speculation_outcome(session_id, spec, "discarded")


def _start_speculation(session_id: str, orchestrator: TurnOrchestrator, command: str) -> None:
    """Precompute the next tick with the same models a played tick would use (the router
    and solver, or the main model when TICK_ROUTER=off). TICK_SPECULATE is the env switch;
    a scene TickSpeculate boolean overrides it."""
    router = _get_tick_router()
    if router is None and orchestrator.llm_client is None:
        return  # no model to precompute with
    _cancel_speculation(session_id)
    spec = _Speculation(command, orchestrator.state_fingerprint())
    spec.ledger_ts = []

    async def run_tagged() -> Any:
        token = ledger.set_ledger_tags(_cost_tags(session_id, entry_for_tags, "speculation"))
        buf = ledger.start_ledger_buffer()
        try:
            return await orchestrator.compute_turn(command, chain=True, tick_router=router,
                                                   on_narration=spec.on_narration, log_kind="speculation")
        finally:
            spec.ledger_ts = ledger.flush_ledger_buffer(buf)
            ledger.reset_ledger_tags(token)

    entry_for_tags = _sessions.get(session_id) or {"orchestrator": orchestrator}
    spec.task = asyncio.create_task(run_tagged())
    # A discarded speculation's error must not surface as "exception never retrieved".
    spec.task.add_done_callback(lambda t: t.cancelled() or t.exception())
    _speculations[session_id] = spec


# ----------------------------------------------------------------------------
# Background chain play (runtime only, never persisted)
#
# A hidden browser tab pauses the game client, so it stops asking for the next tick. After every
# tick that leaves actions pending, the server therefore arms a watch: if the client has not
# asked for the next tick by the time its reaction window (plus a little
# slack) is over, the server plays it itself, tick after tick, with the same logic as a client
# request (speculation, arrival, TICK_CHAIN_MAX). Each such tick's state is kept in order in
# _chain_missed and handed over with the client's next command (see _play_command).
# Any client command takes the chain back (the watch is dropped). Pause / stop (POST
# /sessions/{id}/chain) stop the watch too; a tick already in flight still finishes and is kept.
# ----------------------------------------------------------------------------

CHAIN_WATCH_SLACK_MS = 2000  # network and timer jitter on top of the client's own window

_chain_missed: Dict[str, list[RenderState]] = {}
_chain_hold: Dict[str, str] = {}  # "pause" | "stop": the player held the chain; no background play
_chain_clients: set[str] = set()  # sessions whose client takes missed ticks and reports pause/stop


class _ChainWatch:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.playing = False


_chain_watch: Dict[str, _ChainWatch] = {}


def _disarm_chain_watch(session_id: str) -> None:
    watch = _chain_watch.pop(session_id, None)
    if watch is not None and watch.task is not None and not watch.playing:
        watch.task.cancel()  # a tick already in flight is never cut short


def _forget_background_chain(session_id: str) -> None:
    _disarm_chain_watch(session_id)
    _chain_missed.pop(session_id, None)
    _chain_hold.pop(session_id, None)
    _chain_clients.discard(session_id)


def _chain_watch_delay(state: RenderState) -> float:
    """Seconds until the server plays a missed tick: the model's window, plus slack."""
    return (max(state.reaction_window_ms, 0) + CHAIN_WATCH_SLACK_MS) / 1000.0


def _arm_chain_watch(session_id: str, state: RenderState, use_mock: bool) -> None:
    _disarm_chain_watch(session_id)
    if (use_mock or not state.pending_actions or not tick_background_enabled()
            or session_id not in _chain_clients):
        return
    watch = _ChainWatch()
    watch.task = asyncio.create_task(_background_tick(session_id, watch, _chain_watch_delay(state)))
    _chain_watch[session_id] = watch


async def _background_tick(session_id: str, watch: _ChainWatch, delay: float) -> None:
    try:
        await asyncio.sleep(delay)
        async with _turn_lock(session_id):
            entry = _find_session(session_id)
            if (entry is None or _chain_watch.get(session_id) is not watch or _draining
                    or not entry.get("chain_pending")):
                return  # the client took over, the chain was held, or the server is going down
            if not _client_recent(session_id, BACKGROUND_PRESENCE_SEC):
                return  # the tab is closed: keep the chain for when the player comes back
            watch.playing = True
            log_lifecycle_event(session_id, event="tab_hidden", turn=int(entry.get("turn", 0)), entry=entry)
            body = CommandRequest(command="(chain)", continue_chain=True)
            state = await _play_tick(session_id, entry, body, False, log_kind="background")
            _chain_missed.setdefault(session_id, []).append(state)
            await _persist_session(session_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"[PromptWarrior] background chain tick failed: {e!r}")
    finally:
        if _chain_watch.get(session_id) is watch:
            _chain_watch.pop(session_id, None)


class ChainHoldRequest(BaseModel):
    action: Literal["pause", "stop"]


@app.post("/sessions/{session_id}/chain")
async def hold_chain(
    session_id: str,
    body: ChainHoldRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """The player paused or stopped the chain: the server stops playing it in the background.

    pause keeps the remaining actions (continue_chain resumes them); stop drops them. A tick
    already in flight still finishes; its state is delivered with the next command. Any
    command, or the next continue_chain, lifts the hold.
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    if mp.is_multiplayer(entry):
        return {"ok": True, "ignored": "multiplayer"}  # the server owns the clock
    if body.action == "pause" and realm_live_clock(
            entry["orchestrator"].session.current_level_template()):
        return {"ok": True, "ignored": "live_clock"}  # the clock of a live-clock realm never pauses
    _disarm_chain_watch(session_id)
    _chain_hold[session_id] = body.action
    if body.action == "stop":
        entry["chain_pending"] = ""
        entry["chain_tick"] = 0
        _cancel_speculation(session_id)
    return {"ok": True}


@app.get("/sessions/{session_id}/narration")
async def narration_stream(
    session_id: str,
    request_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> StreamingResponse:
    """Narration of the turn sent with this request_id, as it is generated.

    NDJSON lines {"text": <Player View so far>} (the whole text each time, not deltas),
    then {"done": true}. The turn's final state still comes from its /command response.
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    stream_entry = _find_session(session_id)
    skip_english_stream = bool(
        stream_entry is not None and not is_english(_player_language(stream_entry))
    )

    async def lines():
        loop = asyncio.get_running_loop()
        deadline = loop.time() + NARRATION_WAIT_SEC
        feed = _narration_feeds.get(session_id)
        while feed is None or feed.request_id != request_id:
            remaining = deadline - loop.time()
            if remaining <= 0:
                yield '{"done": true}\n'
                return
            event = _feed_opened.setdefault(session_id, asyncio.Event())
            try:
                await asyncio.wait_for(event.wait(), timeout=min(remaining, 5.0))
            except asyncio.TimeoutError:
                pass
            feed = _narration_feeds.get(session_id)
        sent = ""
        while True:
            changed = feed.changed
            if feed.text and feed.text != sent:
                sent = feed.text
                if not skip_english_stream:
                    yield json.dumps({"text": sent}, ensure_ascii=False) + "\n"
            if feed.done:
                break
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(changed.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                break
        yield '{"done": true}\n'

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _idle_render_state(entry: Dict[str, Any], session_id: str, orchestrator: TurnOrchestrator) -> RenderState:
    """Current state without playing a turn (a continue_chain with nothing queued)."""
    flags = _run_flags_from_entry(entry)
    room = _room_entry(entry, session_id) or entry
    return build_render_state(
        session_id=session_id,
        turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
        session_data=orchestrator.session.get_render_data(),
        narrative=entry.get("last_narrative", "") or room.get("last_narrative", "") or "",
        **flags,
    )


_tick_router = None
_tick_router_failed = False


def _get_tick_router():
    """Shared Haiku/Muse tick router (built once). None without OPEN_ROUTER_API_KEY, or with
    TICK_ROUTER=off (then every tick goes to the session's own model)."""
    global _tick_router, _tick_router_failed
    if os.getenv("TICK_ROUTER", "on").strip().lower() == "off":
        return None
    if _tick_router is None and not _tick_router_failed:
        try:
            _tick_router = create_tick_router()
        except Exception as e:
            _tick_router_failed = True
            print(f"[PromptWarrior] TICK_CHAIN is on but the tick router could not be built: {e}")
    return _tick_router


_arrival_client = None
_arrival_client_failed = False


def _get_arrival_client():
    """Shared arrival-call model (TICK_ARRIVAL_*), built once; None when it can't be built
    (then the session's own simulator model makes the arrival call)."""
    global _arrival_client, _arrival_client_failed
    if _arrival_client is None and not _arrival_client_failed:
        try:
            _arrival_client = create_arrival_client()
        except Exception as e:
            _arrival_client_failed = True
            print(f"[PromptWarrior] The arrival model could not be built, using the simulator model: {e}")
    return _arrival_client


@app.post("/sessions/{session_id}/recompute", response_model=RenderState)
async def recompute(
    session_id: str,
    use_mock: bool = False,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Re-run the last command from backup (debug aid, same as headless).
    Protected by client token in production deploys.
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    if not realm_recompute_enabled(orchestrator.session.current_level_template()):
        raise HTTPException(status_code=400, detail="Recompute is not available in this realm.")
    if mp.is_multiplayer(entry):
        raise HTTPException(status_code=409, detail="Recompute is off while playing together.")

    async with _turn_lock(session_id):
        if entry.get("run_ended"):
            await _adopt_sprite_descriptions(orchestrator)
            return _ended_render_state(entry, session_id, orchestrator)
        if entry.get("recompute_blocked"):
            raise HTTPException(
                status_code=409,
                detail="The scene was edited after the last tick. Recompute works again after the next tick.",
            )

        # Take the chain back: no background tick, no precomputed tick of the discarded outcome.
        _disarm_chain_watch(session_id)
        _chain_hold.pop(session_id, None)
        _chain_missed.pop(session_id, None)
        _cancel_speculation(session_id)

        if not orchestrator.session.restore_from_backup():
            raise HTTPException(status_code=400, detail="No backup available for recompute")
        command = orchestrator.session.last_player_input
        if not command:
            raise HTTPException(status_code=400, detail="No previous input to recompute")

        # Replay through the normal tick path, with the chain state the tick was played with.
        played = (_room_entry(entry, session_id) or entry).get("recompute_tick") or {}
        continue_chain = bool(played.get("continue_chain"))
        if continue_chain:
            room = _room_entry(entry, session_id) or entry
            room["chain_pending"] = command
            room["chain_tick"] = max(int(played.get("tick", 1)) - 1, 0)
        body = CommandRequest(command=command, continue_chain=continue_chain)
        member = _member_or_403(entry, x_member_id)
        return await _apply_player_language(
            _stamp_versions(await _play_tick(session_id, entry, body, use_mock, log_kind="recompute"), entry, member),
            entry,
            member,
        )


@app.get("/sessions/{session_id}/state", response_model=RenderState)
async def get_state(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Get the current render state without advancing the game (polling / reconnect)."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    entry["last_activity"] = time.time()
    if entry.get("lockstep_runner") is not None:
        entry["lockstep_runner"].touch()
        return await _lockstep_render_state(session_id, entry, _member_or_403(entry, x_member_id))
    if entry.get("timeline_runner") is not None:
        entry["timeline_runner"].touch()
        return await _timeline_render_state(session_id, entry, _member_or_403(entry, x_member_id))
    arrival_state: RenderState | None = None
    if entry.get("persistent") and entry.get("pending_join_arrival"):
        async with _turn_lock(_persistent_room_lock_id(session_id)):
            live = _find_session(session_id) or entry
            room = _room_entry(live, session_id) or live
            arrival_state = await _maybe_finish_join_arrival(
                session_id, live, use_mock=bool(live.get("use_mock") or room.get("use_mock")),
            )
            entry = live
    if mp.is_multiplayer(entry):
        state = await _mp_member_state(session_id, entry, _member_or_403(entry, x_member_id))
    else:
        member = _member_or_403(entry, x_member_id)  # a guest who left (or timed out) is no longer a player
        state = await _apply_player_language(
            _stamp_versions(await _current_render_state(session_id, entry), entry, member),
            entry,
            member,
        )
    if arrival_state is not None and arrival_state.debug:
        # The arrival ran inside this request; hand its debug entries to this player.
        state.debug = list(arrival_state.debug or []) + [
            c for c in (state.debug or []) if c not in (arrival_state.debug or [])
        ]
    return state


async def _current_render_state(session_id: str, entry: Dict[str, Any], adopt: bool = True) -> RenderState:
    """The current room without playing a turn (the narrative is the last turn's Player View)."""
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    if adopt:
        await _adopt_sprite_descriptions(orchestrator)
    session_data = orchestrator.session.get_render_data()

    # For a pure GET we have no fresh narrative; the last one is in the orchestrator.
    # The thin client normally drives via /command, so this is mostly for recovery.
    narrative = getattr(orchestrator, "_last_response_text", "")
    # Best effort: extract clean player view if we have the parser available
    try:
        from core.parser import ResponseParser
        parser = ResponseParser()
        sections = parser.parse_response_sections(narrative, json_reply=orchestrator._one_tool_3())
        if "player_view" in sections:
            narrative = sections["player_view"]
    except Exception:
        pass

    flags = _run_flags_from_entry(entry)
    room = _room_entry(entry, session_id) or entry
    if not narrative and (entry.get("last_narrative") or room.get("last_narrative")):
        narrative = entry.get("last_narrative") or room.get("last_narrative") or ""

    state = build_render_state(
        session_id=session_id,
        turn_number=int(room.get("turn", entry.get("turn", 0)) or 0),
        session_data=session_data,
        narrative=narrative,
        has_ended=flags["has_ended"],
        has_won=flags["has_won"],
        has_lost=flags["has_lost"],
    )
    state.live_clock = realm_live_clock(orchestrator.session.current_level_template())
    pending = room.get("chain_pending", "") or ""
    room_alive = True
    if entry.get("persistent"):
        room_alive = any(
            not (_sessions.get(sid) or {}).get("run_ended")
            for sid in _room_occupant_sessions(entry, session_id)
        ) or not entry.get("run_ended")
    if pending and not entry.get("run_ended") and room_alive:
        state.pending_actions = pending
        state.chain_tick = int(room.get("chain_tick", 0) or 0)
        state.reaction_window_ms = int(room.get("last_reaction_window_ms", 0) or 0)
    elif pending and entry.get("persistent") and room_alive:
        # A dead occupant still sees the room's queued chain; living occupants keep playing it.
        state.pending_actions = pending
        state.chain_tick = int(room.get("chain_tick", 0) or 0)
        state.reaction_window_ms = int(room.get("last_reaction_window_ms", 0) or 0)
    return state


def _peek_pending_dests(entry: Dict[str, Any]) -> List[str]:
    orch = entry.get("orchestrator")
    session = getattr(orch, "session", None) or entry.get("session")
    if session is None:
        return []
    return pw.destination_rooms_for_pending(session)


def _peek_pending_dest(entry: Dict[str, Any]) -> str:
    dests = _peek_pending_dests(entry)
    return dests[0] if dests else ""


def _keep_transition_payload(refreshed: RenderState, previous: RenderState) -> RenderState:
    """Keep the departing tick's debug, narrative, and level-change fields after a room refresh."""
    refreshed.debug = list(previous.debug or [])
    if previous.narrative:
        refreshed.narrative = previous.narrative
    if previous.new_level:
        refreshed.new_level = previous.new_level
    if previous.level_name:
        refreshed.level_name = previous.level_name
    return refreshed


@asynccontextmanager
async def _lock_dest_rooms(held_id: str, dest_sids: List[str]):
    """Hold source and destination room locks in sorted order to prevent deadlocks."""
    ids = sorted({held_id, *[sid for sid in dest_sids if sid]})
    extra = [sid for sid in ids if sid != held_id]
    if not extra:
        yield
        return
    held_lock = _turn_lock(held_id)
    acquired: List[Any] = []
    released_held = False
    try:
        if ids[0] == held_id:
            for sid in extra:
                lock = _turn_lock(sid)
                await lock.acquire()
                acquired.append(lock)
        else:
            held_lock.release()
            released_held = True
            for sid in ids:
                lock = _turn_lock(sid)
                await lock.acquire()
                if sid != held_id:
                    acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            lock.release()
        if released_held and not held_lock.locked():
            await held_lock.acquire()


@asynccontextmanager
async def _lock_dest_room(held_id: str, dest_sid: str):
    """Hold the destination room lock without inverting the source-room lock order."""
    async with _lock_dest_rooms(held_id, [dest_sid] if dest_sid else []):
        yield


async def _run_persistent_arrival(
    session_id: str,
    entry: Dict[str, Any],
    *,
    departing_view: str,
    use_mock: bool,
) -> Dict[str, Any]:
    """Arrival call in the destination shared room. Other occupants stay where they are."""
    info = entry.pop("pending_arrival", None) or {}
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    orchestrator.arrival_client = _get_arrival_client()
    member = mp.ensure_members(entry)[0]
    body = str(member.get("body") or "")
    inventory = str(member.get("inventory") or "")
    keys = [k for k in (info.get("persistency_keys") or []) if isinstance(k, str)]
    for key in (body, inventory):
        if key and key not in keys:
            keys.append(key)
    processed = {
        "persistency_keys": keys,
        "message_to_new_level": str(info.get("message_to_new_level") or ""),
    }
    room = _room_entry(entry, session_id) or entry
    room_sid = str((entry.get("persistent") or {}).get("room_session_id") or "")
    others = [sid for sid in (pw.occupants(room_sid) if room_sid else []) if sid != session_id]
    revisit = bool(others) or int(room.get("turn", 0) or 0) > 0
    return await orchestrator._arrive(
        processed,
        revisit,
        departing_view,
        use_mock=use_mock,
        previous_level_id=str(info.get("previous_level_id") or "") or None,
        shared_room=True,
    )


async def _finish_persistent_transition(
    session_id: str,
    entry: Dict[str, Any],
    state: RenderState,
    dest: str,
    *,
    use_mock: bool,
) -> RenderState:
    """Run the destination arrival, then refresh render state without dropping debug."""
    arrival = await _run_persistent_arrival(
        session_id, entry, departing_view=state.narrative or "", use_mock=use_mock,
    )
    if arrival.get("player_view"):
        state.narrative = arrival["player_view"]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    state.debug = list(state.debug or []) + _drain_debug(orchestrator.debug_calls)
    state.level_name = dest
    state.new_level = dest
    refreshed = await _current_render_state(session_id, entry)
    return _keep_transition_payload(refreshed, state)


async def _maybe_finish_join_arrival(
    session_id: str, entry: Dict[str, Any], *, use_mock: bool = False,
) -> RenderState | None:
    """Place a joining or returning player when join left them off the grid.

    Returns the arrival state (with the arrival call's debug entries), or None if nothing ran.
    """
    if not entry.get("pending_join_arrival") or not entry.get("pending_arrival"):
        return None
    dest = str((entry.get("pending_arrival") or {}).get("dest") or "")
    if not dest:
        meta = entry.get("persistent") or {}
        dest = str(meta.get("room_id") or "")
    state = await _current_render_state(session_id, entry)
    finished = await _finish_persistent_transition(session_id, entry, state, dest, use_mock=use_mock)
    entry.pop("pending_join_arrival", None)
    return finished


def _pending_from_event_transitions(session: GameSession, transitions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extract carried payloads for Transitions emitted by an event tick."""
    pending: List[Dict[str, Any]] = []
    for item in transitions or []:
        if not isinstance(item, dict):
            continue
        persist_keys = list(item.get("persistency_keys") or [])
        data, behaviors = session.extract_persistent_payload(persist_keys)
        pending.append({
            "target_level": item.get("target_level") or "",
            "persistency_keys": persist_keys,
            "message_to_new_level": item.get("message_to_new_level") or "",
            "persistent_player_data": data,
            "persistent_player_behaviors": behaviors,
        })
    return pending


async def _run_world_event_tick(
    room: Dict[str, Any],
    event: Dict[str, Any],
    *,
    use_mock: bool,
) -> Dict[str, Any]:
    """One arrival/event tick in the destination room. Placement stays with the model."""
    orchestrator: TurnOrchestrator = room["orchestrator"]
    orchestrator.arrival_client = _get_arrival_client()
    processed = {
        "persistency_keys": list(event.get("persistency_keys") or []),
        "message_to_new_level": str(event.get("message_to_new_level") or ""),
    }
    revisit = int(room.get("turn", 0) or 0) > 0
    arrival = await orchestrator._arrive(
        processed,
        revisit,
        "",
        use_mock=use_mock,
        previous_level_id=str(event.get("previous") or "") or None,
        shared_room=True,
        event=True,
    )
    room["turn"] = int(room.get("turn", 0) or 0) + 1
    view = str(arrival.get("player_view") or "")
    if view:
        room["last_narrative"] = view
        room["room_history"] = pw.append_history(room.get("room_history"), "(event)", view)
    return arrival


async def _deliver_world_events(
    events: List[Dict[str, Any]],
    *,
    use_mock: bool,
    held_sids: set,
) -> None:
    """Resolve NPC arrivals and cross-room signals, waking empty rooms up to the hop cap."""
    repo = _get_repo()
    for event in events or []:
        hop = int(event.get("hop") or 1)
        if hop > pw.MAX_EVENT_HOPS:
            continue
        dest = str(event.get("dest") or "")
        world_id = str(event.get("world_id") or "")
        if not dest or not world_id:
            continue
        dest_sid = pw.room_session_id(world_id, dest)
        lock = None
        acquired = False
        if dest_sid not in held_sids:
            lock = _turn_lock(dest_sid)
            await lock.acquire()
            acquired = True
            held_sids.add(dest_sid)
        try:
            room = pw.live_room_entry(dest_sid)
            if room is None:
                try:
                    room = pw.ensure_room(
                        world_id=world_id,
                        room_id=dest,
                        repo=repo,
                        make_entry=_make_persistent_room_entry,
                    )
                except Exception as exc:
                    print(f"[persistent] could not wake {dest!r}: {exc}")
                    continue
            generation = pw.begin_empty_room_wake(dest_sid)
            arrival = await _run_world_event_tick(room, event, use_mock=use_mock)
            await _after_world_event_tick(
                world_id=world_id,
                dest=dest,
                dest_sid=dest_sid,
                room=room,
                event=event,
                arrival=arrival,
                hop=hop,
                ticks_done=1,
                generation=generation,
                use_mock=use_mock,
                held_sids=held_sids,
            )
        finally:
            if acquired and lock is not None:
                held_sids.discard(dest_sid)
                lock.release()


async def _deliver_event_tick_transitions(
    *,
    world_id: str,
    dest: str,
    dest_sid: str,
    room: Dict[str, Any],
    arrival: Dict[str, Any],
    hop: int,
    use_mock: bool,
    held_sids: set,
) -> None:
    """Send Transitions from an event or continuation tick, respecting the hop cap."""
    occupants = pw.occupants(dest_sid)
    if occupants:
        pw.checkpoint_room(world_id, dest, empty=False)
        pw.bump_world_version()
        _ws_push_sessions(occupants)
    if hop < pw.MAX_EVENT_HOPS:
        pending = _pending_from_event_transitions(
            room["session"], list(arrival.get("transitions") or []),
        )
        blocked = set()
        for sid in occupants:
            other = _sessions.get(sid)
            if other is None:
                continue
            member = (mp.ensure_members(other) or [{}])[0]
            blocked.update(k for k in (member.get("body"), member.get("inventory")) if k)
        next_events = pw.route_world_transitions(
            world_id=world_id,
            source_room=dest,
            source_session=room["session"],
            pending=pending,
            hop=hop + 1,
            repo=_get_repo(),
            make_entry=_make_persistent_room_entry,
            blocked_keys=blocked,
        )
        await _deliver_world_events(next_events, use_mock=use_mock, held_sids=held_sids)


async def _after_world_event_tick(
    *,
    world_id: str,
    dest: str,
    dest_sid: str,
    room: Dict[str, Any],
    event: Dict[str, Any],
    arrival: Dict[str, Any],
    hop: int,
    ticks_done: int,
    generation: int,
    use_mock: bool,
    held_sids: set,
) -> None:
    """Apply one event tick, then continue, stop, or hibernate an empty room."""
    was_occupied = bool(pw.occupants(dest_sid))
    await _deliver_event_tick_transitions(
        world_id=world_id,
        dest=dest,
        dest_sid=dest_sid,
        room=room,
        arrival=arrival,
        hop=hop,
        use_mock=use_mock,
        held_sids=held_sids,
    )
    now_occupied = bool(pw.occupants(dest_sid))
    continue_flag = bool(arrival.get("continue")) and not now_occupied
    if pw.empty_room_should_continue(dest_sid, generation, ticks_done, continue_flag):
        previous = str(event.get("previous") or "")

        async def _follow_up(active_generation: int) -> None:
            await _continue_empty_room_event(
                world_id=world_id,
                dest=dest,
                hop=hop,
                previous=previous,
                ticks_done=ticks_done,
                generation=active_generation,
                use_mock=use_mock,
            )

        pw.schedule_empty_room_continuation(dest_sid, generation, _follow_up)
        return
    if not now_occupied:
        pw.hibernate_empty_room(world_id, dest)
    elif not was_occupied:
        pw.checkpoint_room(world_id, dest, empty=False)


async def _continue_empty_room_event(
    *,
    world_id: str,
    dest: str,
    hop: int,
    previous: str,
    ticks_done: int,
    generation: int,
    use_mock: bool,
) -> None:
    """One follow-up empty-room tick after a Continue=true event wake."""
    dest_sid = pw.room_session_id(world_id, dest)
    lock = _turn_lock(dest_sid)
    await lock.acquire()
    held_sids = {dest_sid}
    try:
        if not pw.empty_room_continuation_current(dest_sid, generation):
            return
        room = pw.live_room_entry(dest_sid)
        if room is None:
            return
        event = {
            "dest": dest,
            "world_id": world_id,
            "hop": hop,
            "previous": previous,
            "persistency_keys": [],
            "message_to_new_level": (
                "The off-screen reaction in this room is still in motion."
            ),
        }
        arrival = await _run_world_event_tick(room, event, use_mock=use_mock)
        await _after_world_event_tick(
            world_id=world_id,
            dest=dest,
            dest_sid=dest_sid,
            room=room,
            event=event,
            arrival=arrival,
            hop=hop,
            ticks_done=ticks_done + 1,
            generation=generation,
            use_mock=use_mock,
            held_sids=held_sids,
        )
    finally:
        lock.release()


async def _apply_persistent_tick_moves(
    session_id: str,
    entry: Dict[str, Any],
    state: RenderState,
    *,
    command: str,
    use_mock: bool,
    held_lock: str,
) -> RenderState:
    """Move every leaving player named in Transitions, then arrive each of them."""
    meta = entry.get("persistent") or {}
    world_id = str(meta.get("world_id") or "")
    dest_sids = [
        pw.room_session_id(world_id, dest)
        for dest in _peek_pending_dests(entry)
        if dest
    ]
    async with _lock_dest_rooms(held_lock, dest_sids):
        moved = pw.after_tick(
            session_id,
            entry,
            command=command,
            player_view=state.narrative or "",
            repo=_get_repo(),
            make_entry=_make_persistent_room_entry,
            session_lookup=_sessions.get,
        )
        requester_state = state
        for item in moved:
            sid = str(item.get("session_id") or "")
            dest = str(item.get("dest") or "")
            other = _sessions.get(sid)
            if other is None or not dest:
                continue
            other["world_version"] = int(other.get("world_version", 0) or 0) + 1
            mover_state = requester_state if sid == session_id else await _current_render_state(sid, other)
            if sid != session_id:
                mover_state.debug = list(state.debug or [])
                mover_state.narrative = state.narrative
            finished = await _finish_persistent_transition(
                sid, other, mover_state, dest, use_mock=use_mock,
            )
            if sid == session_id:
                requester_state = finished
            else:
                box_member = (mp.ensure_members(other) or [{}])[0]
                _mp_inbox.setdefault(sid, {}).setdefault(box_member.get("member_id"), []).append(finished)
        events = list(entry.pop("pending_world_events", None) or [])
        if events:
            held = {held_lock, *[sid for sid in dest_sids if sid]}
            await _deliver_world_events(events, use_mock=use_mock, held_sids=held)
        return requester_state


# ------------------------------------------------------------------
# Cheat mode — behaviors editor (session-only, gated by CHEAT_MODE_ENABLED)
# ------------------------------------------------------------------


def _require_cheat_mode() -> None:
    if not CHEAT_MODE_ENABLED:
        raise HTTPException(
            status_code=403,
            detail="Cheat mode is disabled on this server.",
        )


def _behaviors_response_from_session(session: GameSession) -> BehaviorsResponse:
    snap = session.get_behaviors_snapshot()
    return BehaviorsResponse(
        level_name=snap["level_name"],
        behaviors=snap["behaviors"],
        initial_behaviors=snap["initial_behaviors"],
    )


def _behaviors_dicts_equal(a: Dict[str, str], b: Dict[str, str]) -> bool:
    if set(a.keys()) != set(b.keys()):
        return False
    return all(a[k] == b[k] for k in a)


def _log_behaviors_put(
    session_id: str,
    level_name: str,
    behaviors: Dict[str, str],
    *,
    moderation_approved: bool,
) -> None:
    key_count = len(behaviors)
    total_chars = sum(len(v) for v in behaviors.values())
    if log_structured is not None:
        log_structured(
            "cheat_behaviors_put",
            session_id=session_id,
            level_name=level_name,
            key_count=key_count,
            total_chars=total_chars,
            moderation_approved=moderation_approved,
        )


@app.get("/sessions/{session_id}/behaviors", response_model=BehaviorsResponse)
async def get_behaviors(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> BehaviorsResponse:
    """Return current and initial behaviors for the cheat-mode editor."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    _require_cheat_mode()

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    return _behaviors_response_from_session(orchestrator.session)


@app.put("/sessions/{session_id}/behaviors", response_model=BehaviorsResponse)
async def update_behaviors(
    session_id: str,
    body: BehaviorsUpdateRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> BehaviorsResponse:
    """Replace session behaviors after structural validation and Celeris moderation."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    _require_cheat_mode()

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    session: GameSession = orchestrator.session
    entry["last_activity"] = time.time()

    try:
        normalized = validate_behaviors_dict(body.behaviors)
    except BehaviorsValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if _behaviors_dicts_equal(normalized, session.current_behaviors):
        return _behaviors_response_from_session(session)

    try:
        result: ModerationResult = await moderate_behaviors(normalized)
    except ModerationUnavailableError as e:
        raise HTTPException(
            status_code=503,
            detail="Content safety check unavailable. Try again.",
        ) from e

    if not result.approved:
        detail = result.reason or "Proposed behaviors were rejected by content safety review."
        _log_behaviors_put(
            session_id,
            session.current_level_name or "",
            normalized,
            moderation_approved=False,
        )
        return JSONResponse(
            status_code=422,
            content=BehaviorsRejectedResponse(detail=detail).model_dump(),
        )

    session.update_behaviors(normalized)
    _log_behaviors_put(
        session_id,
        session.current_level_name or "",
        normalized,
        moderation_approved=True,
    )
    return _behaviors_response_from_session(session)


@app.post("/sessions/{session_id}/behaviors/reset", response_model=BehaviorsResponse)
async def reset_behaviors(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> BehaviorsResponse:
    """Restore behaviors to the snapshot from when the current level was loaded."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    _require_cheat_mode()

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    orchestrator.session.reset_behaviors_to_initial()
    return _behaviors_response_from_session(orchestrator.session)


# ------------------------------------------------------------------
# Level editor — read-only snapshot + stateless validation (not cheat-gated)
# ------------------------------------------------------------------


def _require_game_token(
    x_game_token: str | None,
    x_game_token_header: str | None,
) -> None:
    """Play and editor routes. Open only when GAME_CLIENT_TOKEN is unset."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")


@app.get("/sessions/{session_id}/level-snapshot", response_model=LevelSnapshotResponse,
         response_model_exclude_none=True)
async def get_level_snapshot(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> LevelSnapshotResponse:
    """Return live session grid/objects/behaviors for the level editor."""
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()
    room = _room_entry(entry, session_id) or entry

    snap = orchestrator.session.get_level_editor_snapshot()
    # The live room is the base of a later live apply (see core.api.live_edit).
    member = _member_or_403(entry, x_member_id)
    base_id = remember_live_base(room, snap, member["member_id"])
    room["last_editor_snapshot"] = {"level_name": orchestrator.session.current_level_name or "",
                                    "snapshot": copy.deepcopy(snap)}
    await _persist_session(session_id)
    return LevelSnapshotResponse(**snap, base_id=base_id, edit_version=int(room.get("edit_version", 0)))


@app.post("/sessions/{session_id}/level/validate", response_model=LevelValidateResponse)
async def validate_level_behaviors(
    session_id: str,
    body: LevelValidateRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LevelValidateResponse:
    """Structural + Celeris moderation check for level editor behaviors (no persistence)."""
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    entry["last_activity"] = time.time()

    try:
        # Opening a level must not be blocked by long rules (the client shows a warning).
        # The length limit is still enforced by every save path (apply, register, sync,
        # cheat mode, patches); count and payload-size caps and moderation still apply here.
        normalized = validate_behaviors_dict(body.behaviors, allow_long_rules=True)
    except BehaviorsValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        result: ModerationResult = await moderate_behaviors(normalized)
    except ModerationUnavailableError as e:
        raise HTTPException(
            status_code=503,
            detail="Content safety check unavailable. Try again.",
        ) from e

    if not result.approved:
        detail = result.reason or "Proposed behaviors were rejected by content safety review."
        return JSONResponse(
            status_code=422,
            content=BehaviorsRejectedResponse(detail=detail).model_dump(),
        )

    return LevelValidateResponse(approved=True)


def _validate_level_apply_structural(body: LevelApplyRequest, *, require_name: bool = False) -> None:
    """Shared structural checks for apply/register/sync (no moderation)."""
    try:
        validate_level_structure(body, require_name=require_name)
    except LevelStructureError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _check_dungeon_rules(session: GameSession, body: LevelApplyRequest) -> None:
    """400 when applying `body` would give its dungeon a second entry level or more than
    DUNGEON_MAX_LEVELS levels, counting published levels and the session's library."""
    name = GameSession.normalize_level_stem(body.level_name or "")
    if not name:
        return
    repo = session.level_repo
    before: Dict[str, Any] = merge_levels(
        {n: repo.get_level(n) or {} for n in repo.list_levels()}, session.get_registered_levels()
    )
    after = dict(before)
    after[name] = {"Behaviors": body.Behaviors or {}, "Entrypoint": bool(body.Entrypoint)}
    problems = check_dungeon_change([name], before, after)
    if problems:
        raise HTTPException(status_code=400, detail=" ".join(problems))


@app.get("/patch-notes")
async def get_patch_notes(
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> JSONResponse:
    """The start screen's patch notes (python/data/patch_notes.json), read fresh on each call."""
    _require_game_token(x_game_token, x_game_token_header)
    return JSONResponse(content=load_patch_notes(), headers={"Cache-Control": "no-cache"})


@app.get("/levels/catalog", response_model=LevelCatalogResponse)
async def get_levels_catalog(
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LevelCatalogResponse:
    """List disk levels and entrypoint flags for the play picker."""
    _require_game_token(x_game_token, x_game_token_header)
    repo = _get_repo()
    hidden = _hidden_levels()
    entries = [LevelCatalogEntry(**item) for item in repo.list_catalog() if item["name"] not in hidden]
    return LevelCatalogResponse(levels=entries)


@app.post("/sessions/{session_id}/levels/sync", response_model=LevelSyncResponse)
async def sync_session_levels(
    session_id: str,
    body: LevelSyncRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LevelSyncResponse:
    """Bulk-register client library levels into the session overlay (structural checks only)."""
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    registered, failed = register_library_levels(orchestrator.session, body.levels)
    return LevelSyncResponse(registered=registered, failed=failed)


@app.post("/levels/play-from-start", response_model=PlayFromStartResponse)
async def play_from_start(
    body: PlayFromStartRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> PlayFromStartResponse:
    """Pick the Entrypoint level whose dungeon contains `level` (published levels + client library).

    Read-only and session-free, so the editor can fill its start dropdown before playing.
    """
    _require_game_token(x_game_token, x_game_token_header)
    repo = _get_repo()
    published = {name: repo.get_level(name) or {} for name in repo.list_levels()}
    library = {
        GameSession.normalize_level_stem(str(name)) or str(name): data
        for name, data in (body.levels or {}).items()
    }
    level_name = GameSession.normalize_level_stem(body.level) or body.level.strip()
    merged = merge_levels(published, library)
    result = resolve_play_from_start(level_name, merged, body.last_entrypoint)
    return PlayFromStartResponse(
        entrypoint=result.entrypoint,
        reason=result.reason,
        candidates=result.candidates,
        entrypoints=result.entrypoints,
        warning=entrypoint_warning(level_name, merged) if level_name in merged else "",
    )


@app.post("/sessions/{session_id}/levels/register", response_model=LevelRegisterResponse)
async def register_session_level(
    session_id: str,
    body: LevelApplyRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
):
    """Register one level in the session overlay (full validation + moderation)."""
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    _validate_level_apply_structural(body, require_name=True)
    _check_dungeon_rules(orchestrator.session, body)

    try:
        normalized_behaviors = validate_behaviors_dict(body.Behaviors or {})
    except BehaviorsValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        mod_result: ModerationResult = await moderate_behaviors(normalized_behaviors)
    except ModerationUnavailableError as e:
        raise HTTPException(status_code=503, detail="Content safety check unavailable. Try again.") from e

    if not mod_result.approved:
        detail = mod_result.reason or "Proposed behaviors were rejected by content safety review."
        return JSONResponse(
            status_code=422,
            content=BehaviorsRejectedResponse(detail=detail).model_dump(),
        )

    name = GameSession.normalize_level_stem(body.level_name)
    record = level_record(body, normalized_behaviors)
    record["level_name"] = name
    ok = orchestrator.session.register_level(name, record)
    if not ok:
        raise HTTPException(status_code=400, detail="Failed to register level.")
    return LevelRegisterResponse(ok=True, level_name=name)


@app.post("/sessions/{session_id}/level/apply")
async def apply_level(
    session_id: str,
    body: LevelApplyRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """Apply a full edited level.

    This endpoint **always** performs full validation:
    - Structural checks on grid/objects/level_name
    - Behaviors structural validation
    - Celeris content moderation on behaviors

    Only if everything passes do we mutate the live session.
    This centralizes moderation and prevents double execution on the Save path.
    mode "live" (with base_id from level-snapshot) merges the edit into the running room instead
    of replacing it (see core.api.live_edit); a stale base returns 409.
    """
    _require_game_token(x_game_token, x_game_token_header)
    _require_visible_level(body.level_name)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    _validate_level_apply_structural(body, require_name=True)
    _check_dungeon_rules(orchestrator.session, body)
    member = _member_or_403(entry, x_member_id)
    _validate_level_apply_structural(body, require_name=True)
    _check_dungeon_rules(orchestrator.session, body)
    room = _room_entry(entry, session_id) or entry
    if _is_live_apply(body, orchestrator):
        _check_live_base(room, orchestrator, body, member)  # checked again under the turn lock

    try:
        normalized_behaviors = validate_behaviors_dict(body.Behaviors or {})
    except BehaviorsValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        mod_result: ModerationResult = await moderate_behaviors(normalized_behaviors)
    except ModerationUnavailableError as e:
        raise HTTPException(status_code=503, detail="Content safety check unavailable. Try again.") from e

    if not mod_result.approved:
        detail = mod_result.reason or "Proposed behaviors were rejected by content safety review."
        return JSONResponse(
            status_code=422,
            content=BehaviorsRejectedResponse(detail=detail).model_dump(),
        )

    # All checks passed — apply. Checker notes are written to disk and do not reject the save.
    record = level_record(body, normalized_behaviors)

    async with _turn_lock(_room_id(session_id)):  # never in the middle of a tick
        entry = _find_session(session_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Unknown session_id")
        orchestrator = entry["orchestrator"]
        room = _room_entry(entry, session_id) or entry
        if _is_live_apply(body, orchestrator):
            return await _apply_live_edit(session_id, entry, orchestrator, body, record, member)
        if mp.is_multiplayer(entry) and _is_current_level(body, orchestrator):
            # Playing together the room is never replaced: an edit without a Load Current base
            # (a library copy, an assistant change) is merged against the room's design instead.
            # An old client sends no base: merge against the last copy the room handed to an editor
            # (so a player who moved since is not put back); else against the design.
            last = room.get("last_editor_snapshot") or {}
            level_now = orchestrator.session.current_level_name or ""
            if last.get("level_name") == level_now and last.get("snapshot"):
                design = copy.deepcopy(last["snapshot"])
            else:
                design = copy.deepcopy(orchestrator.session.current_level_template() or {})
            base = {"level_name": level_now, "snapshot": design}
            return await _apply_live_edit(session_id, entry, orchestrator, body, record, member, base=base)

        orchestrator.session.apply_level_data(record)
        _cancel_speculation(session_id)
        _note_scene_edit(entry, member.get("name", ""), f"replaced the scene with {body.level_name}", session_id)
        if mp.is_multiplayer(entry):
            # The fresh room has only the level's own player body: the model adds the others.
            orchestrator.session.prompt_notes.append(mp.replaced_note(mp.party(_all_room_members(entry, session_id))))
            room["mp_pending"] = {}

        # Editor apply replaces the live level — show its intro as the player-facing narrative.
        room["last_narrative"] = body.InitialMessage or ""
        orchestrator._last_response_text = ""

        level_name = orchestrator.session.current_level_name or ""
        return {"ok": True, "mode": "replace", "level_name": level_name,
                "edit_version": room["edit_version"], "world_version": room.get("world_version", entry.get("world_version", 0)),
                "last_edit": room.get("last_edit")}


STALE_EDIT_DETAIL = (
    "The scene changed since you loaded it (another edit, or the room changed). "
    "Press Load Current again, then redo your edit."
)


NOTE_MAX_TRIES = 6


def _open_note(entry: Dict[str, Any], kind: str, text: str, **check: Any) -> None:
    """A join/rename/leave/remove note that stays open (re-issued each tick) until the room shows it done."""
    room = _room_entry(entry) or entry
    session = room["orchestrator"].session
    room.setdefault("open_notes", []).append({"kind": kind, "text": text, "tries": 0, **check})
    if text not in session.prompt_notes:
        session.prompt_notes.append(text)


def _note_belongs_to(note: Dict[str, Any], member: Dict[str, Any], name: str = "") -> bool:
    """True when this open note is for the given member (id first, then the name it was issued under)."""
    mid = member.get("member_id")
    if mid and note.get("member_id"):
        return note.get("member_id") == mid
    want = name or member.get("name") or ""
    return bool(want) and note.get("name") == want


def _drop_member_notes(entry: Dict[str, Any], member: Dict[str, Any], name: str = "") -> None:
    """Remove this member's join/rename notes from the room and from the next prompt."""
    room = _room_entry(entry) or entry
    session = room["orchestrator"].session
    stale = [n for n in room.get("open_notes") or [] if _note_belongs_to(n, member, name)]
    if not stale:
        return
    stale_texts = {n.get("text") for n in stale}
    session.prompt_notes = [n for n in session.prompt_notes if n not in stale_texts]
    room["open_notes"] = [n for n in room.get("open_notes") or [] if n not in stale]


def _mp_lock_id(session_id: str, entry: Dict[str, Any] | None = None) -> str:
    """Turn lock for this session: the shared persistent room, else the session itself."""
    if entry is None:
        entry = _sessions.get(session_id)
    if (entry or {}).get("persistent") or pw.player_meta(session_id):
        return _persistent_room_lock_id(session_id)
    return session_id


def _mp_reserved_names(
    entry: Dict[str, Any],
    session_id: str = "",
    *,
    skip_member: Dict[str, Any] | None = None,
) -> set:
    room = _room_entry(entry, session_id) or entry
    session = room["orchestrator"].session
    return mp.reserved_object_names(
        (session.current_objects or {}).keys(),
        _all_room_members(entry, session_id),
        room.get("open_notes") or [],
        skip_member=skip_member,
    )


def _note_done(note: Dict[str, Any], objects: Dict[str, Any]) -> bool:
    kind = note.get("kind")
    if kind == "join":
        return bool(mp.find_body(objects, note.get("name", ""))) or note.get("body") in objects
    if kind == "rename":
        new = (note.get("body"), note.get("inventory"))
        made = bool(mp.find_body(objects, note.get("name", ""))) or note.get("body") in objects
        old_gone = all(not k or k in new or k not in objects for k in (note.get("old_body"), note.get("old_inventory")))
        return made and old_gone
    if kind == "leave":
        # Done once the body is gone; a leftover inventory object must not keep the note alive.
        keys = [k for k in note.get("keys") or [] if k]
        body = str(note.get("body") or (keys[0] if keys else ""))
        if not body:
            return True
        return body not in objects
    if kind == "remove":
        return all(k not in objects for k in note.get("keys") or [])
    return True


def _mp_claim_bodies(entry: Dict[str, Any]) -> None:
    """Each player's body is the object whose state says ControlledBy that player. The host takes the
    level's own body when no object names them yet (single-player start, a new room, a renamed host)."""
    room = _room_entry(entry) or entry
    session = room["orchestrator"].session
    objects = session.current_objects or {}
    members = _all_room_members(entry)
    names = {str(m.get("name", "")).lower() for m in members}
    busy = {n.get("name") for n in room.get("open_notes") or [] if n.get("kind") in ("join", "rename")}
    persistent = bool(entry.get("persistent") or room.get("persistent_room"))
    claimed = set()
    for m in members:
        others_bodies = {other.get("body") for other in members if other is not m and other.get("body")}
        others_bodies |= claimed
        if persistent:
            assigned = str(m.get("body") or "")
            if assigned and assigned in objects and assigned not in others_bodies:
                m["body"] = assigned
                claimed.add(assigned)
                continue
        key = mp.find_body(objects, m.get("name", ""))
        if key and key not in others_bodies:
            m["body"] = key
            claimed.add(key)
            continue
        if m.get("name") in busy or m.get("rename"):
            if m.get("body"):
                claimed.add(m.get("body"))
            continue  # the model is still creating or renaming this body
        candidate = m.get("body") if m.get("body") in objects else ""
        if candidate and candidate in others_bodies:
            candidate = ""
        if not candidate and m.get("host"):
            candidate = mp.level_body_key(objects)
            if candidate in others_bodies:
                candidate = ""
        obj = objects.get(candidate) if candidate else None
        if not isinstance(obj, dict) or mp.controlled_by(obj.get("state", "")).lower() in names:
            if m.get("body"):
                claimed.add(m.get("body"))
            continue
        obj["state"] = mp.with_controller(obj.get("state", ""), m["name"])
        if isinstance(session.current_states, dict) and candidate in session.current_states:
            session.current_states[candidate] = obj["state"]
        m["body"] = candidate
        claimed.add(candidate)


def _hotkeys_after_tick(entry: Dict[str, Any]) -> None:
    """Starter chants: a seat whose body first shows 'Class: <name>' for one of the realm's
    StarterChants classes gets that class's chant text in its first empty hotkey slot. The state
    stamped after the tick (response and pushes) carries the new slots."""
    session = entry["orchestrator"].session
    objects = session.current_objects or {}
    level = session.current_level_template()
    if not isinstance(level, dict) or not level.get("StarterChants"):
        return
    seats = [(entry, m) for m in mp.ensure_members(entry)]
    if entry.get("persistent"):
        seats = []
        for sid, other in pw.occupant_entries(str((entry.get("persistent") or {}).get("room_session_id") or ""), _sessions.get):
            for m in mp.ensure_members(other):
                seats.append((other, m))
        if not seats:
            seats = [(entry, m) for m in mp.ensure_members(entry)]
    for seat, m in seats:
        body = m.get("body", "")
        if body not in objects:
            body = mp.find_body(objects, m.get("name", ""))
        obj = objects.get(body) if body else None
        if isinstance(obj, dict):
            hk.apply_starter_chants(m, seat, obj.get("state", ""), level)


def _after_tick_notes(entry: Dict[str, Any]) -> None:
    """After each tick: track bodies by ControlledBy, and re-issue every note whose change has not
    happened yet (capped). A body nobody controls any more gets a remove note (shared sessions)."""
    room = _room_entry(entry) or entry
    session = room["orchestrator"].session
    objects = session.current_objects or {}
    if mp.is_multiplayer(entry) or entry.get("persistent"):
        _mp_adopt_renames(entry)
    _mp_claim_bodies(entry)
    _hotkeys_after_tick(entry)
    keep = []
    expired_members = set()
    present = _all_room_members(entry) if (mp.is_multiplayer(entry) or entry.get("persistent")) else mp.ensure_members(entry)
    present_names = {str(m.get("name") or "") for m in present if m.get("name")}
    present_ids = {m.get("member_id") for m in present if m.get("member_id")}
    present_bodies = {m.get("body") for m in present if m.get("body")}
    stale_leave_texts = set()
    for note in room.get("open_notes") or []:
        if note.get("kind") == "leave" and (
            (note.get("member_id") and note.get("member_id") in present_ids and not entry.get("persistent"))
            or (note.get("name") and note.get("name") in present_names)
            or (note.get("keys") and note["keys"][0] in present_bodies)
        ):
            # The player is connected again: their leave note is stale.
            stale_leave_texts.add(note.get("text"))
            continue
        if _note_done(note, objects):
            continue
        note["tries"] = int(note.get("tries", 0)) + 1
        if note["tries"] > NOTE_MAX_TRIES:
            if note.get("kind") == "rename" and note.get("member_id"):
                expired_members.add(note.get("member_id"))
            continue
        keep.append(note)
        if note["text"] not in session.prompt_notes:
            session.prompt_notes.append(note["text"])
    room["open_notes"] = keep
    if stale_leave_texts:
        kept_texts = {n.get("text") for n in keep}
        session.prompt_notes = [
            t for t in session.prompt_notes if t not in stale_leave_texts or t in kept_texts
        ]
    if expired_members:
        open_rename_ids = {n.get("member_id") for n in keep if n.get("kind") == "rename"}
        for m in _all_room_members(entry):
            if m.get("member_id") in expired_members and m.get("member_id") not in open_rename_ids:
                m.pop("rename", None)
    if not mp.is_multiplayer(entry) and not entry.get("persistent"):
        return
    members = _all_room_members(entry)
    owned = {m.get("body") for m in members} | {m.get("inventory") for m in members}
    for m in members:
        rename = m.get("rename") or {}
        owned |= {rename.get("body"), rename.get("inventory")}
    covered = set()
    for n in keep:
        covered |= {n.get("old_body"), n.get("old_inventory"), n.get("body"), n.get("inventory"), *(n.get("keys") or [])}
    for key, obj in list(objects.items()):
        if not isinstance(obj, dict) or key in owned or key in covered:
            continue
        who = mp.controlled_by(obj.get("state", ""))
        if not who:
            continue
        owners = [m for m in members if str(m.get("name", "")).lower() == who.lower()]
        tracked = set()
        for m in owners:
            tracked |= {m.get("body"), m.get("inventory")}
            rename = m.get("rename") or {}
            tracked |= {rename.get("body"), rename.get("inventory")}
        if key not in tracked:
            _open_note(entry, "remove", mp.remove_note(key, "no player controls it any more"), keys=[key])


def _mp_body_in_room(entry: Dict[str, Any], member: Dict[str, Any], state: RenderState) -> bool:
    """Whether this player's body is in the room. The model may name it differently from the name the
    join note asked for, so besides the tracked name: the player's name, and any body with RigidBody
    that no other player owns. Once seen, the player stays "in" (a rename does not make them join again)."""
    if member.get("host"):
        return True
    if member.get("in_room"):
        return True
    objects = state.objects or {}
    assigned = str(member.get("body") or "")
    others_bodies = {
        m.get("body") for m in _all_room_members(entry) if m is not member and m.get("body")
    }
    if entry.get("persistent") and assigned and assigned in objects and assigned not in others_bodies:
        member["in_room"] = True
        return True
    key = mp.find_body(objects, member.get("name", ""))
    if key and key not in others_bodies:
        member["body"] = key
        member["in_room"] = True
        return True
    grid_text = " ".join(str(c) for row in (state.grid or []) for c in row)
    names = {str(member.get("body") or ""), str(member.get("name") or "")} - {""}
    found = any(n in objects or n in grid_text.split() or any(n in str(c).split(";") for row in (state.grid or []) for c in row)
                for n in names)
    if not found:
        # The model chose another name: a body (RigidBody) that no player owns and that was not in the
        # room when this player joined.
        before = set(member.get("objects_at_join") or [])
        if "objects_at_join" in member:
            owned = set()
            for m in _all_room_members(entry):
                owned |= {m.get("body"), m.get("inventory"), m.get("name")}
            owned.add(mp.level_body_key(objects))
            for key, obj in objects.items():
                if key in owned or key in before or not isinstance(obj, dict):
                    continue
                if mp.controlled_by(obj.get("state", "")):
                    continue  # already someone's body
                if "rigidbody" in str(obj.get("state", "")).lower().replace(" ", ""):
                    found = True
                    member["body"] = key  # track the name the model used
                    break
    if found and len(mp.ensure_members(entry)) > 1:
        member["in_room"] = True
    return found


def _stamp_versions(state: RenderState, entry: Dict[str, Any],
                    member: Dict[str, Any] | None = None) -> RenderState:
    """Versions and the multiplayer fields every response carries."""
    version = _entry_world_version(entry)
    if entry.get("persistent"):
        entry["world_version"] = version
        flags = _run_flags_from_entry(entry)
        state.has_ended = flags["has_ended"]
        state.has_won = flags["has_won"]
        state.has_lost = flags["has_lost"]
    state.world_version = version
    session_id = next((k for k, v in _sessions.items() if v is entry), "")
    room = _room_entry(entry, session_id) or entry
    state.edit_version = int(room.get("edit_version", 0) or 0)
    members = _all_room_members(entry, session_id)
    if entry.get("persistent"):
        # Dead players are not listed, so nobody is shown as waiting for them.
        dead_ids = {
            m.get("member_id")
            for _, other in pw.occupant_entries(_room_id(session_id, entry), _sessions.get)
            if other.get("run_ended")
            for m in mp.ensure_members(other)
        }
        members = [m for m in members if m.get("member_id") not in dead_ids]
    state.members = [{"name": m.get("name", ""), "body": m.get("body", ""), "host": bool(m.get("host"))}
                     for m in members]
    state.multiplayer = bool(mp.is_multiplayer(entry) or len(members) > 1)
    pending = room.get("mp_pending") or {}
    state.pending = [m["name"] for m in members if m.get("member_id") in pending]
    state.last_edit = room.get("last_edit")
    deadline = _mp_deadlines.get(_clock_key(session_id)[0]) if session_id else None
    state.server_time_ms = int(time.time() * 1000)
    state.tick_deadline_ms = int(deadline * 1000) if (deadline and _mp_armed(session_id)) else 0
    seat = member if member is not None else (members[0] if len(members) == 1 else None)
    if seat is not None:
        state.hotkeys = list(hk.slots_for(seat, entry))
    meta = entry.get("persistent") or {}
    if meta:
        state.player_token = str(meta.get("player_token") or "")
        state.resume_code = str(meta.get("resume_code") or "")
        state.language = _player_language(entry, member)
        wid = str(meta.get("world_id") or "")
        state.persistent_world = wid
        state.persistent_world_shared = pw.is_world_shared(wid) if wid else True
    else:
        state.language = _player_language(entry, member)
    if member is not None:
        state.you = {"name": member.get("name", ""), "body": member.get("body", ""),
                     "host": bool(member.get("host")),
                     "in_room": _mp_body_in_room(entry, member, state)}
        if mp.is_multiplayer(entry):
            state.suggestion = _member_suggestion(entry, member, state.pending_actions, session_id)
        else:
            state.suggestion = ""
    return state


def _persistent_occupant_members(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every live occupant of this persistent room, each on their own session."""
    return _all_room_members(entry)


def _member_suggestion(
    entry: Dict[str, Any],
    member: Dict[str, Any],
    pending_actions: str,
    session_id: str = "",
) -> str:
    """This seat's Next Actions hint. Persistent rooms keep one member per session, so a
    lone occupant (or the player who just acted) may take an unprefixed line."""
    named = mp.suggestion_for(member, pending_actions)
    if named:
        return named
    persistent = bool(entry.get("persistent"))
    members = mp.ensure_members(entry)
    if not persistent and len(members) > 1:
        return ""  # classic co-op: a shared unprefixed line is never shown as one player's
    occupants = _persistent_occupant_members(entry) if persistent else members
    names = [str(m.get("name") or "") for m in occupants]
    allow_unprefixed = False
    if persistent:
        if len(occupants) <= 1:
            allow_unprefixed = True
        else:
            room = _room_entry(entry, session_id)
            actor = str((room or {}).get("last_actor_sid") or "")
            allow_unprefixed = bool(session_id) and actor == session_id
    elif len(members) == 1:
        allow_unprefixed = True
    return mp.suggestion_with_fallback(
        member,
        pending_actions,
        player_names=names,
        allow_unprefixed=allow_unprefixed,
    )


def _note_scene_edit(entry: Dict[str, Any], by: str = "", summary: str = "", session_id: str = "") -> None:
    """A scene edit: both versions go up, every stored base is stale, and recompute waits a tick."""
    sid = session_id or next((k for k, v in _sessions.items() if v is entry), "")
    room = _room_entry(entry, sid) or entry
    room["world_version"] = int(room.get("world_version", 0) or 0) + 1
    if entry.get("persistent") or room.get("persistent_room"):
        pw.bump_world_version()
        room["world_version"] = max(int(room.get("world_version", 0) or 0), pw.world_version())
        entry["world_version"] = _entry_world_version(entry)
    room["edit_version"] = int(room.get("edit_version", 0) or 0) + 1
    room["live_edit_bases"] = {}
    room["recompute_blocked"] = True
    room["last_edit"] = {"by": by, "summary": (summary or "")[:300], "edit_version": room["edit_version"]}
    if sid:
        _ws_push_persistent(sid)


def _is_current_level(body: LevelApplyRequest, orchestrator: TurnOrchestrator) -> bool:
    current = orchestrator.session.current_level_name or ""
    return bool(current) and GameSession.normalize_level_stem(body.level_name) == current


def _is_live_apply(body: LevelApplyRequest, orchestrator: TurnOrchestrator) -> bool:
    """Live only for the room being played. Another level (or no base) keeps the replace path."""
    if body.mode != "live" or not body.base_id:
        return False
    current = orchestrator.session.current_level_name or ""
    return bool(current) and GameSession.normalize_level_stem(body.level_name) == current


def _check_live_base(entry: Dict[str, Any], orchestrator: TurnOrchestrator, body: LevelApplyRequest,
                     member: Dict[str, Any] | None = None) -> Dict[str, Any]:
    base = (entry.get("live_edit_bases") or {}).get(body.base_id)
    version = int(entry.get("edit_version", 0))
    owner = (base or {}).get("member_id") or ""
    if (base is None or base.get("level_name") != (orchestrator.session.current_level_name or "")
            or int(base.get("edit_version", -1)) != version
            or (body.edit_version is not None and int(body.edit_version) != version)
            or (member is not None and owner and owner != member.get("member_id"))):
        last = entry.get("last_edit") or {}
        by = last.get("by") or ""
        if by and member is not None and by != member.get("name"):
            raise HTTPException(status_code=409, detail=f"{by} just edited the scene; press Load Current.")
        raise HTTPException(status_code=409, detail=STALE_EDIT_DETAIL)
    return base


async def _apply_live_edit(
    session_id: str, entry: Dict[str, Any], orchestrator: TurnOrchestrator,
    body: LevelApplyRequest, record: Dict[str, Any], member: Dict[str, Any] | None = None,
    base: Dict[str, Any] | None = None,
) -> dict:
    """Merge the designer's edit into the running room (caller holds the turn lock)."""
    room = _room_entry(entry, session_id) or entry
    if base is None:
        base = _check_live_base(room, orchestrator, body, member)
    session = orchestrator.session
    patch = compute_live_patch(
        base["snapshot"],
        record,
        {"Behaviors": session.current_behaviors, "Objects": session.current_objects,
         "States": session.current_states, "Grid": session.current_grid},
        session.current_level_template() or {},
        extra_player_keys=[
            key
            for m in _all_room_members(entry, session_id)
            for key in (m.get("body", ""), m.get("inventory", ""))
            if key
        ],
    )
    if patch.applied:
        session.apply_live_patch(patch, live_designer_note(patch.applied))
        _cancel_speculation(session_id)  # it was computed for the world before the edit
        _note_scene_edit(entry, (member or {}).get("name", ""), "; ".join(patch.applied), session_id)
    # Ticks the server played while the designer was editing come first, then the edited room.
    missed = _chain_missed.pop(session_id, [])
    await _adopt_sprite_descriptions(orchestrator)
    state = _live_render_state(entry, session_id, orchestrator)
    state.debug = _missed_debug(missed) + list(state.debug or [])
    try:
        if log_structured is not None:
            log_structured("live_edit_applied", session_id=session_id, changes=len(patch.applied),
                           conflicts=len(patch.conflicts))
    except Exception:
        pass
    return {
        "ok": True,
        "mode": "live",
        "level_name": session.current_level_name or "",
        "applied": patch.applied,
        "conflicts": patch.conflicts,
        "edit_version": room.get("edit_version", 0),
        "world_version": _entry_world_version(entry),
        "last_edit": room.get("last_edit"),
        "state": state.model_dump(),
    }


def _live_render_state(entry: Dict[str, Any], session_id: str, orchestrator: TurnOrchestrator) -> RenderState:
    """The current room after a live edit: no turn played, the chain (if any) goes on."""
    state = _idle_render_state(entry, session_id, orchestrator)
    state.live_clock = realm_live_clock(orchestrator.session.current_level_template())
    room = _room_entry(entry, session_id) or entry
    pending = room.get("chain_pending", "") or ""
    if pending and not entry.get("run_ended"):
        state.pending_actions = pending
        state.chain_tick = int(room.get("chain_tick", 0) or 0)
        state.reaction_window_ms = int(room.get("last_reaction_window_ms", 0) or 0)
    return _stamp_versions(state, entry)


# ----------------------------------------------------------------------------
# Multiplayer: members, a server-owned clock, per-member delivery (core.api.multiplayer)
#
# With more than one member only the server advances ticks. Each member has one pending command;
# a tick runs when every member has one, or when the merge window after the first expires (members
# without a command "wait"). A chain or live clock goes on with the server's own timer. Each tick's
# state is kept per member until that member's next /state or /command (missed_ticks).
# ----------------------------------------------------------------------------

MP_INBOX_MAX = 20
# A guest not seen for this long has left: their slot is freed and the model removes their body.
MP_LEAVE_SEC = float(os.getenv("MP_LEAVE_SEC", "30"))  # fallback for a client that drops silently
WS_LEAVE_GRACE_SEC = float(os.getenv("WS_LEAVE_GRACE_SEC", "8"))  # a closed socket not back by then: left
_mp_timers: Dict[str, Tuple[float, asyncio.Task]] = {}
_mp_deadlines: Dict[str, float] = {}  # session -> wall-clock time (epoch s) of the next server tick
_mp_inbox: Dict[str, Dict[str, list]] = {}
_mp_paused: Dict[str, float] = {}  # session -> delay of the tick that waits for a player to return
FIRST_LIVE_WINDOW_MS = 120_000  # the opening window of a live-clock run, before any model output
OPENING_SLACK_SEC = 3.0  # the server's opening tick waits this much past the window: the client goes first
_live_clock_tasks: Dict[str, Tuple[float, asyncio.Task]] = {}  # single player, before the first command
_live_clock_paused: Dict[str, float] = {}  # session -> delay waiting for the player to come back
_live_clock_missed: Dict[str, list] = {}  # ticks the server played before the first command


def _live_clock_disarm(session_id: str) -> None:
    timer = _live_clock_tasks.pop(session_id, None)
    _live_clock_paused.pop(session_id, None)
    if timer is not None and not timer[1].done() and timer[1] is not asyncio.current_task():
        timer[1].cancel()


def _live_clock_forget(session_id: str) -> None:
    _live_clock_disarm(session_id)
    _live_clock_missed.pop(session_id, None)


def _live_clock_arm(session_id: str, delay: float) -> None:
    """Single player before the first command: the server plays the opening tick when its window ends,
    unless the client's own countdown got there first (any command disarms this)."""
    _live_clock_disarm(session_id)
    try:
        task = asyncio.create_task(_live_clock_timer(session_id, max(delay, 0.0)))
    except RuntimeError:
        return
    _live_clock_tasks[session_id] = (time.monotonic() + max(delay, 0.0), task)


async def _live_clock_timer(session_id: str, delay: float) -> None:
    try:
        await asyncio.sleep(delay)
        timer = _live_clock_tasks.get(session_id)
        if timer is not None and timer[1] is asyncio.current_task():
            _live_clock_tasks.pop(session_id, None)
        async with _turn_lock(session_id):
            entry = _find_session(session_id)
            if (entry is None or _draining or entry.get("run_ended") or mp.is_multiplayer(entry)
                    or not entry.get("chain_pending")):
                return
            if not _client_recent(session_id, BACKGROUND_PRESENCE_SEC):
                _live_clock_paused[session_id] = delay  # nobody is looking: wait for the player
                return
            body = CommandRequest.model_construct(command="(chain)", continue_chain=True, request_id=None,
                                                  background_chain=False)
            state = await _play_tick(session_id, entry, body, False, log_kind="background", speculate=False)
            _live_clock_missed.setdefault(session_id, []).append(state)
            await _persist_session(session_id)
        if entry.get("chain_pending"):
            window = int(entry.get("last_reaction_window_ms", 0) or 0) / 1000.0
            _live_clock_arm(session_id, (window if window > 0 else mp.MERGE_WINDOW_SEC) + OPENING_SLACK_SEC)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"[PromptWarrior] opening live-clock tick failed: {e!r}")


def _live_clock_resume(session_id: str) -> None:
    delay = _live_clock_paused.pop(session_id, None)
    entry = _sessions.get(session_id)
    if delay is None or entry is None or entry.get("run_ended") or mp.is_multiplayer(entry):
        return
    if entry.get("chain_pending"):
        _live_clock_arm(session_id, delay)


def _mp_steps_for_tick(entry: Dict[str, Any], members: List[Dict[str, Any]],
                       pending: Dict[str, str]) -> Dict[str, str]:
    """Queued steps the server feeds for players who sent no command this tick. A player's own
    command replaces their queued steps."""
    room = _room_entry(entry) or entry
    steps = dict(room.get("mp_steps") or {})
    ids = {m["member_id"] for m in members}
    return {k: v for k, v in steps.items() if k in ids and k not in pending and v}


def _mp_is_wait_text(text: str) -> bool:
    from core.engine.tick_chain import LIVE_CLOCK_WAIT, FIXED_TICK_WAIT

    t = str(text or "").strip()
    return t in (LIVE_CLOCK_WAIT, FIXED_TICK_WAIT) or t.lower() in ("wait", "i wait")


def _mp_chain_is_per_player(members: List[Dict[str, Any]], chain: str) -> bool:
    """True when the queued text is per-player lines ("Name (Body): command")."""
    lines = [ln for ln in str(chain or "").splitlines() if ln.strip()]
    if not lines:
        return True
    for m in members:
        prefix = f"{m.get('name')} ({m.get('body')}):"
        if any(ln.strip().startswith(prefix) for ln in lines):
            return True
    return False


def _mp_store_steps(entry: Dict[str, Any], state: RenderState) -> None:
    """After a tick: hold each player's own queued steps from the model's Next Actions."""
    room = _room_entry(entry) or entry
    members = _all_room_members(entry)
    room_alive = True
    if entry.get("persistent"):
        room_alive = any(not other.get("run_ended") for _, other in pw.occupant_entries(
            str((entry.get("persistent") or {}).get("room_session_id") or ""), _sessions.get
        ))
    steps_now = mp.split_steps(members, state.pending_actions or "") if room_alive and not (
        entry.get("run_ended") and not entry.get("persistent")
    ) else {}
    text_now = str(state.pending_actions or "").strip()
    if (
        room_alive
        and not steps_now
        and len(members) > 1
        and text_now
        and not _mp_is_wait_text(text_now)
        and not mp.next_actions_name_a_player(text_now, [str(m.get("name") or "") for m in members])
    ):
        # An unnamed queued line is kept only for the one player who acted this tick.
        owner = str(room.get("chain_owner") or "")
        if owner and any(m.get("member_id") == owner for m in members):
            steps_now = {owner: text_now}
    room["mp_steps"] = steps_now


def _mp_attach_missed(final: RenderState, missed: list) -> None:
    """Earlier queued ticks go out as separate missed_ticks, each with its own debug and turn_number,
    so the debug panel labels every call with the turn it belongs to. Only the debug panel reads them."""
    if missed:
        final.missed_ticks = list(final.missed_ticks or []) + [
            {"turn_number": m.turn_number, "debug": list(m.debug or [])} for m in missed
        ]


def _missed_debug(missed: list) -> list:
    """Debug entries of ticks the player did not see one by one (they only get the current state)."""
    out = []
    for m in missed:
        out.extend(m.debug or [])
    return out


def _mp_resume(session_id: str) -> None:
    """A player is back: play the waiting tick after a fresh window, never the ones missed."""
    owner = _clock_owner_id(session_id)
    delay = _mp_paused.pop(owner, None)
    if delay is None:
        delay = _mp_paused.pop(session_id, None)
    tick_sid = _clock_tick_session(session_id)
    entry = _sessions.get(tick_sid) or _sessions.get(session_id)
    if delay is None or entry is None:
        return
    room = _room_entry(entry, tick_sid) or entry
    room_ended = bool(entry.get("run_ended")) and not entry.get("persistent")
    if room_ended:
        return
    if room.get("mp_pending") or room.get("chain_pending"):
        try:
            _mp_arm(tick_sid, delay)
        except RuntimeError:
            _mp_paused[owner] = delay  # no running loop (not expected inside a request)


class JoinRequest(BaseModel):
    name: str = Field(default="", max_length=60)
    member_id: str = Field(default="", max_length=64)  # this browser's earlier seat in the session


class NameRequest(BaseModel):
    name: str = Field(default="", max_length=60)


class HotkeysRequest(BaseModel):
    slots: List[str] = Field(default_factory=list, max_length=hk.SLOT_COUNT)
    reset: bool = False  # back to the realm's defaults


def _member_or_403(entry: Dict[str, Any], member_id: str | None) -> Dict[str, Any]:
    member = mp.find_member(entry, member_id or None)
    if member is None:
        raise HTTPException(status_code=403, detail="You are not a player in this session. Use the invite link again.")
    return member


def _mp_sync_party(entry: Dict[str, Any]) -> None:
    """The engine's multiplayer prompt section follows the member list."""
    members = _all_room_members(entry)
    session = entry["orchestrator"].session
    multi = mp.is_multiplayer(entry) or len(members) > 1 or bool(entry.get("persistent") and len(members) > 1)
    if entry.get("persistent"):
        multi = len(members) > 1
    session.multiplayer_section = mp.multiplayer_rules(
        mp.party(members), persistent=bool(entry.get("persistent") or entry.get("persistent_room")),
        fixed_tick=realm_fixed_tick(session.current_level_template()),
    ) if multi else ""


def _clock_key(session_id: str) -> Tuple[str, str]:
    """Each room of a session has its own tick clock: (timer key, room). Persistent worlds key
    the clock by the shared room session id so every occupant sees the same countdown."""
    owner = _clock_owner_id(session_id)
    live_room = pw.live_room_entry(owner)
    if live_room is not None:
        session = live_room.get("session")
        room = str(getattr(session, "current_level_name", "") or "") if session is not None else ""
        return owner, room
    entry = _sessions.get(session_id)
    room = str(getattr(entry["orchestrator"].session, "current_level_name", "") or "") if entry else ""
    return f"{session_id}{room}", room


def _room_members(entry: Dict[str, Any], room: str) -> List[Dict[str, Any]]:
    """The players in this room (a tick contains only them)."""
    members = _all_room_members(entry)
    if entry.get("persistent"):
        return members
    return [m for m in members if (m.get("room") or room) == room]


def _mp_armed(session_id: str) -> bool:
    timer = _mp_timers.get(_clock_key(session_id)[0])
    return timer is not None and not timer[1].done()


def _mp_connected(session_id: str, entry: Dict[str, Any], requester: str | None = None) -> List[Dict[str, Any]]:
    """Members whose client was seen recently (the requester always counts)."""
    now = time.monotonic()
    out = []
    if entry.get("persistent"):
        for sid, other in pw.occupant_entries(_room_id(session_id, entry), _sessions.get):
            if other.get("run_ended"):
                continue  # a dead player no longer counts toward the room's tick
            seen = _client_seen.get(sid) or {}
            for m in mp.ensure_members(other):
                key = "host" if m.get("host") else m["member_id"]
                t = max(seen.get(key, 0.0), seen.get(m["member_id"], 0.0))
                requester_here = sid == session_id and (requester is None or m["member_id"] == requester)
                if requester_here or m["member_id"] == requester or now - t <= MP_PRESENCE_SEC:
                    out.append(m)
        return out
    seen = _client_seen.get(session_id) or {}
    for m in mp.ensure_members(entry):
        key = "host" if m.get("host") else m["member_id"]
        t = max(seen.get(key, 0.0), seen.get(m["member_id"], 0.0))
        if m["member_id"] == requester or now - t <= MP_PRESENCE_SEC:
            out.append(m)
    return out


def _mp_expected(session_id: str, entry: Dict[str, Any], requester: str | None = None) -> List[Dict[str, Any]]:
    """The connected players the early tick waits for. A joining player whose body is not in the room
    yet is not counted: the host's command fires the tick that adds them."""
    connected = _mp_connected(session_id, entry, requester)
    room = _room_entry(entry, session_id) or entry
    objects = room["orchestrator"].session.current_objects or {}
    if entry.get("persistent"):
        counted = [m for m in connected if m.get("body") in objects]
        return counted or connected
    counted = [m for m in connected if m.get("host") or m.get("body") in objects]
    return counted or connected


def _mp_adopt_renames(entry: Dict[str, Any]) -> None:
    """After the tick that carried a rename note: a body or inventory the model renamed is tracked
    under its new name from now on (one that it did not rename keeps its old name). The pending
    rename stays until the new body is actually in the room, so a later tick can still adopt it."""
    room = _room_entry(entry) or entry
    objects = room["orchestrator"].session.current_objects or {}
    members = _all_room_members(entry)
    open_rename_ids = {
        n.get("member_id") for n in room.get("open_notes") or [] if n.get("kind") == "rename" and n.get("member_id")
    }
    open_rename_names = {
        n.get("name") for n in room.get("open_notes") or [] if n.get("kind") == "rename" and not n.get("member_id")
    }
    changed = False
    for m in members:
        want = m.get("rename")
        if not want:
            continue
        others_bodies = {other.get("body") for other in members if other is not m and other.get("body")}
        others_inv = {other.get("inventory") for other in members if other is not m and other.get("inventory")}
        body_ready = bool(want.get("body") and want["body"] in objects and want["body"] not in others_bodies)
        inv_ready = bool(want.get("inventory") and want["inventory"] in objects and want["inventory"] not in others_inv)
        if body_ready:
            m["body"] = want["body"]
            changed = True
        if inv_ready:
            m["inventory"] = want["inventory"]
            changed = True
        still_open = (m.get("member_id") in open_rename_ids) or (m.get("name") in open_rename_names)
        if body_ready or not still_open:
            m.pop("rename", None)
    if changed:
        _mp_sync_party(entry)


def _mp_prune(session_id: str, entry: Dict[str, Any]) -> List[str]:
    """Guests whose client has been gone for MP_LEAVE_SEC leave: slot freed, a note asks the model
    to remove their body. Returns the names that left."""
    members = entry.get("members") or []
    if len(members) < 2:
        return []
    seen = _client_seen.get(session_id) or {}
    now = time.monotonic()

    def last(m: Dict[str, Any]) -> float:
        t = seen.get(m["member_id"], now)
        return max(t, seen["host"]) if m.get("host") and "host" in seen else t

    gone = [m for m in members if now - last(m) > MP_LEAVE_SEC]
    if len(gone) >= len(members):
        return []  # nobody is connected: the clock pauses, nobody is dropped
    return [_mp_leave(session_id, entry, m) for m in gone]


def _mp_leave(session_id: str, entry: Dict[str, Any], member: Dict[str, Any]) -> str:
    member_label = anonymous_member_label(entry, member.get("member_id"))
    left = mp.remove_member(entry, member["member_id"])
    if left is None:
        return ""
    log_lifecycle_event(
        session_id, event="leave", turn=int(entry.get("turn", 0)), entry=entry, member=member_label
    )
    (entry.get("mp_pending") or {}).pop(left["member_id"], None)
    (entry.get("mp_pending_ts") or {}).pop(left["member_id"], None)
    _mp_inbox.get(session_id, {}).pop(left["member_id"], None)
    (_client_seen.get(session_id) or {}).pop(left["member_id"], None)
    if left.get("host"):
        (_client_seen.get(session_id) or {}).pop("host", None)  # the old host's presence
    # Its pending notes no longer apply.
    room = _room_entry(entry, session_id) or entry
    stale = [n for n in room.get("open_notes") or [] if _note_belongs_to(n, left, left.get("name", ""))]
    stale_texts = {n.get("text") for n in stale}
    session = room["orchestrator"].session
    session.prompt_notes = [n for n in session.prompt_notes if n not in stale_texts]
    room["open_notes"] = [n for n in room.get("open_notes") or [] if n not in stale]
    left.pop("rename", None)
    keys = [k for k in (left.get("body"), left.get("inventory")) if k]
    _open_note(entry, "leave", mp.leave_note(left["name"], left.get("body") or ""),
               name=left["name"], keys=keys, member_id=left.get("member_id"))
    _mp_sync_party(entry)
    _ws_push(session_id)
    for ws in (_ws_clients.get(session_id) or {}).pop(left["member_id"], set()):
        asyncio.ensure_future(_ws_close(ws))
    if not mp.is_multiplayer(entry):
        _mp_disarm(session_id)  # back to one player: their client drives the clock again
        entry["mp_pending"] = {}
    try:
        if log_structured is not None:
            log_structured("member_left", session_id=session_id, members=len(entry["members"]))
    except Exception:
        pass
    return left["name"]


def _mp_reclaimable(session_id: str, entry: Dict[str, Any], body: "JoinRequest") -> Dict[str, Any] | None:
    """The seat a returning player takes back: the member id this browser had, else a seat with the
    same name whose client is gone (no socket, not seen for MP_PRESENCE_SEC)."""
    if body.member_id:
        member = mp.find_member(entry, body.member_id)
        if member is not None:
            return member
    name = mp.clean_name(body.name, "").lower()
    if not name:
        return None
    seen = _client_seen.get(session_id) or {}
    now = time.monotonic()
    for m in mp.ensure_members(entry):
        if str(m.get("name", "")).lower() != name or (_ws_clients.get(session_id) or {}).get(m["member_id"]):
            continue
        last = max(seen.get(m["member_id"], 0.0), seen.get("host", 0.0) if m.get("host") else 0.0)
        if now - last > MP_PRESENCE_SEC:
            return m
    return None


def _mp_disarm(session_id: str) -> None:
    """Stop every room clock of this session (or of the shared persistent room)."""
    owner = _clock_owner_id(session_id)
    keys = [session_id, owner]
    prefix = f"{session_id}"
    keys.extend(k for k in list(_mp_timers) + list(_mp_deadlines) if k.startswith(prefix))
    if owner != session_id:
        owner_prefix = f"{owner}"
        keys.extend(k for k in list(_mp_timers) + list(_mp_deadlines) if k.startswith(owner_prefix))
    for key in dict.fromkeys(keys):
        _mp_deadlines.pop(key, None)
        timer = _mp_timers.pop(key, None)
        if timer is not None and not timer[1].done():
            timer[1].cancel()


def _mp_reset(session_id: str, entry: Dict[str, Any]) -> None:
    _mp_disarm(session_id)
    _mp_paused.pop(_clock_owner_id(session_id), None)
    _mp_paused.pop(session_id, None)
    _mp_inbox.pop(session_id, None)
    room = _room_entry(entry, session_id) or entry
    room["mp_pending"] = {}


def _mp_arm(session_id: str, delay: float) -> None:
    """Run a multiplayer tick after delay seconds; an earlier deadline already set wins."""
    fixed_entry = _find_session(session_id)
    if fixed_entry is not None:
        fixed_level = fixed_entry["orchestrator"].session.current_level_template()
        if realm_fixed_tick(fixed_level):
            # Fixed tick: the deadline is a boundary of the global grid.
            tick_s = realm_fixed_tick_ms(fixed_level) / 1000.0
            if delay <= tick_s + 0.5:
                # A normal tick deadline: the next boundary after now (a landing sits on one).
                delay = grid_wait_s(time.time(), realm_fixed_tick_ms(fixed_level))
            else:
                # A longer window (e.g. the opening window) ends on the first boundary after it.
                delay += grid_wait_s(time.time() + delay, realm_fixed_tick_ms(fixed_level))
    deadline = time.monotonic() + max(delay, 0.0)
    key, room = _clock_key(session_id)
    timer = _mp_timers.get(key)
    if timer is not None and not timer[1].done():
        if timer[0] <= deadline:
            return
        timer[1].cancel()
    task = asyncio.create_task(_mp_timer(session_id, delay, room))
    _mp_timers[key] = (deadline, task)
    _mp_deadlines[key] = time.time() + max(delay, 0.0)


async def _mp_timer(session_id: str, delay: float, room: str | None = None) -> None:
    try:
        await asyncio.sleep(max(delay, 0.0))
        owner = _clock_owner_id(session_id)
        persistent_clock = pw.live_room_entry(owner) is not None
        key = owner if persistent_clock else (f"{session_id}{room}" if room is not None else _clock_key(session_id)[0])
        timer = _mp_timers.get(key)
        if timer is not None and timer[1] is asyncio.current_task():
            _mp_timers.pop(key, None)  # from here on this tick is never cancelled
            _mp_deadlines.pop(key, None)
        tick_sid = _clock_tick_session(session_id)
        entry = _find_session(tick_sid)
        if entry is None:
            return
        room_entry = _room_entry(entry, tick_sid) or entry
        if not persistent_clock and room is not None and (
            _clock_key(tick_sid)[1] != room or not _room_members(entry, room)
        ):
            return  # nobody is in that room any more: it stays frozen until someone comes back
        if persistent_clock and not pw.occupants(owner):
            return
        if not mp.is_multiplayer(entry) and not entry.get("persistent"):
            return
        if not _room_client_recent(tick_sid, MP_PRESENCE_SEC):
            # Nobody is connected: the clock waits; the next request resumes it (no catch-up).
            _mp_paused[owner] = delay
            return
        await _mp_tick(tick_sid, None, bool(room_entry.get("mp_use_mock")), seq=int(room_entry.get("mp_seq", 0)))
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"[PromptWarrior] multiplayer tick failed: {e!r}")


# ---------------------------------------------------------------- server push (WebSocket)
# Story, state, clock, deadline and status reach every player's client as soon as they change.
# Commands stay on HTTP. The socket counts as presence; clients fall back to polling only when it
# cannot connect, and ask for a resync on reconnect or tab focus.

_ws_clients: Dict[str, Dict[str, set]] = {}  # session -> member_id -> open sockets
WS_HELLO_SEC = 10.0


async def _ws_close(ws: WebSocket) -> None:
    try:
        await ws.close()
    except Exception:
        pass


async def _ws_send(ws: WebSocket, message: Dict[str, Any]) -> bool:
    try:
        await ws.send_json(message)
        return True
    except Exception:
        return False


async def _timeline_push(session_id: str) -> None:
    _ws_push(session_id)


async def _timeline_render_state(
    session_id: str,
    entry: Dict[str, Any],
    member: Dict[str, Any],
) -> RenderState:
    runner: TimelineSessionRunner = entry["timeline_runner"]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    version = _entry_world_version(entry)
    if entry.get("adopted_world_version") != version:
        await _adopt_sprite_descriptions(orchestrator)
        entry["adopted_world_version"] = version
    session_data = orchestrator.session.get_render_data()
    state = build_render_state(
        session_id=session_id,
        turn_number=int(entry.get("turn", 1) or 1),
        session_data=session_data,
        narrative=runner.displayed_narrative(),
        has_ended=runner.has_ended,
        has_won=runner.has_won,
        has_lost=runner.has_lost,
        new_level="",
    )
    state.live_clock = False
    state.multiplayer = True
    state.tick_deadline_ms = 0
    state.thinking = False
    state.queued = False
    state.debug = runner.drain_debug()
    state.narrative_salience = runner.last_narrative_salience
    state.ambient_narrative = runner.ambient_narrative
    state.primitives_mode = runner.is_primitives_mode
    state.step_animations = runner.step_animations_for_version(version)
    state.pending_actions = runner.pending_player_actions()
    state.queued_commands = runner.displayed_queued_commands()
    state = _stamp_versions(state, entry, member)
    # Timeline streams over the multiplayer channel, whose client displays suggestion.
    state.suggestion = state.pending_actions
    return await _apply_player_language(state, entry, member)


async def _lockstep_render_state(
    session_id: str,
    entry: Dict[str, Any],
    member: Dict[str, Any],
) -> RenderState:
    runner: LockstepSessionRunner = entry["lockstep_runner"]
    state = runner.build_render_state_for(member)
    state = _stamp_versions(state, entry, member)
    return await _apply_player_language(state, entry, member)


async def _start_lockstep_session(
    session_id: str,
    entry: Dict[str, Any],
    chosen_level: str,
    member: Dict[str, Any],
    use_mock: bool = False,
) -> RenderState:
    prev_ls = entry.pop("lockstep_runner", None)
    if prev_ls is not None:
        await prev_ls.stop()
    prev_tl = entry.pop("timeline_runner", None)
    if prev_tl is not None:
        await prev_tl.stop()
    _mp_reset(session_id, entry)
    _reset_run_flags(entry)
    entry["shared"] = True
    _mp_sync_party(entry)
    member["in_room"] = True
    hk.reset_session(entry, mp.ensure_members(entry), _get_repo().get_level(chosen_level))
    entry["turn"] = 1
    entry["world_version"] = int(entry.get("world_version", 0)) + 1
    entry["adopted_world_version"] = 0
    runner = LockstepSessionRunner(
        session_id=session_id,
        entry=entry,
        start_level=chosen_level,
        repo=_get_repo(),
        use_mock=use_mock,
        on_state_changed=_timeline_push,
    )
    entry["lockstep_runner"] = runner
    runner.start()
    log_session_meta(session_id, entry=entry)
    log_screen_size(session_id, entry=entry)
    return await _lockstep_render_state(session_id, entry, member)


async def _start_timeline_session(
    session_id: str,
    entry: Dict[str, Any],
    chosen_level: str,
    member: Dict[str, Any],
    use_mock: bool = False,
) -> RenderState:
    prev = entry.pop("timeline_runner", None)
    if prev is not None:
        await prev.stop()
    _mp_reset(session_id, entry)
    _reset_run_flags(entry)
    entry["shared"] = True
    _mp_sync_party(entry)
    member["in_room"] = True
    hk.reset_session(entry, mp.ensure_members(entry), _get_repo().get_level(chosen_level))  # the realm's hotkeys
    entry["turn"] = 1
    entry["world_version"] = int(entry.get("world_version", 0)) + 1
    entry["adopted_world_version"] = 0
    runner = TimelineSessionRunner(
        session_id=session_id,
        entry=entry,
        start_level=chosen_level,
        use_mock=use_mock,
        on_state_changed=_timeline_push,
    )
    entry["timeline_runner"] = runner
    runner.start()
    log_session_meta(session_id, entry=entry)
    log_screen_size(session_id, entry=entry)
    return await _timeline_render_state(session_id, entry, member)


async def _ws_state_message(session_id: str, member_id: str) -> Dict[str, Any] | None:
    entry = _find_session(session_id)
    member = mp.find_member(entry, member_id or None) if entry is not None else None
    if member is None:
        return None
    if entry.get("lockstep_runner") is not None:
        entry["lockstep_runner"].touch()
        state = await _lockstep_render_state(session_id, entry, member)
        return {"type": "state", "state": state.model_dump()}
    if entry.get("lockstep_runner") is not None:
        entry["lockstep_runner"].touch()
    if entry.get("timeline_runner") is not None:
        entry["timeline_runner"].touch()
        state = await _timeline_render_state(session_id, entry, member)
        return {"type": "state", "state": state.model_dump()}
    state = await _mp_member_state(session_id, entry, member)
    return {"type": "state", "state": state.model_dump()}


async def _ws_push_now(session_id: str, skip: str | None) -> None:
    for member_id, sockets in list((_ws_clients.get(session_id) or {}).items()):
        if member_id == skip or not sockets:
            continue
        try:
            message = await _ws_state_message(session_id, member_id)
        except Exception as e:
            print(f"[PromptWarrior] push failed: {e!r}")
            continue
        if message is None:
            continue
        for ws in list(sockets):
            if not await _ws_send(ws, message):
                sockets.discard(ws)


def _ws_push(session_id: str, skip: str | None = None) -> None:
    """Send every connected player (but skip) their current state, soon (never inside a lock)."""
    if not _ws_clients.get(session_id):
        return
    try:
        asyncio.get_running_loop().create_task(_ws_push_now(session_id, skip))
    except RuntimeError:
        pass


def _ws_push_sessions(session_ids: List[str], skip_session: str | None = None, skip_member: str | None = None) -> None:
    """Push current state to each listed player session (persistent occupants live on separate sockets)."""
    seen = set()
    for sid in session_ids:
        if not sid or sid in seen:
            continue
        seen.add(sid)
        _ws_push(sid, skip=skip_member if sid == skip_session else None)


def _persistent_occupant_sessions(session_id: str, extra: List[str] | None = None) -> List[str]:
    entry = _sessions.get(session_id) or {}
    meta = entry.get("persistent") or pw.player_meta(session_id) or {}
    room_sid = str(meta.get("room_session_id") or "")
    ids = list(extra or [])
    if room_sid:
        ids.extend(pw.occupants(room_sid))
    if session_id not in ids:
        ids.append(session_id)
    return ids


def _ws_push_persistent(session_id: str, skip: str | None = None, extra: List[str] | None = None) -> None:
    entry = _sessions.get(session_id)
    if entry is not None and (entry.get("persistent") or pw.player_meta(session_id)):
        _ws_push_sessions(_persistent_occupant_sessions(session_id, extra), skip_session=session_id, skip_member=skip)
        return
    _ws_push(session_id, skip=skip)


NARRATION_PUSH_SEC = 0.12


def _narration_publisher(session_id: str, entry: Dict[str, Any], feed: "_NarrationFeed", skip_member: str | None):
    """The narration callback of a tick: it feeds the sender's HTTP stream and, in a shared session,
    pushes the growing Player View over the socket to the other players in the room."""
    if not mp.is_multiplayer(entry):
        return feed.publish
    last = {"t": 0.0, "text": ""}

    def publish(text: str) -> None:
        feed.publish(text)
        now = time.monotonic()
        if text and text != last["text"] and now - last["t"] >= NARRATION_PUSH_SEC:
            last["t"], last["text"] = now, text
            if is_english(_player_language(entry)):
                _ws_narration(session_id, entry, text, skip_member)

    return publish


def _ws_narration(session_id: str, entry: Dict[str, Any], text: str, skip: str | None) -> None:
    targets: List[Tuple[str, str]] = []
    room = _clock_key(session_id)[1]
    ids = {m["member_id"] for m in _room_members(entry, room)} - ({skip} if skip else set())
    for mid in ids:
        targets.append((session_id, mid))
    if entry.get("persistent") or pw.player_meta(session_id):
        for occ in _persistent_occupant_sessions(session_id):
            if occ == session_id:
                continue
            occ_entry = _sessions.get(occ)
            if occ_entry is None or not is_english(_player_language(occ_entry)):
                continue
            members = mp.ensure_members(occ_entry)
            if members:
                targets.append((occ, members[0]["member_id"]))
    sockets = []
    for sid, mid in targets:
        occ_entry = _sessions.get(sid) or (entry if sid == session_id else None)
        if occ_entry is not None and not is_english(_player_language(occ_entry)):
            continue
        sockets.extend(list((_ws_clients.get(sid) or {}).get(mid) or ()))
    if not sockets:
        return

    async def send() -> None:
        for ws in sockets:
            await _ws_send(ws, {"type": "narration", "text": text})

    try:
        asyncio.get_running_loop().create_task(send())
    except RuntimeError:
        pass


def _ws_broadcast(session_id: str, message: Dict[str, Any]) -> None:
    """A small status event (e.g. {"type": "moving"}: a tick is playing) to every connected player."""
    session_ids = [session_id]
    entry = _sessions.get(session_id)
    if entry is not None and (entry.get("persistent") or pw.player_meta(session_id)):
        session_ids = _persistent_occupant_sessions(session_id)

    async def send() -> None:
        for sid in session_ids:
            for sockets in list((_ws_clients.get(sid) or {}).values()):
                for ws in list(sockets):
                    if not await _ws_send(ws, message):
                        sockets.discard(ws)
    if not any(_ws_clients.get(sid) for sid in session_ids):
        return
    try:
        asyncio.get_running_loop().create_task(send())
    except RuntimeError:
        pass


@app.websocket("/sessions/{session_id}/ws")
async def session_socket(websocket: WebSocket, session_id: str) -> None:
    """Server push. The first message is {"token", "member_id"} (no secrets in the URL); then the
    client sends {"type": "ping"} (presence) or {"type": "resync"}; the server sends
    {"type": "state", "state": ...} and {"type": "moving"}."""
    await websocket.accept()
    member_id = ""
    try:
        hello = await asyncio.wait_for(websocket.receive_json(), WS_HELLO_SEC)
        if not isinstance(hello, dict) or (GAME_CLIENT_TOKEN and hello.get("token") != GAME_CLIENT_TOKEN):
            await websocket.close(code=4401)
            return
        entry = _find_session(session_id)
        member = mp.find_member(entry, str(hello.get("member_id") or "") or None) if entry is not None else None
        if member is None:
            await websocket.close(code=4404)
            return
        member_id = member["member_id"]
        _ws_clients.setdefault(session_id, {}).setdefault(member_id, set()).add(websocket)
        _note_client_seen(session_id, str(hello.get("member_id") or ""))
        message = await _ws_state_message(session_id, member_id)
        if message:
            await websocket.send_json(message)
        while True:
            incoming = await websocket.receive_json()
            if _find_session(session_id) is None or mp.find_member(_find_session(session_id), member_id) is None:
                break  # the run ended or this player left
            _note_client_seen(session_id, str(hello.get("member_id") or ""))
            if isinstance(incoming, dict) and incoming.get("type") == "resync":
                message = await _ws_state_message(session_id, member_id)
                if message:
                    await websocket.send_json(message)
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception as e:
        print(f"[PromptWarrior] socket closed: {e!r}")
    finally:
        sockets = (_ws_clients.get(session_id) or {}).get(member_id)
        if sockets is not None:
            sockets.discard(websocket)
        await _ws_close(websocket)
        if member_id and not sockets:
            disc_entry = _find_session(session_id)
            if disc_entry is not None:
                log_lifecycle_event(
                    session_id,
                    event="disconnect",
                    turn=int(disc_entry.get("turn", 0)),
                    entry=disc_entry,
                    member=anonymous_member_label(disc_entry, member_id) if mp.is_multiplayer(disc_entry) else None,
                )
            _schedule_ws_leave(session_id, member_id)


def _schedule_ws_leave(session_id: str, member_id: str) -> None:
    """A player's last socket closed (tab closed): unless it comes back (or the tab's heartbeat shows
    it is still open) within WS_LEAVE_GRACE_SEC, the player leaves. The leave waits for a tick in
    flight, so its note goes into the very next tick."""
    closed_at = time.monotonic()

    async def check() -> None:
        await asyncio.sleep(WS_LEAVE_GRACE_SEC)
        if _draining:
            return  # a restart closes every socket: nobody left
        lock_id = _room_id(session_id)
        async with _turn_lock(lock_id):
            entry = _find_session(session_id)
            member = mp.find_member(entry, member_id) if entry is not None else None
            if member is None or (_ws_clients.get(session_id) or {}).get(member_id):
                return
            seen = _client_seen.get(session_id) or {}
            last = max(seen.get(member_id, 0.0), seen.get("host", 0.0) if member.get("host") else 0.0)
            if last > closed_at + 1.0:
                return  # the tab is still open (heartbeat): only the socket dropped
            if entry.get("persistent"):
                remaining = [sid for sid in _room_occupant_sessions(entry, session_id) if sid != session_id]
                remaining_occupants = _leave_persistent_player(session_id, entry)
                _sessions.pop(session_id, None)
                _mp_inbox.pop(session_id, None)
                _client_seen.pop(session_id, None)
                if remaining_occupants:
                    room = pw.live_room_entry(lock_id)
                    if room is not None:
                        _mp_sync_party(_sessions.get(remaining_occupants[0]) or room)
                    _ws_push_sessions(remaining_occupants)
                else:
                    _mp_disarm(lock_id)
                    _mp_paused.pop(lock_id, None)
                try:
                    await asyncio.to_thread(_session_store.delete, session_id)
                except Exception:
                    pass
                return
            now = time.monotonic()
            others = [m for m in mp.ensure_members(entry) if m["member_id"] != member_id and (
                (_ws_clients.get(session_id) or {}).get(m["member_id"])
                or now - seen.get(m["member_id"], 0.0) <= MP_PRESENCE_SEC)]
            if not others:
                return  # the last player: the session freezes, nobody is dropped
            _mp_leave(session_id, entry, member)

    try:
        asyncio.get_running_loop().create_task(check())
    except RuntimeError:
        pass


def _mp_deliver(session_id: str, entry: Dict[str, Any], state: RenderState, skip: str | None) -> None:
    targets: List[Tuple[str, Dict[str, Any]]] = [(session_id, entry)]
    if entry.get("persistent"):
        targets = []
        for sid in _room_occupant_sessions(entry, session_id):
            other = _sessions.get(sid)
            if other is not None:
                targets.append((sid, other))
        if not targets:
            targets = [(session_id, entry)]
    for sid, other in targets:
        box = _mp_inbox.setdefault(sid, {})
        for m in other.get("members") or []:
            if sid == session_id and m.get("member_id") == skip:
                continue
            queue = box.setdefault(m["member_id"], [])
            queue.append(state)
            del queue[:-MP_INBOX_MAX]


async def _mp_tick(session_id: str, requester: str | None, use_mock: bool, seq: int | None = None) -> RenderState | None:
    """One multiplayer tick: every member's pending command merged into one action text."""
    persistent = bool(pw.player_meta(session_id) or (_sessions.get(session_id) or {}).get("persistent"))
    lock_id = _persistent_room_lock_id(session_id) if persistent else session_id
    async with _turn_lock(lock_id):
        entry = _find_session(session_id)
        if entry is None or _draining:
            return None
        _mp_prune(session_id, entry)
        entry = _find_session(session_id)
        if entry is None:
            return None
        room_state = _room_entry(entry, session_id) or entry
        if seq is not None and int(room_state.get("mp_seq", 0)) != seq:
            return None  # another tick ran first
        if entry.get("run_ended") and not entry.get("persistent"):
            room_state["mp_pending"] = {}
            return None
        if entry.get("persistent") and entry.get("run_ended"):
            living = _clock_tick_session(session_id)
            if living == session_id:
                return None
            session_id = living
            entry = _find_session(session_id)
            if entry is None:
                return None
            room_state = _room_entry(entry, session_id) or entry
        room = _clock_key(session_id)[1]
        members = _room_members(entry, room)  # one tick per room: only the players in it
        elsewhere = {m["member_id"] for m in mp.ensure_members(entry) if m not in members}
        if entry.get("persistent"):
            elsewhere = set()
        pending = {k: v for k, v in (room_state.get("mp_pending") or {}).items() if k not in elsewhere}
        pending_ts = {k: v for k, v in (room_state.get("mp_pending_ts") or {}).items() if k not in elsewhere}
        window_opened_at = room_state.get("window_opened_at")
        pre_merge_commands: list[dict[str, Any]] = []
        for m in members:
            mid = m["member_id"]
            if mid in pending:
                ts_arr = pending_ts.get(mid)
                if ts_arr is not None and window_opened_at is not None:
                    r_ms: int | None = max(0, round((float(ts_arr) - float(window_opened_at)) * 1000))
                else:
                    r_ms = None
                pre_merge_commands.append({
                    "member": anonymous_member_label(entry, mid) or "Player",
                    "text": pending[mid],
                    "reaction_ms": r_ms,
                })
        chain = room_state.get("chain_pending", "") or ""
        steps = _mp_steps_for_tick(entry, members, pending)
        if not steps and len(members) > 1 and not _mp_chain_is_per_player(members, chain):
            # An unnamed queued line belongs to the one player who wrote it. With several players
            # it is never replayed as a shared command (it would act for players who never asked).
            owner = str(room_state.get("chain_owner") or "")
            owner_member = next((m for m in members if m.get("member_id") == owner), None)
            if owner_member is not None and owner not in pending and chain.strip() and not _mp_is_wait_text(chain):
                steps = {owner: chain.strip()}
            elif not pending:
                from core.engine.tick_chain import LIVE_CLOCK_WAIT

                chain = LIVE_CLOCK_WAIT
        if not pending and not chain:
            return None
        if pending or steps:
            # Every player's current step (their command, else their own queued steps) in one tick.
            text = mp.merged_command(members, pending, chain, steps)
        else:
            text = chain
        if pending:
            body = CommandRequest.model_construct(command=text, continue_chain=False, request_id=None,
                                                  background_chain=False)
        else:
            # Nobody typed: the next tick of the chain (MaxTicks counts it). The chain's text is the
            # per-player lines when the server holds queued steps.
            if steps:
                room_state["chain_pending"] = text
            body = CommandRequest.model_construct(command="(chain)", continue_chain=True, request_id=None,
                                                  background_chain=False)
        commanders = [k for k in pending if k not in elsewhere]
        if len(commanders) == 1:
            room_state["chain_owner"] = commanders[0]
        elif len(commanders) > 1:
            room_state["chain_owner"] = ""
        room_state["mp_pending"] = {k: v for k, v in (room_state.get("mp_pending") or {}).items() if k in elsewhere}
        room_state["mp_pending_ts"] = {k: v for k, v in (room_state.get("mp_pending_ts") or {}).items() if k in elsewhere}
        room_state["mp_seq"] = int(room_state.get("mp_seq", 0)) + 1
        room_state["mp_last_action"] = text
        room_state["mp_playing"] = True  # commands sent from here on go to the next tick
        old_occupants: list[str] = []
        old_room_sid = ""
        try:
            _mp_disarm(session_id)
            _cancel_speculation(session_id)
            _ws_broadcast(session_id, {"type": "moving"})
            state = await _play_tick(session_id, entry, body, use_mock, log_kind="multiplayer", speculate=False,
                                     trigger=_mp_trigger(session_id, entry, pending, chain, requester, bool(steps)),
                                     skip_member=requester, telemetry_commands=pre_merge_commands)
            if entry.get("persistent"):
                meta = entry.get("persistent") or {}
                old_room_sid = str(meta.get("room_session_id") or "")
                old_occupants = pw.occupants(old_room_sid) if old_room_sid else []
                state = await _apply_persistent_tick_moves(
                    session_id, entry, state,
                    command=text, use_mock=use_mock, held_lock=lock_id,
                )
            new_room = _clock_key(session_id)[1]
            if not entry.get("persistent"):
                for m in members:
                    m["room"] = new_room  # they travel together
            _mp_store_steps(entry, state)
            _reapply_player_sprites(session_id, entry)
            _mp_adopt_renames(entry)
            _stamp_versions(state, entry)
            _mp_deliver(session_id, entry, state, requester)
            await _persist_session(session_id)
            room_state = _room_entry(entry, session_id) or entry
            room_alive = True
            if entry.get("persistent"):
                room_alive = any(
                    not (_sessions.get(sid) or {}).get("run_ended")
                    for sid in _room_occupant_sessions(entry, session_id)
                )
            elif entry.get("run_ended"):
                room_alive = False
            if room_alive and (state.pending_actions or room_state.get("mp_pending") or room_state.get("chain_pending")):
                # The model's typing window is the shared tick deadline every client counts down to.
                # Commands sent while this tick played belong to the next tick: it plays at that deadline,
                # or earlier once every connected player has a command (checked when a command arrives).
                window = max(state.reaction_window_ms, 0) / 1000.0
                delay = window if window > 0 else 0.0
                _mp_arm(session_id, delay)
                if entry.get("persistent") and old_room_sid and old_room_sid != _room_id(session_id, entry):
                    leftover = [sid for sid in old_occupants if sid != session_id and sid in _sessions]
                    old_room = pw.live_room_entry(old_room_sid)
                    if leftover and old_room is not None and (old_room.get("chain_pending") or old_room.get("mp_pending")):
                        _mp_arm(leftover[0], delay)
                _stamp_versions(state, entry)  # carries the new deadline
        finally:
            finished_room = pw.live_room_entry(old_room_sid) if old_room_sid else (_room_entry(entry, session_id) or entry)
            if finished_room is not None:
                finished_room["mp_playing"] = False
            current_room = _room_entry(entry, session_id) if entry is not None else None
            if current_room is not None:
                current_room["mp_playing"] = False
        extra = old_occupants if entry.get("persistent") else None
        _ws_push_persistent(session_id, skip=requester, extra=extra)  # occupants see the finished turn
        return state


async def _mp_member_state(session_id: str, entry: Dict[str, Any], member: Dict[str, Any]) -> RenderState:
    """The current room for one member, with the ticks they have not seen yet (missed_ticks)."""
    lock = _turn_lock(_mp_lock_id(session_id, entry))
    if not lock.locked():
        async with lock:
            live = _find_session(session_id)
            if live is not None:
                _mp_prune(session_id, live)
                entry = live
                member = mp.find_member(entry, member.get("member_id")) or member
    version = _entry_world_version(entry)
    adopt = entry.get("adopted_world_version") != version
    current = await _current_render_state(session_id, entry, adopt=adopt)
    entry["adopted_world_version"] = version
    inbox = _mp_inbox.get(session_id, {}).pop(member["member_id"], [])
    final = current
    missed = inbox
    if inbox and inbox[-1].world_version == version:
        final = inbox[-1].model_copy(deep=True)
        missed = inbox[:-1]
    _mp_attach_missed(final, missed)
    return await _apply_player_language(_stamp_versions(final, entry, member), entry, member)


async def _mp_command(session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool,
                      member_id: str | None, arrived_at: float | None = None) -> RenderState:
    member = _member_or_403(entry, member_id)
    now_ts = arrived_at if arrived_at is not None else time.time()
    entry["last_activity"] = now_ts
    if body.continue_chain or entry.get("run_ended"):
        return await _mp_member_state(session_id, entry, member)  # only the server advances ticks
    lock = _turn_lock(_mp_lock_id(session_id, entry))
    async with lock:
        live = _find_session(session_id) or entry
        entry = live
        _mp_prune(session_id, entry)
        member = _member_or_403(entry, member_id)
        room = _room_entry(entry, session_id) or entry
        room.setdefault("mp_pending", {})[member["member_id"]] = body.command.strip()[:MAX_COMMAND_CHARS]
        room.setdefault("mp_pending_ts", {})[member["member_id"]] = now_ts
        room["mp_use_mock"] = use_mock
        members = _all_room_members(entry, session_id)
        connected = _mp_expected(session_id, entry, member["member_id"])
        # The tick fires when every connected player (already in the room) has sent a command, or when
        # the deadline (the typing window) runs out, whichever comes first. While a tick plays, a command
        # only waits: the tick arms the next deadline when it ends.
        playing = bool(room.get("mp_playing"))  # a tick is loading: this command is for the next one
        pending_now = room.get("mp_pending") or {}
        everyone_ready = bool(not playing and connected and all(m["member_id"] in pending_now for m in connected))
        play_now = everyone_ready or (not playing and not _mp_armed(session_id))
        if realm_fixed_tick(live["orchestrator"].session.current_level_template()) and _mp_armed(session_id):
            play_now = False  # fixed tick: commands wait for the tick deadline
        seq = int(room.get("mp_seq", 0))
    if play_now:
        # Everybody has moved: the others see it now, even if a tick still holds the lock.
        _ws_broadcast(session_id, {"type": "moving"})
        state = await _mp_tick(session_id, member["member_id"], use_mock, seq=seq)
        if state is not None:
            earlier = _mp_inbox.get(session_id, {}).pop(member["member_id"], [])
            out = state.model_copy(deep=True)
            _mp_attach_missed(out, earlier)
            return await _apply_player_language(_stamp_versions(out, entry, member), entry, member)
        return await _mp_member_state(session_id, entry, member)
    state = await _mp_member_state(session_id, entry, member)
    state.queued = True
    _ws_push_persistent(session_id, skip=member["member_id"])  # the others see who they are waiting for
    pending = room.get("mp_pending") or {}
    waiting_ids = {m["member_id"] for m in connected}
    state.waiting_for = [
        m["name"] for m in members if m["member_id"] not in pending and m["member_id"] in waiting_ids
    ]
    return state


@app.get("/sessions/{session_id}/presence")
async def presence(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """Heartbeat from an open tab (the middleware records it). Does not refresh the idle TTL."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    pres_entry = _sessions[session_id]
    log_lifecycle_event(
        session_id,
        event="presence",
        turn=int(pres_entry.get("turn", 0)),
        entry=pres_entry,
        member=anonymous_member_label(pres_entry, x_member_id) if mp.is_multiplayer(pres_entry) else None,
    )
    return {"ok": True}


def _player_body_obj(session_id: str, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    room = _room_entry(entry, session_id) or entry
    session = room.get("session") or getattr(room.get("orchestrator"), "session", None)
    if session is None:
        return None
    member = (mp.ensure_members(entry) or [{}])[0]
    obj = (session.current_objects or {}).get(member.get("body") or "")
    return obj if isinstance(obj, dict) else None


def _reapply_player_sprites(session_id: str, entry: Dict[str, Any]) -> None:
    """Keep each persistent player's generated knight on their body across ticks and rooms."""
    if not entry.get("persistent"):
        return
    try:
        from core.sprites import player_sprites
    except Exception:
        return
    room_sid = str((entry.get("persistent") or {}).get("room_session_id") or "")
    for sid, other in (pw.occupant_entries(room_sid, _sessions.get) if room_sid else [(session_id, entry)]):
        meta = other.get("persistent") or {}
        token = str(meta.get("player_token") or "")
        obj = _player_body_obj(sid, other)
        if token and obj is not None:
            player_sprites.apply_player_sprite(obj, token)


async def _generate_player_sprite_task(session_id: str) -> None:
    from core.sprites import player_sprites
    from core.sprites.sprite_manager import sprite_style_from_level

    entry = _sessions.get(session_id)
    if not entry or not entry.get("persistent"):
        return
    meta = entry.get("persistent") or {}
    token = str(meta.get("player_token") or "")
    obj = _player_body_obj(session_id, entry)
    if not token or obj is None:
        return
    if player_sprites.saved_player_sprite(token):
        if player_sprites.apply_player_sprite(obj, token):
            pw.bump_world_version()
            _ws_push_persistent(session_id)
        return
    if str(meta.get("sprite_generated_checked") or "") == "1":
        return
    room = _room_entry(entry, session_id) or entry
    session = room.get("session") or getattr(room.get("orchestrator"), "session", None)
    style = sprite_style_from_level(session.current_level_template()) if session is not None else ""
    level_name = str(meta.get("room_id") or (getattr(session, "current_level_name", "") if session is not None else ""))
    world_id = str(meta.get("world_id") or "")
    appearance = player_appearance_spec(_get_repo(), level_name, world_id)
    rec = await player_sprites.generate_player_sprite(
        token, str(obj.get("sprite_description") or ""), style, appearance_spec=appearance
    )
    live = _sessions.get(session_id)
    if rec and live is not None and live.get("persistent"):
        obj = _player_body_obj(session_id, live)
        if obj is not None and player_sprites.apply_player_sprite(obj, token):
            pw.bump_world_version()
            _ws_push_persistent(session_id)


def _schedule_player_sprite(session_id: str, *, new_player: bool) -> None:
    """Once per player: reuse their generated knight, or generate one for a new player."""
    entry = _sessions.get(session_id)
    if not entry or not entry.get("persistent"):
        return
    meta = entry.get("persistent") or {}
    token = str(meta.get("player_token") or "")
    if not token:
        return
    from core.sprites import player_sprites

    if not new_player and not player_sprites.saved_player_sprite(token):
        return
    try:
        asyncio.get_running_loop().create_task(_generate_player_sprite_task(session_id))
    except RuntimeError:
        pass


async def _join_persistent_world(host_session_id: str, host_entry: Dict[str, Any], body: "JoinRequest") -> dict:
    """Join link into a shared persistent world: the invitee becomes a new player of the host's
    world, in the room the host is in now, under their own player session."""
    meta = host_entry.get("persistent") or pw.player_meta(host_session_id) or {}
    world_id = str(meta.get("world_id") or "")
    room_id = str(meta.get("room_id") or "")
    if not world_id or not room_id:
        room = _room_entry(host_entry, host_session_id) or host_entry
        info = room.get("persistent_room") or {}
        world_id = world_id or str(info.get("world_id") or "")
        room_id = room_id or str(info.get("room_id") or "")
    if not world_id or not room_id:
        raise HTTPException(status_code=409, detail="That game is not running anymore. Ask for a new link.")
    if host_entry.get("run_ended"):
        raise HTTPException(status_code=409, detail="That run has ended. Ask for a new link.")
    if not pw.is_world_shared(world_id):
        pw.mark_world_shared(world_id)
        pw.bump_world_version()
        _ws_push_persistent(host_session_id)
    new_sid = new_session_id()
    new_entry = _get_or_create_session(new_sid)
    new_entry["last_activity"] = time.time()
    new_entry["language"] = host_entry.get("language") or "English"
    display = str(body.name or "").strip()
    async with _world_name_lock(world_id):
        try:
            identity = pw.resolve_identity(
                player_token="",
                resume_code="",
                language=str(new_entry.get("language") or "English"),
                display_name=display,
                world_id=world_id,
            )
        except (pw.DisplayNameTaken, DuplicateDisplayNameError) as exc:
            _sessions.pop(new_sid, None)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    identity["current_room"] = room_id
    room_sid = pw.room_session_id(world_id, room_id)
    async with _turn_lock(room_sid):
        state = await _start_persistent_world_locked(
            new_sid,
            new_entry,
            world_id=world_id,
            room_id=room_id,
            identity=identity,
            use_mock=bool(host_entry.get("use_mock")),
        )
    member = mp.ensure_members(new_entry)[0]
    _client_seen.setdefault(new_sid, {})[member["member_id"]] = time.monotonic()
    await _persist_session(new_sid)
    _schedule_player_sprite(new_sid, new_player=True)
    return {
        "session_id": new_sid,
        "member_id": member["member_id"],
        "name": member.get("name", ""),
        "body": member.get("body", ""),
        "state": state.model_dump(),
        "player_token": str((new_entry.get("persistent") or {}).get("player_token") or ""),
        "resume_code": str((new_entry.get("persistent") or {}).get("resume_code") or ""),
    }


@app.post("/sessions/{session_id}/share")
async def share_world(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """Mark this session's persistent world shared so others can join via its link."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    _member_or_403(entry, x_member_id)
    meta = entry.get("persistent") or pw.player_meta(session_id) or {}
    world_id = str(meta.get("world_id") or "")
    if world_id:
        pw.mark_world_shared(world_id)
        pw.bump_world_version()
        _ws_push_persistent(session_id)
    return {"persistent_world": world_id, "persistent_world_shared": True}


@app.post("/sessions/{session_id}/join")
async def join_session(
    session_id: str,
    body: JoinRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> dict:
    """Join a running session as another player. Returns the new member's id (send it as X-Member-Id)."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="That game is not running anymore. Ask for a new link.")
    async with _turn_lock(session_id):
        entry = _find_session(session_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="That game is not running anymore. Ask for a new link.")
        room = _room_entry(entry, session_id) or entry
        _require_visible_level(room["orchestrator"].session.current_level_name)
        if _is_persistent_shared_room(entry):
            return await _join_persistent_world(session_id, entry, body)
        if entry.get("run_ended"):
            raise HTTPException(status_code=409, detail="That run has ended. Ask for a new link.")
        back = _mp_reclaimable(session_id, entry, body)
        if back is not None:
            # The same player again (their earlier seat, or a seat under their name whose client is
            # gone): they get it back with its body, no join note.
            _client_seen.setdefault(session_id, {})[back["member_id"]] = time.monotonic()
            entry["last_activity"] = time.time()
            state = await _mp_member_state(session_id, entry, back)
            _ws_push(session_id, skip=back["member_id"])
            return {"session_id": session_id, "member_id": back["member_id"], "name": back["name"],
                    "body": back["body"], "state": state.model_dump(), "rejoined": True}
        _mp_prune(session_id, entry)  # a player who left frees their slot
        session = entry["orchestrator"].session
        try:
            member = mp.add_member(
                entry, body.name, (session.current_objects or {}).keys(), entry.get("open_notes") or []
            )
        except mp.MembersFull as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        member["objects_at_join"] = sorted((session.current_objects or {}).keys())
        entry["shared"] = True
        _client_seen.setdefault(session_id, {})[member["member_id"]] = time.monotonic()
        entry["last_activity"] = time.time()
        _mp_sync_party(entry)
        host = mp.ensure_members(entry)[0]
        start = mp.starting_states(session.current_level_template())
        join_text = mp.join_note(member["name"], member["body"], member["inventory"], host["body"], start)
        if entry.get("lockstep_runner") is not None:
            entry["lockstep_runner"].add_joined_player(member, join_text)
            state = await _lockstep_render_state(session_id, entry, member)
            _ws_push(session_id, skip=member["member_id"])
            return {"session_id": session_id, "member_id": member["member_id"], "name": member["name"],
                    "body": member["body"], "state": state.model_dump()}
        if entry.get("timeline_runner") is not None:
            entry["timeline_runner"].add_joined_player(member, join_text)
            state = await _timeline_render_state(session_id, entry, member)
            _ws_push(session_id, skip=member["member_id"])
            return {"session_id": session_id, "member_id": member["member_id"], "name": member["name"],
                    "body": member["body"], "state": state.model_dump()}
        _open_note(entry, "join", join_text,
                   name=member["name"], body=member["body"], member_id=member["member_id"])
        # From now on only the server plays ticks: no client chain, no background play, no speculation.
        _cancel_speculation(session_id)
        _disarm_chain_watch(session_id)
        _live_clock_disarm(session_id)
        _chain_hold.pop(session_id, None)
        _chain_clients.discard(session_id)
        for missed in _chain_missed.pop(session_id, []):
            _mp_deliver(session_id, entry, missed, member["member_id"])
        if entry.get("chain_pending") and not _mp_armed(session_id):
            # The server clock takes over the deadline the single-player clock was counting to.
            left = float(entry.get("sp_deadline") or 0) - time.time()
            window = int(entry.get("last_reaction_window_ms", 0) or 0) / 1000.0
            if entry.get("sp_deadline"):
                _mp_arm(session_id, max(left, 0.0))
            elif window > 0:
                _mp_arm(session_id, window)
        try:
            if log_structured is not None:
                log_structured("member_joined", session_id=session_id, members=len(entry["members"]))
        except Exception:
            pass
        state = await _mp_member_state(session_id, entry, member)
    _ws_push(session_id, skip=member["member_id"])
    return {"session_id": session_id, "member_id": member["member_id"], "name": member["name"],
            "body": member["body"], "state": state.model_dump()}


@app.post("/sessions/{session_id}/hotkeys")
async def set_hotkeys(
    session_id: str,
    body: HotkeysRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """Save the requesting seat's nine hotkey slots (or reset them). Kept for this session only."""
    _require_game_token(x_game_token, x_game_token_header)
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    member = _member_or_403(entry, x_member_id)
    if body.reset:
        session = entry["orchestrator"].session
        member["hotkeys"] = hk.defaults_for(entry, session.current_level_template())
    else:
        member["hotkeys"] = hk.normalize(body.slots)
    return {"hotkeys": list(member["hotkeys"])}


@app.post("/sessions/{session_id}/name")
async def rename_member(
    session_id: str,
    body: NameRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> dict:
    """Set the requesting member's display name."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    world_id = ""
    persistent_meta = entry.get("persistent")
    if isinstance(persistent_meta, dict):
        world_id = str(persistent_meta.get("world_id") or "")

    async def _rename_locked() -> dict:
        async with _turn_lock(_mp_lock_id(session_id, entry)):
            live = _find_session(session_id)
            if live is None:
                raise HTTPException(status_code=404, detail="Unknown session_id")
            member = _member_or_403(live, x_member_id)
            name = mp.clean_name(body.name, member.get("name", ""))
            meta = live.get("persistent")
            if isinstance(meta, dict) and meta.get("world_id"):
                try:
                    pw.ensure_display_name_available(
                        str(meta.get("world_id") or ""),
                        name,
                        exclude_player_token=str(meta.get("player_token") or ""),
                        exclude_session_id=session_id,
                    )
                except pw.DisplayNameTaken as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
            else:
                taken = {m.get("name") for m in _all_room_members(live, session_id) if m is not member}
                if name in taken:
                    raise HTTPException(status_code=409, detail="The other player already uses that name.")
            old = member.get("name", "")
            member["name"] = name
            if name != old and (mp.is_multiplayer(live) or live.get("persistent")):
                _mp_rename_note(live, member, old, name, session_id)
            _mp_sync_party(live)
            if isinstance(meta, dict):
                meta["display_name"] = name
                try:
                    pw.save_player_from_room(session_id, live)
                except (pw.DisplayNameTaken, DuplicateDisplayNameError) as exc:
                    member["name"] = old
                    meta["display_name"] = old
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                pw.bump_world_version()
                _ws_push_persistent(session_id)
            else:
                _ws_push(session_id)
            members = _all_room_members(live, session_id)
            return {"name": name, "members": [{"name": m.get("name", ""), "body": m.get("body", ""), "host": bool(m.get("host"))}
                                             for m in members]}

    if world_id:
        async with _world_name_lock(world_id):
            return await _rename_locked()
    return await _rename_locked()


@app.post("/sessions/{session_id}/language", response_model=RenderState)
async def set_language(
    session_id: str,
    body: LanguageUpdateRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> RenderState:
    """Update this player's language mid-session. Canonical room state stays English."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    entry = _find_session(session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    member = _member_or_403(entry, x_member_id)
    language = normalize_language(body.language)
    member["language"] = language
    if not mp.is_multiplayer(entry) or member.get("host"):
        entry["language"] = language
    meta = entry.get("persistent")
    if isinstance(meta, dict):
        meta["language"] = language
        pw.save_player_from_room(session_id, entry)
    entry["last_activity"] = time.time()
    await _persist_session(session_id)
    if mp.is_multiplayer(entry):
        return await _mp_member_state(session_id, entry, member)
    return await _apply_player_language(
        _stamp_versions(await _current_render_state(session_id, entry), entry, member),
        entry,
        member,
    )


def _mp_rename_note(
    entry: Dict[str, Any], member: Dict[str, Any], old: str, name: str, session_id: str = ""
) -> None:
    """The model renames the player's body and inventory on the next tick; the code only tells it and
    tracks the names it expects (adopted once the model has done it, see _mp_adopt_renames)."""
    room = _room_entry(entry, session_id) or entry
    session = room["orchestrator"].session
    objects = session.current_objects or {}
    used = _mp_reserved_names(entry, session_id, skip_member=member)
    new_body = mp.body_name_for(name, used)
    new_inventory = mp.body_name_for(f"{new_body}_Inventory", used | {new_body})
    host = mp.ensure_members(entry)[0]
    if member.get("body") not in objects:
        # Not in the room yet: the join note has not been seen, so it is rewritten with the new name.
        member["body"], member["inventory"] = new_body, new_inventory
        member.pop("rename", None)
        stale = [n for n in room.get("open_notes") or []
                 if n.get("kind") == "join" and _note_belongs_to(n, member, old)]
        if stale:
            session.prompt_notes = [n for n in session.prompt_notes if n not in [s["text"] for s in stale]]
            room["open_notes"] = [n for n in room.get("open_notes") or [] if n not in stale]
            start = mp.starting_states(session.current_level_template())
            host_body = host.get("body") or mp.body_for(0)
            if entry.get("persistent"):
                room_members = _all_room_members(entry, session_id)
                host_member = next((m for m in room_members if m is not member), host)
                host_body = host_member.get("body") or host_body
            _open_note(entry, "join", mp.join_note(name, new_body, new_inventory, host_body, start),
                       name=name, body=new_body, member_id=member.get("member_id"))
        return
    _drop_member_notes(entry, member, old)
    _open_note(entry, "rename", mp.rename_note(old, name, member.get("body", ""), member.get("inventory", ""),
                                               new_body, new_inventory),
               name=name, body=new_body, inventory=new_inventory,
               old_body=member.get("body", ""), old_inventory=member.get("inventory", ""),
               member_id=member.get("member_id"))
    member["rename"] = {"body": new_body, "inventory": new_inventory}


_assistant_clients: Dict[str, CelerisClient] = {}
MAX_ASSISTANT_LIBRARY_CHARS = 2_000_000


def _assistant_client(model: str) -> CelerisClient:
    """One Celeris client per model, on the model's own URL (not the game's CELERIS_API_URL)."""
    if model not in _assistant_clients:
        _assistant_clients[model] = CelerisClient(api_url=api_url_for_model(model), default_model=model)
    return _assistant_clients[model]


def _assistant_quota() -> DailyQuota:
    return get_daily_quota()


@app.post("/sessions/{session_id}/assistant", response_model=AssistantResponse)
async def level_assistant(
    session_id: str,
    body: AssistantRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
):
    """Level editor assistant: a short reply and at most one checked patch.

    Uses the shared daily quota; returns 429 with the quota message when it is used up.
    """
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    repo = orchestrator.session.level_repo
    published = {name: repo.get_level(name) or {} for name in repo.list_levels()}
    library = dict(orchestrator.session.get_registered_levels())
    # The client's current library wins over the copy synced when the session started.
    if len(json.dumps(body.levels, ensure_ascii=False)) > MAX_ASSISTANT_LIBRARY_CHARS:
        raise HTTPException(status_code=400, detail="Your level library is too large to send to the assistant.")
    for raw_name, data in body.levels.items():
        name = GameSession.normalize_level_stem(str(raw_name))
        if name and isinstance(data, dict):
            library[name] = {k: v for k, v in data.items() if k != "level_name"}

    started = time.monotonic()
    level_name = str((body.level or {}).get("level_name") or "") if isinstance(body.level, dict) else ""

    def _log(status: int, outcome=None, error: str | None = None) -> None:
        log_call(
            "/sessions/{id}/assistant",
            status=status,
            level_name=level_name,
            message=body.message,
            history_len=len(body.history),
            model=outcome.model if outcome else None,
            calls=outcome.calls if outcome else None,
            raw_replies=outcome.raw_replies if outcome else None,
            reply=outcome.reply if outcome else None,
            patch=outcome.patch if outcome else None,
            patch_ops=len(outcome.patch.get("ops") or []) if outcome and outcome.patch else None,
            summary=outcome.summary if outcome and outcome.summary else None,
            patch_error=outcome.patch_error if outcome and outcome.patch_error else None,
            changed_levels=[c.level_name for c in outcome.changes] if outcome and outcome.changes else None,
            format_error=outcome.format_error if outcome and outcome.format_error else None,
            retry_suggested=outcome.retry_suggested if outcome else None,
            error=error,
            latency_ms=round((time.monotonic() - started) * 1000),
            cost_usd=round(outcome.cost_usd, 6) if outcome else None,
        )

    try:
        outcome = await run_assistant(
            message=body.message,
            level=body.level,
            history=[item.model_dump() for item in body.history],
            published=published,
            library=library,
            quota=_assistant_quota(),
            client_for_model=_assistant_client,
        )
    except QuotaExhaustedError as e:
        _log(429, error="quota_exhausted")
        return JSONResponse(status_code=429, content={"detail": e.message, **e.to_http_detail()})
    except AssistantRequestError as e:
        _log(400, error=str(e))
        raise HTTPException(status_code=400, detail=str(e)) from e
    except AssistantUnavailableError as e:
        _log(503, error=f"unavailable: {e}")
        raise HTTPException(
            status_code=503,
            detail="The level assistant is unavailable right now. Try again in a moment.",
        ) from e
    except Exception as e:
        _log(500, error=f"{type(e).__name__}: {e}")
        raise

    _log(200, outcome)
    return AssistantResponse(
        reply=outcome.reply,
        patch=outcome.patch,
        level=outcome.level,
        summary=outcome.summary,
        patch_error=outcome.patch_error,
        retry_suggested=outcome.retry_suggested,
        changes=[c.to_dict() for c in outcome.changes],
        dungeon=outcome.dungeon,
        dungeon_max_levels=DUNGEON_MAX_LEVELS,
        warning=outcome.warning,
    )


class SpritePreviewRequest(BaseModel):
    object_name: str = Field(min_length=1, max_length=64)
    sprite_description: str = Field(min_length=1, max_length=sprite_preview.MAX_DESCRIPTION_CHARS)
    regenerate: bool = False
    sprite_id: str = Field(default="", max_length=64)
    # True for the editor's large view: return the existing 256 px sprite, never draw (404 if none).
    existing_only: bool = False
    # Scene SpriteStyle. Used only when this call draws a new image; not part of the cache key.
    sprite_style: str = Field(default="", max_length=512)
    # True when the object is a full-bleed tile: dedicated prompt, cache suffix, no chroma key.
    fill_cell: bool = False


class CachedSpritesRequest(BaseModel):
    objects: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


def _sprite_manager_or_none():
    try:
        return get_sprite_manager()
    except Exception:
        return None


@app.get("/levels/sprite-preview/budget")
async def sprite_preview_budget(
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
):
    """Today's sprite preview budget (separate from the level assistant's)."""
    _require_game_token(x_game_token, x_game_token_header)
    return {"budget": sprite_preview.get_preview_quota().status().as_dict()}


@app.post("/levels/sprite-preview")
async def sprite_preview_endpoint(
    body: SpritePreviewRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
):
    """Level editor: show (or, with regenerate, redraw) one object's sprite on a button click.

    Existing sprites are free; new images are charged to the sprite preview budget and 429
    when it is used up. The response carries a sprite_id the editor saves with the level.
    """
    _require_game_token(x_game_token, x_game_token_header)
    started = time.monotonic()
    quota = sprite_preview.get_preview_quota()
    spent_before = quota.status().spent_usd

    def _log(status: int, result=None, error: str | None = None) -> None:
        log_call(
            "/levels/sprite-preview",
            status=status,
            object_name=body.object_name,
            sprite_description=body.sprite_description,
            regenerate=body.regenerate,
            sprite_id_in=body.sprite_id or None,
            sprite_id=getattr(result, "sprite_id", None),
            source=getattr(result, "source", None),
            error=error,
            latency_ms=round((time.monotonic() - started) * 1000),
            cost_usd=round(max(0.0, quota.status().spent_usd - spent_before), 6),
        )

    from core.sprites.sprite_manager import bind_sprite_style, reset_sprite_style

    style_token = bind_sprite_style(body.sprite_style)
    try:
        result = await sprite_preview.preview_sprite(
            mgr=_sprite_manager_or_none(),
            object_name=body.object_name,
            description=body.sprite_description,
            regenerate=body.regenerate,
            current_sprite_id=body.sprite_id,
            quota=quota,
            existing_only=body.existing_only and not body.regenerate,
            fill_cell=body.fill_cell,
        )
    except sprite_preview.PreviewBudgetExhausted as e:
        _log(429, error="quota_exhausted")
        return JSONResponse(
            status_code=429,
            content={"detail": str(e), "error": "quota_exhausted", "budget": e.status.as_dict()},
        )
    except sprite_preview.PreviewNotFound as e:
        _log(404, error=str(e))
        raise HTTPException(status_code=404, detail=str(e)) from e
    except sprite_preview.PreviewError as e:
        _log(400, error=str(e))
        raise HTTPException(status_code=400, detail=str(e)) from e
    except sprite_preview.PreviewUnavailable as e:
        _log(502, error=str(e))
        raise HTTPException(status_code=502, detail=str(e)) from e
    except Exception as e:
        _log(500, error=f"{type(e).__name__}: {e}")
        raise
    finally:
        reset_sprite_style(style_token)
    _log(200, result)
    return result.as_dict()


@app.post("/levels/sprite-preview/cached")
async def sprite_preview_cached(
    body: CachedSpritesRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
):
    """Level editor grid/palette: 64 px sprites that already exist. Never generates; free."""
    _require_game_token(x_game_token, x_game_token_header)
    return {"sprites": sprite_preview.cached_thumbnails(_sprite_manager_or_none(), body.objects)}


@app.get("/sessions/{session_id}/placeholder_image")
async def placeholder_image(session_id: str) -> Response:
    """Phase 3 placeholder: always returns no content.

    The thin Godot client must interpret non-200 as "draw a solid white square"
    in the image/preview area. No PNGs are served in this phase.
    """
    # Explicitly no image. Godot falls back to white square.
    return Response(status_code=204)


# ------------------------------------------------------------------
# Real sprite serving (Grok Imagine pipeline)
# ------------------------------------------------------------------

@app.get("/sessions/{session_id}/sprites/{object_name}/{size}")
async def get_sprite_image(
    session_id: str,
    object_name: str,
    size: int,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
    x_member_id: str | None = Header(default=None, alias="X-Member-Id"),
) -> Response:
    """
    Serve a generated sprite PNG for a specific object in the session.

    Size must be 64 (grid) or 256 (hover/preview).
    The authoritative sprite_description is taken from the live session state,
    not from the URL (URLs in RenderState are only hints).
    """
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session")

    entry = _sessions[session_id]
    lockstep: LockstepSessionRunner | None = entry.get("lockstep_runner")
    lockstep_room = None
    if lockstep is not None:
        member = _member_or_403(entry, x_member_id)
        actor = str(member.get("body") or "")
        lockstep_room = lockstep.world.room_of(actor) or lockstep.world.rooms[lockstep.start_level]
        current_objects = lockstep_room.board.objects or {}
    else:
        orchestrator: TurnOrchestrator = entry["orchestrator"]
        current_objects = orchestrator.session.current_objects or {}

    obj_data = current_objects.get(object_name)
    if not obj_data:
        raise HTTPException(status_code=404, detail=f"Object '{object_name}' not found in session")

    desc = ""
    if isinstance(obj_data, dict):
        desc = obj_data.get("sprite_description", "")
    else:
        desc = getattr(obj_data, "sprite_description", "") or ""

    if not desc or not str(desc).strip():
        raise HTTPException(status_code=404, detail=f"No sprite description for '{object_name}'")

    from core.sprites.sprite_manager import read_fill_cell
    fill_cell = read_fill_cell(obj_data)

    # The designer picked this sprite in the editor and its description still matches.
    pick = sprite_preview.pick_paths_for(obj_data)
    if pick is not None:
        return Response(content=(pick[0] if size <= 64 else pick[1]).read_bytes(), media_type="image/png")

    try:
        mgr = get_sprite_manager()
        from core.sprites.sprite_manager import (
            bind_sprite_session,
            bind_sprite_style,
            reset_sprite_session,
            reset_sprite_style,
            sprite_style_from_level,
        )

        start = time.time()
        session_token = bind_sprite_session(session_id)
        style_token = bind_sprite_style(
            sprite_style_from_level(
                lockstep_room.level_data
                if lockstep_room is not None
                else orchestrator.session.current_level_template()
            )
        )
        try:
            await mgr.adopt_cached_descriptions({object_name: obj_data})
            if isinstance(obj_data, dict):
                desc = obj_data.get("sprite_description", "") or desc
            else:
                desc = getattr(obj_data, "sprite_description", "") or desc
            png_bytes = await mgr.get_bytes(object_name, str(desc), size=size, fill_cell=fill_cell)
        finally:
            reset_sprite_style(style_token)
            reset_sprite_session(session_token)
        latency = int((time.time() - start) * 1000)
        try:
            if get_metrics is not None:
                get_metrics().inc("sprite_serve_requests_total", 1)
            if log_structured is not None:
                log_structured("sprite_serve", object=object_name, size=size, latency_ms=latency, ok=bool(png_bytes))
        except Exception:
            pass
    except ValueError as ve:
        # No credentials configured — real sprites are required
        try:
            if log_error is not None:
                log_error("sprite_serve_error", ve, object=object_name, code=503)
        except Exception:
            pass
        raise HTTPException(status_code=503, detail=str(ve))
    except Exception as e:
        try:
            if log_error is not None:
                log_error("sprite_serve_error", e, object=object_name, code=500)
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Sprite generation error: {e}")

    if not png_bytes:
        raise HTTPException(status_code=404, detail="Sprite not available")

    return Response(content=png_bytes, media_type="image/png")


# ------------------------------------------------------------------
# Development entry point
# ------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    # IMPORTANT for Render, Docker, Fly.io, etc.:
    # We must listen on 0.0.0.0 (all interfaces) on the port provided by the platform.
    # Render (and similar) always set the PORT environment variable for web services.
    port = int(os.getenv("PORT", "8765"))
    host = "0.0.0.0"

    # Locally (when no PORT env var), some people prefer localhost only.
    # But for simplicity and to avoid "works on my machine but not on Render" issues,
    # we now always use 0.0.0.0. It's safe for local dev too (only your machine can reach it).
    # If you really want strict localhost locally, you can do:
    #   host = "127.0.0.1" if not os.getenv("PORT") else "0.0.0.0"

    # Recommendation: do not use --reload while actively developing the Godot client
    # (file watchers can interfere with control files in the Grok Build Tester).
    # Graceful shutdown (Render sends SIGTERM on deploy): mark the app as draining so no new
    # turns start, then let uvicorn finish in-flight requests (LLM calls) before exiting.
    # Keep the grace below Render's shutdown delay: 30s, fixed for services with a disk.
    grace = float(os.getenv("SHUTDOWN_GRACE_SECONDS", "25"))

    class _DrainingServer(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            # uvicorn serves the imported core.main module, not this __main__ copy.
            import core.main as live_app

            live_app._draining = True
            super().handle_exit(sig, frame)

    config = uvicorn.Config(
        "core.main:app", host=host, port=port, reload=False, timeout_graceful_shutdown=grace
    )
    _DrainingServer(config).run()


# ------------------------------------------------------------------
# MCP server (Streamable HTTP at /mcp): level tools for designers' own AI assistants.
# Stateless JSON responses, so it needs no sticky sessions. Same X-Game-Token rule as the
# editor routes (header, or ?token= for clients that cannot set headers).
# ------------------------------------------------------------------

from starlette.routing import Route as _StarletteRoute  # noqa: E402

from core.mcp_server import build_mcp_server  # noqa: E402

_mcp_server = build_mcp_server(_get_repo, lambda: _assistant_quota())
_mcp_endpoint: Any = None


def _fresh_mcp_endpoint():
    """Build the MCP ASGI endpoint with a new session manager and return that manager."""
    global _mcp_endpoint
    # host="0.0.0.0" skips the SDK's localhost-only Host check; CORS and the token still apply.
    starlette_app = _mcp_server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True, host="0.0.0.0"
    )
    _mcp_endpoint = next(r for r in starlette_app.routes if getattr(r, "path", "") == "/mcp").app
    return _mcp_server.session_manager


class _McpWithToken:
    """ASGI wrapper (a class, so Starlette's Route passes scope/receive/send straight through)."""

    async def __call__(self, scope, receive, send):
        await _mcp_with_token(scope, receive, send)


async def _mcp_with_token(scope, receive, send):
    if scope["type"] == "http" and GAME_CLIENT_TOKEN:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        provided = headers.get("x-game-token")
        if not provided:
            from urllib.parse import parse_qs

            provided = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token") or [""])[0]
        if provided != GAME_CLIENT_TOKEN:
            response = JSONResponse(status_code=401, content={"detail": "Invalid client token"})
            await response(scope, receive, send)
            return
    if _mcp_endpoint is None:
        response = JSONResponse(status_code=503, content={"detail": "MCP server is not running."})
        await response(scope, receive, send)
        return
    await _mcp_endpoint(scope, receive, send)


app.router.routes.append(_StarletteRoute("/mcp", endpoint=_McpWithToken(), methods=["GET", "POST", "DELETE"]))
