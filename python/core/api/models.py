"""Pydantic models for the Phase 3 Thin Godot / public API contract.

These define the stable surface exposed to the thin client.
No internal engine details leak through here.
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class CommandRequest(BaseModel):
    """Request body for sending a player command."""
    command: str = Field(..., min_length=1, max_length=500, description="Player action text")
    request_id: str | None = Field(
        default=None,
        max_length=64,
        description="Client id for this turn. A retry with the same id returns the saved answer "
        "instead of playing the turn twice.",
    )
    continue_chain: bool = Field(
        default=False,
        description="Tick-chain mode: play the next tick of the pending chain (the server keeps "
        "its text; command is ignored). A normal command replaces the chain.",
    )
    background_chain: bool = Field(
        default=False,
        description="The client can take ticks the server played in the background (missed_ticks) "
        "and tells the server when the player pauses or stops. Only then does the server play a "
        "chain on by itself when the client stops asking.",
    )


class SessionCreateResponse(BaseModel):
    """Response when creating a new game session."""
    session_id: str
    message: str = "Session created. Call /start next."


class RenderState(BaseModel):
    """The main render contract returned to the thin Godot client.

    Phase 3 (initial cut) rules:
    - grid and objects come from the live engine.
    - narrative is the clean player-facing text only.
    - sprite_urls / sprite_high_urls are populated by the Python SpriteManager using real Grok Imagine.
    - The thin client composites the images using z_index from the objects dict.
    - level_name is carried for future/debug use but must not be displayed in the UI.
    """

    session_id: str
    turn_number: int = 0

    grid: List[List[str]] = Field(default_factory=list)
    objects: Dict[str, Any] = Field(default_factory=dict)

    narrative: str = ""
    # "safety" means the narrative is a guardrail apology and the world did not change.
    narrative_tone: str = ""
    player_instructions: str = ""
    inventory: List[str] = Field(default_factory=list)

    # Real sprites (populated by Python SpriteManager once the sub-phase is active).
    sprite_urls: Dict[str, str] = Field(default_factory=dict)
    sprite_high_urls: Dict[str, str] = Field(default_factory=dict)  # 256px variant for hover/preview

    has_ended: bool = False
    has_won: bool = False
    has_lost: bool = False
    new_level: str = ""

    thinking: bool = False
    error: Optional[str] = None

    # Tick-chain mode (TICK_CHAIN=on): actions still queued from the last command. When set,
    # the client waits reaction_window_ms and, unless the player is typing, sends
    # continue_chain. Empty means the chain is done (or the mode is off).
    pending_actions: str = ""
    chain_tick: int = 0
    reaction_window_ms: int = 0
    # Ticks the server played in the background while the client was away (hidden tab), oldest
    # first; the state itself is the newest. Earlier states only, each as a plain RenderState dict.
    missed_ticks: list[dict[str, Any]] = Field(default_factory=list)

    # Internal/debug only — thin client should ignore these for display
    level_name: Optional[str] = None
    render_state_version: str = "0.9-phase3"


class BehaviorsResponse(BaseModel):
    """Cheat-mode behaviors snapshot for the current session level."""

    level_name: str
    behaviors: Dict[str, str] = Field(default_factory=dict)
    initial_behaviors: Dict[str, str] = Field(default_factory=dict)


class BehaviorsUpdateRequest(BaseModel):
    """Full replacement behaviors dict from the cheat-mode editor."""

    behaviors: Dict[str, str] = Field(default_factory=dict)


class BehaviorsRejectedResponse(BaseModel):
    """Returned when xAI moderation rejects a proposed behaviors update."""

    error: str = "behaviors_rejected"
    detail: str


class LevelSnapshotResponse(BaseModel):
    """Live session level data for the level editor (read-only)."""

    level_name: str
    Behaviors: Dict[str, str] = Field(default_factory=dict)
    Objects: Dict[str, Any] = Field(default_factory=dict)
    Grid: List[List[str]] = Field(default_factory=list)
    InitialMessage: str = ""
    PlayerInstructions: str = ""
    Entrypoint: bool = False
    # Prompt-as-code program. Empty on levels that have no glossary.
    Glossary: Dict[str, Any] = Field(default_factory=dict)
    RuleContracts: Dict[str, Any] = Field(default_factory=dict)


class LevelApplyRequest(BaseModel):
    """Full level data (from Level Editor Save) to apply live to the session.

    All validation (structural + behaviors + moderation + size/character limits)
    is performed inside the apply endpoint.
    """

    level_name: str = Field(default="", max_length=64)
    Behaviors: Dict[str, str] = Field(default_factory=dict)
    Objects: Dict[str, Any] = Field(default_factory=dict)
    Grid: List[List[str]] = Field(default_factory=list)
    InitialMessage: str = Field(default="", max_length=2048)
    PlayerInstructions: str = Field(default="", max_length=2048)
    Entrypoint: bool = False
    # Kept on editor save. Levels without a program send empty objects.
    Glossary: Dict[str, Any] = Field(default_factory=dict)
    RuleContracts: Dict[str, Any] = Field(default_factory=dict)


class RuleFindingResponse(BaseModel):
    """One compile-time note from the semantic checker. Not part of the level file."""

    rule: str
    concept: str
    invariant: str
    sentence: str
    explanation: str
    severity: str


class RuleFindingsResponse(BaseModel):
    """Latest semantic findings for the session's current level.

    Kept off the level snapshot on purpose: the snapshot is saved back as the
    level, and these notes are not part of the program.
    """

    level_name: str = ""
    findings: List[RuleFindingResponse] = Field(default_factory=list)


class LevelCatalogEntry(BaseModel):
    """One level available for play or linking."""

    name: str
    entrypoint: bool = False
    source: str = "disk"


class LevelCatalogResponse(BaseModel):
    levels: List[LevelCatalogEntry] = Field(default_factory=list)


class LevelSyncRequest(BaseModel):
    """Bulk register client library levels into the session overlay."""

    levels: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class CheckerFindingResponse(BaseModel):
    """One deterministic checker note. Old clients ignore this extra field."""

    severity: str = ""
    where: str = ""
    message: str = ""


class LevelCheckerResponse(BaseModel):
    """Checker notes for one level saved in a bulk sync."""

    level_name: str = ""
    findings: List[CheckerFindingResponse] = Field(default_factory=list)


class LevelSyncResponse(BaseModel):
    registered: List[str] = Field(default_factory=list)
    failed: List[str] = Field(default_factory=list)
    checker: List[LevelCheckerResponse] = Field(default_factory=list)


class PlayFromStartRequest(BaseModel):
    """Find the dungeon start for "Play from start" in the editor.

    `levels` is the client library (name -> level; only Entrypoint and Behaviors are read), overlaid
    on the published levels. `last_entrypoint` is the last entrypoint the player chose.
    """

    level: str = Field(max_length=64)
    levels: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    last_entrypoint: str = Field(default="", max_length=64)


class PlayFromStartResponse(BaseModel):
    entrypoint: Optional[str] = None
    reason: str = "none"
    candidates: List[str] = Field(default_factory=list)
    entrypoints: List[str] = Field(default_factory=list)
    # No entry level, or several, in the dungeon of `level` (shown next to Play from start).
    warning: str = ""


class LevelRegisterResponse(BaseModel):
    ok: bool = True
    level_name: str = ""
    checker: List[CheckerFindingResponse] = Field(default_factory=list)


class LevelValidateRequest(BaseModel):
    """Behaviors dict to validate (structural + content moderation)."""

    behaviors: Dict[str, str] = Field(default_factory=dict)


class LevelValidateResponse(BaseModel):
    """Behaviors passed structural and content checks."""

    approved: bool = True


class LlmTurnEntry(BaseModel):
    """One simulator turn for the thin-client debug viewer."""

    index: int
    turn_number: int
    command: str
    kind: str
    response_body: str
    latency_ms: Optional[float] = None
    # Tick-chain routing: null on ordinary (non-chain) turns.
    escalated: Optional[bool] = None
    model: Optional[str] = None  # model that resolved the tick (router or solver id)
    router_ms: Optional[float] = None


class LlmTurnLogResponse(BaseModel):
    """Per-turn inner simulator responses (between <response> tags, tags omitted)."""

    session_id: str
    turns: List[LlmTurnEntry] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Standard error shape."""
    error: str
    detail: Optional[str] = None
