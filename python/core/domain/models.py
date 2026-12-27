"""
Core domain models for Prompt Warrior (v2 - Objects + Grid architecture).

Using Pydantic for validation and clean data representation.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class GameObject(BaseModel):
    """Represents one object in the game world (v2 format)."""

    z_index: int = 0
    in_grid: bool = True
    state: str = ""
    sprite_description: str = ""
    # Draw the sprite over the whole cell (cropped to its art, aspect ignored): floors, walls, overlays.
    fill_cell: bool = False

    model_config = {"extra": "allow"}  # Allow additional fields if needed later


class GameGrid(BaseModel):
    """10x10 grid of object name stacks (e.g. "Floor;PlayerBody")."""

    cells: list[list[str]] = Field(default_factory=lambda: [["" for _ in range(10)] for _ in range(10)])

    @classmethod
    def from_list(cls, data: list[list[str]]) -> GameGrid:
        if len(data) != 10 or any(len(row) != 10 for row in data):
            raise ValueError("GameGrid must be exactly 10x10")
        return cls(cells=data)

    def to_list(self) -> list[list[str]]:
        return self.cells


class LevelData(BaseModel):
    """Runtime state for a single level."""

    name: str
    objects: dict[str, GameObject] = Field(default_factory=dict)
    grid: GameGrid = Field(default_factory=GameGrid)
    behaviors: dict[str, str] = Field(default_factory=dict)
    initial_message: str = ""

    # Runtime / carried state
    states: dict[str, Any] = Field(default_factory=dict)


class EndingStatus(BaseModel):
    has_ended: bool = False
    has_won: bool = False
    has_lost: bool = False
    new_level: str = ""
    persistency_keys: list[str] = Field(default_factory=list)
    message_to_new_level: str = ""
    # Empty-room event wakes may set Continue so the reaction can take another tick.
    continue_: bool = Field(default=False, alias="Continue")

    model_config = {"populate_by_name": True}


class TurnResult(BaseModel):
    """Result of processing one player turn."""

    player_view: str = ""
    current_objects: dict[str, GameObject] = Field(default_factory=dict)
    current_grid: GameGrid
    has_ended: bool = False
    has_won: bool = False
    has_lost: bool = False
    new_level: str = ""
    persistency_keys: list[str] = Field(default_factory=list)
    message_to_new_level: str = ""
    raw_reasoning: str = ""


class RenderState(BaseModel):
    """Data sent to the thin Godot frontend."""

    session_id: str
    turn_number: int = 0

    grid: list[list[str]]
    objects: dict[str, dict[str, Any]]  # Serialized GameObject data
    narrative: str
    inventory: list[str] = Field(default_factory=list)
    sprite_urls: dict[str, str] = Field(default_factory=dict)

    has_ended: bool = False
    has_won: bool = False
    has_lost: bool = False
    new_level: str = ""
    thinking: bool = False
    error: str | None = None
