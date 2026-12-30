"""MCP server for Prompt Warrior level design (Streamable HTTP at /mcp on the core).

Designers bring their own AI assistant and key (BYOK): their assistant does the thinking, and
these tools give it the level format, the published levels, and the same checks the editor
uses. Nothing is saved on the server; designers keep level files on their own computer and
upload them in the editor. The content-safety check calls Celeris, so `validate_level` and
`apply_patch` count toward the shared daily quota.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from core.api.behaviors_moderation import ModerationUnavailableError, moderate_behaviors
from core.api.level_validation import LevelStructureError
from core.assistant.prompt import FORMAT_GUIDE, PATCH_GUIDE, level_exits
from core.assistant.quota import QUOTA_EXHAUSTED_MESSAGE, DailyQuota, QuotaExhaustedError
from core.levels import LevelRepository
from core.levels.dungeon import DUNGEON_MAX_LEVELS, check_dungeon_change
from core.levels.patch import (
    MAX_PATCH_OPS,
    LevelPatchError,
    LevelPatchRejectedError,
    apply_and_check_patch,
    player_left_grid,
    summarize_patch,
    validate_level_dict,
)

MAX_LEVEL_JSON_CHARS = 200_000
MAX_CALLER_LEVELS = 50

INSTRUCTIONS = (
    "Tools for designing Prompt Warrior levels (JSON rooms run by an LLM game engine). "
    "Start with level_format_guide, look at published levels with list_levels and read_level, "
    "then edit a level with apply_patch or check a whole level with validate_level. "
    "Nothing is saved on the server: keep the level file yourself and upload it in the game's "
    "level editor. validate_level and apply_patch run a content-safety check that counts toward "
    "a small shared daily quota, so check once you are happy with a change, not after every edit."
)

MCP_GUIDE_NOTES = f"""
MCP NOTES
- apply_patch(level, patch) applies the ops to a copy of your level, runs the editor's structural checks and the content-safety check, and returns the new level. Over MCP a patch may have up to {MAX_PATCH_OPS} ops.
- validate_level(level) runs the same checks on a whole level.
- Both count toward a shared daily quota. When it is used up they return the quota message; editing by hand still works.
- Levels are JSON objects with level_name, Grid, Objects, Behaviors, InitialMessage, PlayerInstructions and Entrypoint. Optional LLM and TickArrival blocks pick this scene's simulator and arrival models, and may set max_completion_tokens as a positive integer Cerebras output cap; omit them to use the server default. Optional TickSpeculate true or false overrides whether the next tick is computed during the reaction window.
- Dungeon rules: at most {DUNGEON_MAX_LEVELS} linked levels per dungeon and one entry level. Pass your other levels as `levels` ({{name: level}}) so they are counted. Patches cannot change Entrypoint; the designer sets it in the editor."""


def _quota_error() -> dict[str, Any]:
    return {"ok": False, "error": "quota_exhausted", "message": QUOTA_EXHAUSTED_MESSAGE}


def _too_large(level: Any) -> bool:
    try:
        return len(json.dumps(level, ensure_ascii=False)) > MAX_LEVEL_JSON_CHARS
    except (TypeError, ValueError):
        return True


_UNNAMED = "_your_level"


def _caller_levels(levels: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if isinstance(levels, dict):
        for name, data in list(levels.items())[:MAX_CALLER_LEVELS]:
            if isinstance(data, dict) and not _too_large(data):
                out[str(name).replace(".json", "").strip()] = data
    return out


def _dungeon_error(
    repo: LevelRepository, levels: Any, name: str, before: dict[str, Any] | None, after: dict[str, Any]
) -> dict[str, Any] | None:
    """The shared dungeon check (cap and one entry) over published levels plus the caller's levels."""
    known: dict[str, Any] = {n: repo.get_level(n) or {} for n in repo.list_levels()}
    known.update(_caller_levels(levels))
    old = dict(known)
    if before is not None:
        old[name] = before
    new = dict(known)
    new[name] = after
    problems = check_dungeon_change([name], old, new)
    return {"ok": False, "error": "dungeon", "message": " ".join(problems)} if problems else None


def _entrypoint_ops(patch: Any) -> bool:
    ops = patch.get("ops") if isinstance(patch, dict) else None
    return any(
        isinstance(op, dict) and op.get("op") == "set_field" and op.get("field") == "Entrypoint"
        for op in (ops if isinstance(ops, list) else [])
    )


def build_mcp_server(
    get_repo: Callable[[], LevelRepository],
    get_quota: Callable[[], DailyQuota],
) -> MCPServer:
    server = MCPServer(name="prompt-warrior-levels", instructions=INSTRUCTIONS, version="1.0")

    @server.tool()
    def level_format_guide() -> str:
        """The Prompt Warrior level format and patch format (the guide the in-editor assistant uses)."""
        return f"{FORMAT_GUIDE}\n\n{PATCH_GUIDE}\n{MCP_GUIDE_NOTES}"

    @server.tool()
    def list_levels(levels: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Summaries of the published levels, plus any levels you pass in ({name: level}).

        Each entry has name, source (published or yours), entrypoint, size, the levels its exits
        name, and its behavior and object names. Use read_level for a published level's full JSON.
        """
        repo = get_repo()
        published = {n: repo.get_level(n) or {} for n in repo.list_levels()}
        yours: dict[str, dict[str, Any]] = {}
        for name, data in list((levels or {}).items())[:MAX_CALLER_LEVELS]:
            if isinstance(data, dict) and not _too_large(data):
                yours[str(name)] = data
        known = sorted(set(published) | set(yours))
        out: list[dict[str, Any]] = []
        for source, group in (("published", published), ("yours", yours)):
            for name in sorted(group):
                level = group[name]
                grid = level.get("Grid") or []
                rows = len(grid) if isinstance(grid, list) else 0
                cols = max((len(r) for r in grid if isinstance(r, list)), default=0) if rows else 0
                behaviors = level.get("Behaviors") or {}
                objects = level.get("Objects") or {}
                out.append({
                    "name": name,
                    "source": source,
                    "entrypoint": bool(level.get("Entrypoint")),
                    "rows": rows,
                    "cols": cols,
                    "exits_to": [n for n in level_exits(level, known) if n != name],
                    "behaviors": list(behaviors) if isinstance(behaviors, dict) else [],
                    "objects": list(objects) if isinstance(objects, dict) else [],
                })
        return out

    @server.tool()
    def read_level(name: str) -> dict[str, Any]:
        """The full JSON of a published level, by name (see list_levels)."""
        level = get_repo().get_level(name)
        if not level:
            raise ToolError(f"No published level named {name!r}. Call list_levels for the names.")
        data = dict(level)
        data["level_name"] = name.replace(".json", "").strip()
        return data

    @server.tool()
    async def validate_level(
        level: dict[str, Any], levels: dict[str, dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Run the level editor's structural checks, the dungeon rules and the content-safety check.

        `levels` ({name: level}) are your other levels, counted with the published ones for the
        dungeon rules (at most 30 linked levels, one entry level). Returns {"ok": true} or
        {"ok": false, "error": kind, "message": why}. The safety check counts toward the shared quota.
        """
        if _too_large(level):
            return {"ok": False, "error": "too_large", "message": "Level is too large."}
        try:
            normalized = validate_level_dict(level)
        except LevelStructureError as e:
            return {"ok": False, "error": "structure", "message": str(e)}
        name = str(level.get("level_name") or "").replace(".json", "").strip() or _UNNAMED
        dungeon = _dungeon_error(get_repo(), levels, name, None, level)
        if dungeon:
            return dungeon
        quota = get_quota()
        try:
            quota.check()
        except QuotaExhaustedError:
            return _quota_error()
        try:
            result = await moderate_behaviors(normalized, on_usage=quota.record)
        except ModerationUnavailableError:
            return {"ok": False, "error": "safety_check_unavailable",
                    "message": "The content-safety check is unavailable right now. Try again later."}
        if not result.approved:
            return {"ok": False, "error": "rejected",
                    "message": result.reason or "Rejected by the content-safety check."}
        return {"ok": True}

    @server.tool()
    async def apply_patch(
        level: dict[str, Any], patch: dict[str, Any], levels: dict[str, dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Apply a patch ({"ops": [...]}, see level_format_guide) to a copy of your level and check it.

        `levels` ({name: level}) are your other levels, for the dungeon rules (at most 30 linked
        levels, one entry level). Patches cannot change Entrypoint. Returns {"ok": true, "level":
        patched level, "summary": one line} or {"ok": false, "error": kind, "message": why}. Nothing
        is saved on the server. The safety check counts toward the shared daily quota.
        """
        if _too_large(level) or _too_large(patch):
            return {"ok": False, "error": "too_large", "message": "Level or patch is too large."}
        if _entrypoint_ops(patch):
            return {"ok": False, "error": "patch",
                    "message": "Patches cannot change Entrypoint; the designer marks the entry level in the editor."}
        quota = get_quota()
        try:
            quota.check()
        except QuotaExhaustedError:
            return _quota_error()
        try:
            patched = await apply_and_check_patch(level, patch, on_usage=quota.record)
        except LevelPatchError as e:
            return {"ok": False, "error": "patch", "message": str(e)}
        except LevelStructureError as e:
            return {"ok": False, "error": "structure", "message": str(e)}
        except LevelPatchRejectedError as e:
            return {"ok": False, "error": "rejected", "message": str(e)}
        except ModerationUnavailableError:
            return {"ok": False, "error": "safety_check_unavailable",
                    "message": "The content-safety check is unavailable right now. Try again later."}
        if player_left_grid(level, patched):
            return {"ok": False, "error": "structure", "message": "PlayerBody must stay on the Grid exactly once."}
        name = str(level.get("level_name") or "").replace(".json", "").strip() or _UNNAMED
        dungeon = _dungeon_error(get_repo(), levels, name, level, patched)
        if dungeon:
            return dungeon
        return {"ok": True, "level": patched, "summary": summarize_patch(patch)}

    return server