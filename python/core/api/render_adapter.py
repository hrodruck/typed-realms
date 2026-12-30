"""Pure render adapter for the Thin Godot contract.

This module owns ALL shaping of the public RenderState dict.
It must never mutate engine state and must not add methods to
GameSession or TurnOrchestrator.

The adapter receives already-computed data from the route handlers
(the result of orchestrator.process_command / start_run, plus the
orchestrator itself for read-only access to last I/O when needed).

Phase 3 constraints (from user):
- Blank/white square placeholders only (no sprite logic).
- No level_name displayed in client.
- No raw LLM output or special commands exposed to the thin client.
"""

from __future__ import annotations

from typing import Any, Dict, Optional
import uuid

from .models import RenderState

# Late import to avoid circulars at startup; the manager is lightweight until first use.
try:
    from core.sprites.sprite_manager import get_sprite_manager
except Exception:  # pragma: no cover - manager not present in early bootstrap
    get_sprite_manager = None  # type: ignore

from core.sprites.preview import pick_paths_for


def build_render_state(
    *,
    session_id: str,
    turn_number: int,
    session_data: Dict[str, Any],           # result of session.get_render_data() or equivalent
    narrative: str = "",
    narrative_tone: str = "",
    has_ended: bool = False,
    has_won: bool = False,
    has_lost: bool = False,
    new_level: str = "",
    error: Optional[str] = None,
    thinking: bool = False,
) -> RenderState:
    """Build the public RenderState for the thin client.

    This is a pure function. All decisions about what the thin client
    is allowed to see live here (information hiding).

    The adapter is pure. Sprite URLs (when the manager is active) are added here
    so the thin client can render real assets while the engine stays clean.
    """
    grid = session_data.get("grid", []) or []
    objects = session_data.get("objects", {}) or {}

    # Phase 3: never leak raw prompt/response or internal fields.
    # narrative must already be the clean extracted player view.
    clean_narrative = narrative or ""

    # Inventory can be derived later from objects if needed; keep simple for now.
    inventory: list[str] = []

    # Sprite phase: if the manager is available, ensure assets for every object that
    # has a sprite_description and populate the urls (low-res for grid). High-res
    # sibling is populated the same way. Generation is non-blocking (background + on-demand).
    sprite_urls: dict[str, str] = {}
    sprite_high_urls: dict[str, str] = {}

    if get_sprite_manager is not None:
        from core.sprites.sprite_manager import (
            bind_sprite_session,
            bind_sprite_style,
            read_fill_cell,
            reset_sprite_session,
            reset_sprite_style,
        )

        mgr = get_sprite_manager()
        session_token = bind_sprite_session(session_id)
        style_token = bind_sprite_style(str(session_data.get("sprite_style") or ""))
        try:
            for obj_name, obj in (objects or {}).items():
                desc = obj.get("sprite_description", "") if isinstance(obj, dict) else getattr(obj, "sprite_description", "")
                if desc and str(desc).strip():
                    # A designer-picked sprite needs no generation (see core/sprites/preview.py).
                    if pick_paths_for(obj) is None:
                        mgr.ensure(obj_name, str(desc), fill_cell=read_fill_cell(obj))
                    # Future endpoints will be /sessions/{id}/sprites/{name}/64 and /256
                    # For now we emit the planned shape so the contract and client can evolve.
                    sprite_urls[obj_name] = f"/sessions/{session_id}/sprites/{obj_name}/64"
                    sprite_high_urls[obj_name] = f"/sessions/{session_id}/sprites/{obj_name}/256"
        finally:
            reset_sprite_style(style_token)
            reset_sprite_session(session_token)

    state = RenderState(
        session_id=session_id,
        turn_number=turn_number,
        grid=grid,
        objects=objects,
        narrative=clean_narrative,
        narrative_tone=narrative_tone or "",
        player_instructions=session_data.get("player_instructions", "") or "",
        inventory=inventory,
        sprite_urls=sprite_urls,
        sprite_high_urls=sprite_high_urls,  # additive — old clients ignore unknown fields
        has_ended=has_ended,
        has_won=has_won,
        has_lost=has_lost,
        new_level=new_level or "",
        thinking=thinking,
        error=error,
        recompute_enabled=bool(session_data.get("recompute_enabled", False)),
        level_name=session_data.get("level_name"),  # carried but client must not display it
        render_state_version="1.0-sprites",
    )
    return state


def new_session_id() -> str:
    """Generate a new session identifier."""
    return str(uuid.uuid4())
