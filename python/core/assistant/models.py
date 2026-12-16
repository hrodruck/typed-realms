"""Request and response shapes for POST /sessions/{session_id}/assistant."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .service import MAX_MESSAGE_CHARS


class AssistantHistoryItem(BaseModel):
    role: str = Field(default="user", max_length=16)
    text: str = Field(default="", max_length=4000)


class AssistantRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    level: Dict[str, Any]
    history: List[AssistantHistoryItem] = Field(default_factory=list, max_length=50)
    # The designer's library as it is now (name -> level), so edits to other levels start from the
    # latest versions. Overlays the session's synced library; optional for older clients.
    levels: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class AssistantLevelChange(BaseModel):
    level_name: str
    level: Dict[str, Any]
    before: Optional[Dict[str, Any]] = Field(default=None, description="The level the change started from; null when new.")
    patch: Dict[str, Any]
    summary: str = ""
    new: bool = False


class AssistantResponse(BaseModel):
    reply: str
    patch: Optional[Dict[str, Any]] = None
    level: Optional[Dict[str, Any]] = Field(
        default=None, description="The level with the patch applied and checked, when there is a patch."
    )
    summary: str = Field(default="", description="One-line description of the patch for the version list.")
    patch_error: str = ""
    retry_suggested: bool = Field(default=False, description="No usable change came back; asking again may work.")
    changes: List[AssistantLevelChange] = Field(
        default_factory=list,
        description="Every level the reply changes or creates (current level first); accept or discard together.",
    )
    dungeon: List[str] = Field(default_factory=list, description="Levels of the edited level's dungeon after the change.")
    dungeon_max_levels: int = 0
    warning: str = Field(default="", description="The reply named other or new levels but none came through.")
