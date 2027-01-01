"""API layer for the thin Godot frontend (and other HTTP clients).

This package contains:
- Pydantic models for the public contract (RenderState, etc.)
- Pure render adapter (build_render_state) — no logic added to engine classes
- Session management (in-memory, multi-session capable)
- FastAPI routers (mounted in core/main.py)

Design constraints for Phase 3:
- Zero game logic or LLM code leaks into Godot.
- Thin client gets only the public RenderState surface (no raw prompts, no meta commands).
- Existing GameSession and TurnOrchestrator remain unbloated.
"""

from .models import (
    RenderState,
    SessionCreateRequest,
    SessionCreateResponse,
    CommandRequest,
    StepRequest,
    ErrorResponse,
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
from .render_adapter import build_render_state, new_session_id

__all__ = [
    "RenderState",
    "SessionCreateRequest",
    "SessionCreateResponse",
    "CommandRequest",
    "StepRequest",
    "ErrorResponse",
    "BehaviorsResponse",
    "BehaviorsUpdateRequest",
    "BehaviorsRejectedResponse",
    "LevelSnapshotResponse",
    "LevelApplyRequest",
    "LevelValidateRequest",
    "LevelValidateResponse",
    "LevelCatalogResponse",
    "LevelCatalogEntry",
    "LevelSyncRequest",
    "LevelSyncResponse",
    "LevelRegisterResponse",
    "build_render_state",
    "new_session_id",
]
