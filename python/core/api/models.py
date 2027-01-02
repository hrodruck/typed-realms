"""Pydantic models for the Phase 3 Thin Godot / public API contract.

These define the stable surface exposed to the thin client.
No internal engine details leak through here.
"""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


MAX_COMMAND_CHARS = 4000


class CommandRequest(BaseModel):
    """Request body for sending a player command."""
    command: str = Field(..., min_length=1, max_length=MAX_COMMAND_CHARS, description="Player action text")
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


class StepRequest(BaseModel):
    """Structured one-tile instant step for Timeline primitives mode."""
    direction: Any = Field(..., description="One-tile step direction: [dr, dc] or 'n'/'s'/'e'/'w'/'ne'/'nw'/'se'/'sw'")


class SessionCreateRequest(BaseModel):
    """Optional anonymous playtest tags attached to a new session."""
    source: Optional[str] = None
    participant: Optional[str] = None
    cohort: Optional[str] = None
    consent: Optional[bool] = None
    brief: Optional[str] = None
    player_token: Optional[str] = None
    resume_code: Optional[str] = None
    language: Optional[str] = None
    display_name: Optional[str] = None
    world: Optional[str] = None
    viewport_width: Optional[Any] = None
    viewport_height: Optional[Any] = None
    screen_width: Optional[Any] = None
    screen_height: Optional[Any] = None
    device_pixel_ratio: Optional[Any] = None


class SessionStartRequest(BaseModel):
    """Optional identity sent when starting or resuming a run."""
    player_token: Optional[str] = None
    resume_code: Optional[str] = None
    language: Optional[str] = None
    display_name: Optional[str] = None
    name: Optional[str] = None
    world: Optional[str] = None
    viewport_width: Optional[Any] = None
    viewport_height: Optional[Any] = None
    screen_width: Optional[Any] = None
    screen_height: Optional[Any] = None
    device_pixel_ratio: Optional[Any] = None


class LanguageUpdateRequest(BaseModel):
    language: str = Field(default="English", max_length=64)


class SessionCreateResponse(BaseModel):
    """Response when creating a new game session."""
    session_id: str
    message: str = "Session created. Call /start next."
    # The host's member id (send it as X-Member-Id); see core.api.multiplayer.
    member_id: str = ""
    player_token: str = ""
    resume_code: str = ""
    language: str = "English"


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
    # "high", "normal", or "ambient" (structured salience tag passed through to the client).
    narrative_salience: str = "normal"
    # Latest single ambient background line (replaces previous ambient line instead of piling up).
    ambient_narrative: str = ""
    # True when the active room runs Timeline primitives mode (enables instant arrow-key stepping).
    primitives_mode: bool = False
    # Recent step animations for the client to tween: [{actor, from, to, animation, duration_s}].
    step_animations: list[dict[str, Any]] = Field(default_factory=list)
    # Cooldown in ms after an instant arrow step (0 when idle or not stepping).
    step_cooldown_ms: int = 0
    # True when an instant arrow step was blocked.
    step_blocked: bool = False
    # Lockstep mode fields: world-time countdown to next scheduled call and freeze indicator.
    lockstep_mode: bool = False
    lockstep_phase: str = ""
    next_call_in_s: float = 0.0
    world_frozen: bool = False
    queued_step: Optional[Dict[str, Any]] = None
    # Explicit result of the latest arrow step for this player: applied | buffered | queued | rejected.
    step_seq: int = 0
    step_result: str = ""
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
    # The realm's clock does not wait for the player (LiveClock realms): typing does not hold
    # the chain and there is no pause; the client keeps asking for ticks after each window.
    live_clock: bool = False
    # True only in realms that allow Recompute ("Recompute": true): the client hides the button otherwise.
    recompute_enabled: bool = False
    # Ticks the server played in the background while the client was away (hidden tab), oldest
    # first; the state itself is the newest. Earlier states only, each as a plain RenderState dict.
    missed_ticks: list[dict[str, Any]] = Field(default_factory=list)
    # This player's own model calls for the turn (prompt, reply, model, timings), for the
    # client's debug panel. Empty when PLAYER_DEBUG=off.
    debug: list[dict[str, Any]] = Field(default_factory=list)

    # Internal/debug only — thin client should ignore these for display
    level_name: Optional[str] = None
    # Bumped on every played tick and every scene edit / on every scene edit (live or replace).
    world_version: int = 0
    edit_version: int = 0
    # Multiplayer (core.api.multiplayer). members: [{name, body, host}]; pending: names with a
    # command waiting for the next tick; you: the requesting member; queued: this command waits
    # for the other players (waiting_for); last_edit: {by, summary, edit_version}.
    multiplayer: bool = False
    members: List[Dict[str, Any]] = Field(default_factory=list)
    pending: List[str] = Field(default_factory=list)
    you: Optional[Dict[str, Any]] = None
    # This seat's nine hotkey slots (server-side, per session; see core.api.hotkeys).
    hotkeys: List[str] = Field(default_factory=list)
    queued: bool = False
    waiting_for: List[str] = Field(default_factory=list)
    last_edit: Optional[Dict[str, Any]] = None
    # Multiplayer shared clock: when the server plays the next tick (epoch ms, 0 = none armed) and
    # the server's time when this state was made, so every client counts down to the same moment.
    tick_deadline_ms: int = 0
    server_time_ms: int = 0
    # Playing together: this player's own line of the model's Next Actions (the command box hint).
    suggestion: str = ""
    # Timeline: player commands shown until their first scheduled action plays.
    queued_commands: List[str] = Field(default_factory=list)
    render_state_version: str = "0.9-phase3"
    # Player-facing language and identity (canonical objects stay English).
    language: str = "English"
    player_token: str = ""
    resume_code: str = ""
    sprite_view: Dict[str, Any] = Field(default_factory=dict)
    persistent_world: str = ""
    persistent_world_shared: bool = True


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
    # Live-clock realms (see engine.tick_chain). Only present when the realm sets them.
    LiveClock: Optional[bool] = None
    MaxTicks: Optional[int] = None
    Recompute: Optional[bool] = None
    # Per-visit layout (see core.levels.layout).
    EachVisit: Optional[Dict[str, Any]] = None
    # Art direction for sprites generated in this scene. Not part of the sprite cache key.
    SpriteStyle: Optional[str] = None
    # Hotkey-slot override (see core.api.hotkeys).
    StarterChants: Optional[Dict[str, Any]] = None
    Hotkeys: Optional[List[str]] = None
    # Per-scene simulator and arrival-model overrides (see core.llm.scene_config).
    LLM: Optional[Dict[str, Any]] = None
    TickArrival: Optional[Dict[str, Any]] = None
    # Per-scene speculation override. Omit or null to use TICK_SPECULATE.
    TickSpeculate: Optional[Any] = None
    # Shared persistent world opt-in (see core.api.persistent_world).
    PersistentWorld: Optional[Dict[str, Any]] = None
    # Live edit: send base_id back with level/apply mode "live" (see core.api.live_edit).
    base_id: Optional[str] = None
    edit_version: Optional[int] = None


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
    # Live-clock and Recompute realm keys travel with the level, or an editor save would drop them.
    LiveClock: Optional[bool] = None
    MaxTicks: Optional[int] = None
    Recompute: Optional[bool] = None
    # Per-visit layout (see core.levels.layout).
    EachVisit: Optional[Dict[str, Any]] = None
    # Art direction for sprites generated in this scene. Not part of the sprite cache key.
    SpriteStyle: Optional[str] = None
    # Hotkey-slot override (see core.api.hotkeys).
    StarterChants: Optional[Dict[str, Any]] = None
    Hotkeys: Optional[List[str]] = None
    # Per-scene simulator and arrival-model overrides (see core.llm.scene_config).
    LLM: Optional[Dict[str, Any]] = None
    TickArrival: Optional[Dict[str, Any]] = None
    # Per-scene speculation override. Omit or null to use TICK_SPECULATE.
    TickSpeculate: Optional[Any] = None
    PersistentWorld: Optional[Dict[str, Any]] = None
    # "live": merge the edit into the running room (needs base_id from level-snapshot).
    # "replace": the old behavior, the edited level replaces the room.
    mode: Literal["replace", "live"] = "replace"
    base_id: str = Field(default="", max_length=64)
    edit_version: Optional[int] = None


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


class LevelSyncResponse(BaseModel):
    registered: List[str] = Field(default_factory=list)
    failed: List[str] = Field(default_factory=list)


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


class LevelValidateRequest(BaseModel):
    """Behaviors dict to validate (structural + content moderation)."""

    behaviors: Dict[str, str] = Field(default_factory=dict)


class LevelValidateResponse(BaseModel):
    """Behaviors passed structural and content checks."""

    approved: bool = True


class ErrorResponse(BaseModel):
    """Standard error shape."""
    error: str
    detail: Optional[str] = None
