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
import json
import os
import re
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, Literal

from pydantic import BaseModel, Field

from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator
from core.engine.tick_chain import (
    create_arrival_client,
    create_tick_router,
    max_ticks as tick_max_ticks,
    reaction_window_ms as tick_reaction_window_ms,
    background_enabled as tick_background_enabled,
    speculation_enabled as tick_speculation_enabled,
    tick_chain_enabled,
)
from core.llm import BaseLLMClient, create_llm_client, llm_key_env_for_provider, llm_provider

# For runtime reporting of where persistent data lives (llm_logs, sprites cache, obs)
from core.headless import paths as _path_config

from .api import (
    RenderState,
    SessionCreateResponse,
    CommandRequest,
    build_render_state,
    new_session_id,
    BehaviorsResponse,
    BehaviorsUpdateRequest,
    BehaviorsRejectedResponse,
    LevelSnapshotResponse,
    LevelApplyRequest,
    LevelValidateRequest,
    LevelValidateResponse,
    LlmTurnLogResponse,
    LlmTurnEntry,
    LevelCatalogResponse,
    LevelCatalogEntry,
    LevelSyncRequest,
    LevelSyncResponse,
    LevelRegisterResponse,
)
from core.parser import ResponseParser
from .api.behaviors_validation import BehaviorsValidationError, validate_behaviors_dict
from .api.level_validation import LevelStructureError, validate_level_structure
from .api.level_sync import level_record, register_library_levels
from .api.session_store import SessionStore, restore_into as _session_store_restore
from .api.models import (
    PlayFromStartRequest,
    PlayFromStartResponse,
    RuleFindingResponse,
    RuleFindingsResponse,
)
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
        _session_store.delete(sid)
        if not entry:
            continue
        try:
            orch: TurnOrchestrator = entry.get("orchestrator")
            llm = getattr(orch, "llm_client", None) if orch else None
            if llm is not None and hasattr(llm, "close"):
                # Best-effort async close (don't block cleanup loop)
                try:
                    await asyncio.wait_for(llm.close(), timeout=2.0)
                except Exception:
                    pass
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start background cleanup task on app startup; cancel on shutdown."""
    global _CLEANUP_TASK
    _CLEANUP_TASK = asyncio.create_task(_session_cleanup_loop())
    try:
        # One-time cache migrations (magenta fringe re-clean, then crop-to-fill); never blocks startup.
        from core.headless.paths import SPRITE_CACHE_DIR
        from core.sprites.rekey import start_sprite_cache_jobs_in_background

        start_sprite_cache_jobs_in_background(SPRITE_CACHE_DIR)
    except Exception as exc:
        print(f'[SpriteManager] sprite cache jobs not started: {exc!r}')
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


def _turn_lock(session_id: str) -> asyncio.Lock:
    return _turn_locks.setdefault(session_id, asyncio.Lock())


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


def _find_session(session_id: str) -> Dict[str, Any] | None:
    """The live entry, or one rebuilt from the store (after a restart or deploy), or None."""
    entry = _sessions.get(session_id)
    if entry is not None:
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
    try:
        if log_structured is not None:
            log_structured("session_restored", session_id=session_id, turn=entry.get("turn", 0))
    except Exception:
        pass
    return entry


def _get_repo() -> LevelRepository:
    # Levels live at the migration root /levels (same as headless and tests)
    return LevelRepository("levels")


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

_starting_level_display = DEFAULT_STARTING_LEVEL or "01_treasure_dungeon (default)"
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


def _apply_run_result(entry: Dict[str, Any], result: Dict[str, Any]) -> None:
    """Persist win/loss on the session when the run ends (not level transitions)."""
    if result.get("has_ended") and (result.get("has_won") or result.get("has_lost")):
        entry["run_ended"] = True
        entry["run_won"] = bool(result.get("has_won", False))
        entry["run_lost"] = bool(result.get("has_lost", False))
    narrative = result.get("player_view", "") or ""
    if narrative:
        entry["last_narrative"] = narrative


def _run_flags_from_entry(entry: Dict[str, Any]) -> Dict[str, bool]:
    return {
        "has_ended": bool(entry.get("run_ended", False)),
        "has_won": bool(entry.get("run_won", False)),
        "has_lost": bool(entry.get("run_lost", False)),
    }


_response_parser = ResponseParser()


def _routing_debug_fields(result: Dict[str, Any] | None) -> Dict[str, Any]:
    """escalated/model/router_ms for the debug log; all null when the turn was not routed."""
    route = (result or {}).get("tick_route")
    if route not in ("simple", "escalated"):
        return {"escalated": None, "model": None, "router_ms": None}
    model = result.get("tick_model") or None
    return {
        "escalated": route == "escalated",
        "model": str(model) if model else None,
        "router_ms": result.get("router_ms"),
    }


def _append_llm_turn_log(
    entry: Dict[str, Any],
    *,
    command: str,
    kind: str,
    simulator_response: str,
    latency_ms: float | None = None,
    result: Dict[str, Any] | None = None,
) -> None:
    """Record inner <response> body for the thin-client debug viewer."""
    log: list = entry.setdefault("llm_turn_log", [])
    log.append(
        {
            "index": len(log),
            "turn_number": int(entry.get("turn", 0)),
            "command": command,
            "kind": kind,
            "response_body": _response_parser.extract_response_body(simulator_response or ""),
            "latency_ms": latency_ms,
            **_routing_debug_fields(result),
        }
    )


def _append_arrival_log(entry: Dict[str, Any], result: Dict[str, Any] | None) -> None:
    """Log a level transition's arrival call (kind "arrival") right after its turn."""
    arrival = (result or {}).get("arrival")
    if not arrival:
        return
    command = f"(arrival in {arrival.get('level', '')}, {arrival.get('attempts', 1)} attempt(s))"
    if not arrival.get("ok"):
        command += f" FAILED, room loaded as-is, player may be unplaced: {arrival.get('error', '')}"
    log: list = entry.setdefault("llm_turn_log", [])
    log.append(
        {
            "index": len(log),
            "turn_number": int(entry.get("turn", 0)),
            "command": command,
            "kind": "arrival",
            "response_body": _response_parser.extract_response_body(arrival.get("response") or ""),
            "latency_ms": arrival.get("latency_ms"),
            "escalated": None,
            "model": arrival.get("model"),
            "router_ms": None,
        }
    )


async def _adopt_sprite_descriptions(orchestrator: TurnOrchestrator) -> None:
    """Rewrite sprite_description to the sentence of the cached image, when one is reused.

    Jev is awaited here, before Imagine. A turn still returns without waiting
    for a new image to finish.
    """
    try:
        from core.sprites.sprite_manager import get_sprite_manager

        mgr = get_sprite_manager()
        objects = orchestrator.session.current_objects or {}
        # A designer-picked sprite keeps its own description (see core/sprites/preview.py).
        pinned = sprite_preview.pinned_names(objects)
        await mgr.adopt_cached_descriptions({k: v for k, v in objects.items() if k not in pinned})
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
    return build_render_state(
        session_id=session_id,
        turn_number=entry["turn"],
        session_data=orchestrator.session.get_render_data(),
        narrative=entry.get("last_narrative", "") or "",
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
        "llm_turn_log": [],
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
    # Best-effort: do we currently have (or can we create) a real LLM client?
    has_real_llm = False
    if _sessions:
        has_real_llm = any(
            getattr(entry.get("orchestrator"), "llm_client", None) is not None
            for entry in _sessions.values()
        )
    else:
        has_real_llm = _create_llm_client() is not None

    metrics_snap: Dict[str, Any] = {}
    try:
        if get_metrics is not None:
            metrics_snap = get_metrics().snapshot()
    except Exception:
        pass

    # Report where persistent artifacts (logs, sprites cache, metrics) actually live.
    # This is the runtime truth after PERSISTENT_DATA_DIR is applied.
    storage_info: Dict[str, Any] = {}
    try:
        storage_info = {
            "persistent_dir": str(_path_config.PERSISTENT_DIR),
            "llm_logs_dir": str(_path_config.LLM_LOGS_DIR),
            "sprite_cache_dir": str(_path_config.SPRITE_CACHE_DIR),
            "obs_dir": str(_path_config.OBS_DIR),
            "using_persistent_disk": _path_config.PERSISTENT_DIR != _path_config.PYTHON_ROOT,
        }
    except Exception as e:
        storage_info = {"error": str(e)}

    return JSONResponse(
        content={
            "status": "healthy",
            "service": "prompt-warrior-core",
            "version": "0.4-robust",
            "active_sessions": len(_sessions),
            "llm_available": has_real_llm,
            "session_ttl_seconds": _get_session_ttl(),
            "metrics": metrics_snap.get("counters", {}),
            "cors": {
                "allowed_origins": _ALLOWED_ORIGINS_PARSED,
                "raw_env_value": _ALLOWED_ORIGINS_RAW,
                "middleware_active": bool(_ALLOWED_ORIGINS_PARSED),
            },
            "storage": storage_info,
            "note": "For production: set ALLOWED_ORIGINS (to your Godot client's browser origin) + DISABLE_API_DOCS=true in the Render dashboard. Use PERSISTENT_DATA_DIR pointing at your disk mount (e.g. /data) so llm_logs + sprite cache survive deploys.",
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


@app.post("/sessions", response_model=SessionCreateResponse)
async def create_session(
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
    _get_or_create_session(sid)  # eagerly create so /start works immediately
    await _persist_session(sid)
    return SessionCreateResponse(session_id=sid)


@app.post("/sessions/{session_id}/start", response_model=RenderState)
async def start_session(
    session_id: str,
    use_mock: bool = False,
    starting_level: str | None = None,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> RenderState:
    """Start a fresh run on the requested or configured starting level."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    entry = _get_or_create_session(session_id)
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    _reset_run_flags(entry)
    entry["llm_turn_log"] = []
    entry["chain_pending"] = ""
    entry["chain_tick"] = 0
    _cancel_speculation(session_id)
    _forget_background_chain(session_id)

    chosen_level = (starting_level or DEFAULT_STARTING_LEVEL or "01_treasure_dungeon").strip()
    if not orchestrator.session._resolve_level_template(chosen_level):
        raise HTTPException(status_code=400, detail=f"Unknown starting level: {chosen_level}")

    result = await orchestrator.start_run(
        use_mock=use_mock,
        starting_level=chosen_level,
    )

    entry["turn"] = 1
    _apply_run_result(entry, result)
    _append_llm_turn_log(
        entry,
        command="(start)",
        kind="start",
        simulator_response=result.get("simulator_response", ""),
        latency_ms=result.get("game_llm_latency_ms"),
        result=result,
    )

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
    return state


@app.post("/sessions/{session_id}/close")
async def close_session(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> dict:
    """The player left the run (main menu, quit): forget it in memory and on disk."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")
    closed = _sessions.pop(session_id, None) is not None
    _cancel_speculation(session_id)
    _forget_background_chain(session_id)
    _narration_feeds.pop(session_id, None)
    _turn_locks.pop(session_id, None)
    await asyncio.to_thread(_session_store.delete, session_id)
    return {"closed": closed}


@app.post("/sessions/{session_id}/command", response_model=RenderState)
async def send_command(
    session_id: str,
    body: CommandRequest,
    use_mock: bool = False,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> RenderState:
    """Send a normal player command. This is the main game loop entry point."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id. Create one first.")

    async with _turn_lock(session_id):
        entry = _find_session(session_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Unknown session_id. Create one first.")
        if body.request_id and entry.get("last_request_id") == body.request_id:
            # A retry of a turn that already finished (e.g. its connection dropped in a deploy).
            cached = entry.get("last_request_state")
            if cached:
                return RenderState(**cached)
        state = await _play_command(session_id, entry, body, use_mock)
        if body.request_id:
            entry["last_request_id"] = body.request_id
            entry["last_request_state"] = state.model_dump()
        return state


async def _play_command(
    session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool
) -> RenderState:
    """A command from the client. It takes the chain back from the server's background play:
    ticks the server played meanwhile come back in missed_ticks (a continue_chain with such
    ticks plays nothing new; it only hands them over)."""
    _disarm_chain_watch(session_id)
    _chain_hold.pop(session_id, None)
    if body.background_chain:
        _chain_clients.add(session_id)
    else:
        _chain_clients.discard(session_id)
    missed = _chain_missed.pop(session_id, [])
    if missed and body.continue_chain and not entry.get("run_ended"):
        state = missed.pop()
        if not entry.get("chain_pending"):  # stopped after that tick was played
            state.pending_actions = ""
        state.missed_ticks = [m.model_dump(exclude={"missed_ticks"}) for m in missed]
        _arm_chain_watch(session_id, state, use_mock)  # still pending: the client may leave again
        return state
    state = await _play_tick(session_id, entry, body, use_mock)
    state.missed_ticks = [m.model_dump(exclude={"missed_ticks"}) for m in missed]
    return state


async def _play_tick(
    session_id: str, entry: Dict[str, Any], body: CommandRequest, use_mock: bool,
    log_kind: str = "tick",
) -> RenderState:
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    if entry.get("run_ended"):
        await _adopt_sprite_descriptions(orchestrator)
        return _ended_render_state(entry, session_id, orchestrator)

    # Important: the thin client only sends normal game commands here.
    # Meta commands (snapshot, load, status, etc.) are intentionally unavailable.
    chain = tick_chain_enabled()
    command = body.command
    tick = 1
    if body.continue_chain:
        pending = entry.get("chain_pending", "") if chain else ""
        if not pending:
            # Nothing queued (chain finished, replaced, or mode off): no turn is played.
            return _idle_render_state(entry, session_id, orchestrator)
        command = pending
        tick = int(entry.get("chain_tick", 0)) + 1
    entry["chain_pending"] = ""
    entry["chain_tick"] = 0

    spec = _speculations.pop(session_id, None)
    feed = _open_feed(session_id, body.request_id)
    orchestrator.arrival_client = _get_arrival_client()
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
                    orchestrator.session.backup_for_recompute(command)
                    result = await orchestrator.apply_turn(command, call, on_narration=feed.publish)
            else:
                spec.cancel()  # the player typed something else (or the world changed)
        if result is None:
            result = await orchestrator.process_command(
                command,
                use_mock=use_mock,
                chain=chain,
                tick_router=None if (use_mock or not chain) else _get_tick_router(),
                on_narration=feed.publish,
                log_kind=log_kind,
            )
    finally:
        feed.finish()

    if result.get("safety_rejected"):
        session_data = orchestrator.session.get_render_data()
        return build_render_state(
            session_id=session_id,
            turn_number=entry["turn"],
            session_data=session_data,
            narrative=result.get("player_view", "") or "",
            narrative_tone="safety",
            has_ended=False,
            has_won=False,
            has_lost=False,
        )

    entry["turn"] += 1
    _apply_run_result(entry, result)
    _append_llm_turn_log(
        entry,
        command=command,
        kind="turn",
        simulator_response=result.get("simulator_response", ""),
        latency_ms=result.get("game_llm_latency_ms"),
        result=result,
    )
    _append_arrival_log(entry, result)
    try:
        if get_metrics is not None:
            get_metrics().inc("turns_processed_total", 1)
    except Exception:
        pass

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
    if chain:
        next_actions = (result.get("next_actions") or "").strip()
        if next_actions and tick < tick_max_ticks() and not flags["has_ended"]:
            entry["chain_pending"] = next_actions
            entry["chain_tick"] = tick
            state.pending_actions = next_actions
            state.chain_tick = tick
            state.reaction_window_ms = tick_reaction_window_ms()
            # No speculation after a level transition: the arrival just changed the room.
            if not use_mock and tick_speculation_enabled() and not result.get("new_level"):
                _start_speculation(session_id, orchestrator, next_actions)
    hold = _chain_hold.get(session_id)
    if hold == "stop":  # stopped while this tick was in flight: the tick stands, the rest is dropped
        entry["chain_pending"] = ""
        entry["chain_tick"] = 0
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


def _cancel_speculation(session_id: str) -> None:
    spec = _speculations.pop(session_id, None)
    if spec is not None:
        spec.cancel()


def _start_speculation(session_id: str, orchestrator: TurnOrchestrator, command: str) -> None:
    router = _get_tick_router()
    if router is None:
        return
    _cancel_speculation(session_id)
    spec = _Speculation(command, orchestrator.state_fingerprint())
    spec.task = asyncio.create_task(
        orchestrator.compute_turn(command, chain=True, tick_router=router,
                                 on_narration=spec.on_narration, log_kind="speculation")
    )
    # A discarded speculation's error must not surface as "exception never retrieved".
    spec.task.add_done_callback(lambda t: t.cancelled() or t.exception())
    _speculations[session_id] = spec


# ----------------------------------------------------------------------------
# Background chain play (runtime only, never persisted)
#
# A hidden browser tab pauses the game client, so it stops asking for the next tick. After every
# tick that leaves actions pending, the server therefore arms a watch: if the client has not
# asked for the next tick by the time its reaction window (plus reading time and a little
# slack) is over, the server plays it itself, tick after tick, with the same logic as a client
# request (speculation, arrival, TICK_CHAIN_MAX). Each such tick's state is kept in order in
# _chain_missed and handed over with the client's next command (see _play_command).
# Any client command takes the chain back (the watch is dropped). Pause / stop (POST
# /sessions/{id}/chain) stop the watch too; a tick already in flight still finishes and is kept.
# ----------------------------------------------------------------------------

CHAIN_WATCH_SLACK_MS = 2000  # network and timer jitter on top of the client's own window
_CLIENT_READ_MS_PER_CHAR = 15  # same allowance as thin_godot/scripts/chain_timing.gd
_CLIENT_READ_MAX_MS = 3000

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
    window = state.reaction_window_ms
    if window > 0:
        window += min(len(state.narrative or "") * _CLIENT_READ_MS_PER_CHAR, _CLIENT_READ_MAX_MS)
    return (window + CHAIN_WATCH_SLACK_MS) / 1000.0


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
            watch.playing = True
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
    return build_render_state(
        session_id=session_id,
        turn_number=entry["turn"],
        session_data=orchestrator.session.get_render_data(),
        narrative=entry.get("last_narrative", "") or "",
        **flags,
    )


_tick_router = None
_tick_router_failed = False


def _get_tick_router():
    """Shared Haiku/Muse tick router (built once). None without OPEN_ROUTER_API_KEY."""
    global _tick_router, _tick_router_failed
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

    if entry.get("run_ended"):
        await _adopt_sprite_descriptions(orchestrator)
        return _ended_render_state(entry, session_id, orchestrator)

    orchestrator.arrival_client = _get_arrival_client()
    result = await orchestrator.recompute_last_turn()

    if "error" in result and not result.get("safety_rejected"):
        raise HTTPException(status_code=400, detail=result["error"])

    if result.get("safety_rejected"):
        session_data = orchestrator.session.get_render_data()
        return build_render_state(
            session_id=session_id,
            turn_number=entry["turn"],
            session_data=session_data,
            narrative=result.get("player_view", "") or "",
            narrative_tone="safety",
            has_ended=False,
            has_won=False,
            has_lost=False,
        )

    entry["turn"] += 1  # recompute still advances the visible turn for the client
    _apply_run_result(entry, result)
    _append_llm_turn_log(
        entry,
        command=orchestrator.session.last_player_input or "(recompute)",
        kind="recompute",
        simulator_response=result.get("simulator_response", ""),
        latency_ms=result.get("game_llm_latency_ms"),
        result=result,
    )
    _append_arrival_log(entry, result)
    try:
        if get_metrics is not None:
            get_metrics().inc("turns_processed_total", 1)
    except Exception:
        pass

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
    return state


@app.get("/sessions/{session_id}/state", response_model=RenderState)
async def get_state(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> RenderState:
    """Get the current render state without advancing the game (polling / reconnect)."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    await _adopt_sprite_descriptions(orchestrator)
    session_data = orchestrator.session.get_render_data()

    # For a pure GET we have no fresh narrative; the last one is in the orchestrator.
    # The thin client normally drives via /command, so this is mostly for recovery.
    narrative = getattr(orchestrator, "_last_response_text", "")
    # Best effort: extract clean player view if we have the parser available
    try:
        from core.parser import ResponseParser
        parser = ResponseParser()
        sections = parser.parse_response_sections(narrative)
        if "player_view" in sections:
            narrative = sections["player_view"]
    except Exception:
        pass

    flags = _run_flags_from_entry(entry)
    if not narrative and entry.get("last_narrative"):
        narrative = entry["last_narrative"]

    state = build_render_state(
        session_id=session_id,
        turn_number=entry["turn"],
        session_data=session_data,
        narrative=narrative,
        has_ended=flags["has_ended"],
        has_won=flags["has_won"],
        has_lost=flags["has_lost"],
    )
    return state


@app.get("/sessions/{session_id}/debug/llm-turns", response_model=LlmTurnLogResponse)
async def get_debug_llm_turns(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LlmTurnLogResponse:
    """Return per-turn inner simulator response bodies for the thin-client debug viewer."""
    provided = x_game_token or x_game_token_header
    if GAME_CLIENT_TOKEN and provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    entry["last_activity"] = time.time()

    turns = [
        LlmTurnEntry(**item)
        for item in entry.get("llm_turn_log", [])
        if isinstance(item, dict)
    ]
    return LlmTurnLogResponse(session_id=session_id, turns=turns)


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


def _require_sensitive_token(
    x_game_token: str | None,
    x_game_token_header: str | None,
) -> None:
    """Logs and rule-findings. Always closed unless the token matches.

    An unset GAME_CLIENT_TOKEN does not leave these routes open: they carry
    prompts, model replies, and game state.
    """
    provided = (x_game_token or x_game_token_header or "").strip()
    if not GAME_CLIENT_TOKEN or provided != GAME_CLIENT_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid client token")


@app.get("/sessions/{session_id}/level-snapshot", response_model=LevelSnapshotResponse)
async def get_level_snapshot(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LevelSnapshotResponse:
    """Return live session grid/objects/behaviors for the level editor."""
    _require_game_token(x_game_token, x_game_token_header)

    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")

    entry = _sessions[session_id]
    orchestrator: TurnOrchestrator = entry["orchestrator"]
    entry["last_activity"] = time.time()

    snap = orchestrator.session.get_level_editor_snapshot()
    return LevelSnapshotResponse(**snap)


@app.get("/sessions/{session_id}/level/rule-findings", response_model=RuleFindingsResponse)
async def get_rule_findings(
    session_id: str,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> RuleFindingsResponse:
    """Latest compile-time semantic notes. Empty until a background run finishes."""
    _require_sensitive_token(x_game_token, x_game_token_header)
    if _find_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Unknown session_id")
    entry = _sessions[session_id]
    entry["last_activity"] = time.time()
    from .prompt_as_code.llm_check import latest_findings

    name = entry["orchestrator"].session.current_level_name or ""
    return RuleFindingsResponse(
        level_name=name,
        findings=[
            RuleFindingResponse(
                rule=item.rule,
                concept=item.concept,
                invariant=item.invariant,
                sentence=item.sentence,
                explanation=item.explanation,
                severity=item.severity,
            )
            for item in latest_findings(name)
        ],
    )


@app.get("/sessions/{session_id}/logs")
async def get_session_logs(
    session_id: str,
    limit: int = 200,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> dict:
    """Turn and tick JSONL for one session. Requires the client token."""
    _require_sensitive_token(x_game_token, x_game_token_header)
    from .prompt_as_code.log import read_jsonl, session_log_path

    return {
        "session_id": session_id,
        "records": read_jsonl(session_log_path(session_id), limit=min(limit, 500)),
    }


@app.get("/prompt-as-code/compile-logs")
async def get_compile_logs(
    limit: int = 200,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> dict:
    """Checker findings and LLM analysis events. Requires the client token."""
    _require_sensitive_token(x_game_token, x_game_token_header)
    from .prompt_as_code.log import compile_log_path, read_jsonl

    return {"records": read_jsonl(compile_log_path(), limit=min(limit, 500))}


def _log_checker(session_id: str, level_name: str, findings: list) -> None:
    from .prompt_as_code.log import log_compile

    log_compile(
        "checker",
        session_id=session_id,
        level=level_name,
        findings=findings,
    )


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


@app.get("/levels/catalog", response_model=LevelCatalogResponse)
async def get_levels_catalog(
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> LevelCatalogResponse:
    """List disk levels and entrypoint flags for the play picker."""
    _require_game_token(x_game_token, x_game_token_header)
    repo = _get_repo()
    entries = [LevelCatalogEntry(**item) for item in repo.list_catalog()]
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
    overlay = orchestrator.session.get_registered_levels()
    from .prompt_as_code.check import finding_records

    checker = [
        {"level_name": name, "findings": finding_records(overlay[name])}
        for name in registered
        if name in overlay
    ]
    for item in checker:
        _log_checker(session_id, item["level_name"], item["findings"])
    return LevelSyncResponse(registered=registered, failed=failed, checker=checker)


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
    from .prompt_as_code.check import finding_records

    notes = finding_records(record)
    _log_checker(session_id, name, notes)
    return LevelRegisterResponse(ok=True, level_name=name, checker=notes)


@app.post("/sessions/{session_id}/level/apply")
async def apply_level(
    session_id: str,
    body: LevelApplyRequest,
    x_game_token: str | None = None,
    x_game_token_header: str | None = Header(default=None, alias="X-Game-Token"),
) -> dict:
    """Apply a full edited level.

    This endpoint **always** performs full validation:
    - Structural checks on grid/objects/level_name
    - Behaviors structural validation
    - Celeris content moderation on behaviors

    Only if everything passes do we mutate the live session.
    This centralizes moderation and prevents double execution on the Save path.
    """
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

    # All checks passed — apply. Checker notes are reported; they do not reject the save.
    record = level_record(body, normalized_behaviors)
    orchestrator.session.apply_level_data(record)

    # Editor apply replaces the live level — show its intro as the player-facing narrative.
    entry["last_narrative"] = body.InitialMessage or ""
    orchestrator._last_response_text = ""

    from .prompt_as_code.check import finding_records

    notes = finding_records(record)
    level_name = orchestrator.session.current_level_name or ""
    _log_checker(session_id, level_name, notes)
    return {"ok": True, "level_name": level_name, "checker": notes}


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
    )


class SpritePreviewRequest(BaseModel):
    object_name: str = Field(min_length=1, max_length=64)
    sprite_description: str = Field(min_length=1, max_length=sprite_preview.MAX_DESCRIPTION_CHARS)
    regenerate: bool = False
    sprite_id: str = Field(default="", max_length=64)
    # True for the editor's large view: return the existing 256 px sprite, never draw (404 if none).
    existing_only: bool = False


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

    try:
        result = await sprite_preview.preview_sprite(
            mgr=_sprite_manager_or_none(),
            object_name=body.object_name,
            description=body.sprite_description,
            regenerate=body.regenerate,
            current_sprite_id=body.sprite_id,
            quota=quota,
            existing_only=body.existing_only and not body.regenerate,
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

    # The designer picked this sprite in the editor and its description still matches.
    pick = sprite_preview.pick_paths_for(obj_data)
    if pick is not None:
        return Response(content=(pick[0] if size <= 64 else pick[1]).read_bytes(), media_type="image/png")

    try:
        mgr = get_sprite_manager()
        await mgr.adopt_cached_descriptions({object_name: obj_data})
        if isinstance(obj_data, dict):
            desc = obj_data.get("sprite_description", "") or desc
        else:
            desc = getattr(obj_data, "sprite_description", "") or desc
        start = time.time()
        png_bytes = await mgr.get_bytes(object_name, str(desc), size=size)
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
