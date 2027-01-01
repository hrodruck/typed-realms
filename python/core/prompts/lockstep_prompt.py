"""Prompt builders for lockstep mode (main scheduled call + cheap dormant wake-question check).

KV-cache ordering for main calls:
1. Static engine contract (short, general, no overfitted examples)
2. Behaviors ordered realm -> region -> room
3. Realm MovementLibrary and Marks documentation
4. Dynamic per-call payload with inbox & open_commands prominently first, followed by
   projected state at s + c, committed events in [s, s + c], and recent played events.
"""

from __future__ import annotations

import json
from typing import Any

from core.engine.lockstep.board import Board
from core.engine.lockstep.library import LibraryEntry
from core.engine.lockstep.marks import MarkSpec

ENGINE_RULES = """You are the game master for a real-time grid realm running in lockstep mode.
Code owns positions, paths, walkability, timing, and overlays. You own meaning, outcomes, combat, semantic state, and narration.

Core rules:
- Begin multi-step commands with what is possible now, and continue after each outcome is reported.
- When a player's command stops before it is finished, narration says so and why.
- Any state change you narrate must also be written with set_state in the same reply.
- Code does not know actors' goals; choose movement entries that fit them, and replace a movement when an outcome or notice makes it unfit.
- Move actors only through MovementLibrary entries using target object keys or named anchors (never raw coordinates). Use place and remove only as the engine fallback for spawning, removing, or repositioning non-walking items.
- Do not write Health or Inventory closing lines in narration; code derives them from current object state.
- Say when you next need to judge something: now, after a number of seconds, or never.
- You may include a "watch" list of temporary yes/no questions to check while sleeping; a new "watch" list replaces the previous one.
- wake_reason says why you were called; it is not an event in the world.
- Reply with one valid JSON object only, no markdown fences or extra prose.

Output JSON schema:
{
  "movements": [
    {"at": <world_time >= takeover>, "actor": "<key>", "entry": "<library_entry>", "target": "<object_or_anchor_or_null>"}
  ],
  "events": [
    {"at": <world_time >= takeover>, "kind": "set_state", "object": "<key>", "state": "<new state string>", "RigidBody": <optional bool>, "Sprite": <optional str>},
    {"at": <world_time >= takeover>, "kind": "place", "object": "<key>", "tile": [row, col], "state": "<optional>"},
    {"at": <world_time >= takeover>, "kind": "remove", "object": "<key>", "tile": <optional [row, col]>},
    {"at": <world_time >= takeover>, "kind": "mark", "id": "<id>", "mark": "<mark_name>", "shape": "<tiles|radius|line|cone>", "anchor": "<optional actor key>", "origin": <optional [row, col]>, "facing": <optional "n"|"s"|"e"|"w"|[dr,dc]>, "params": {<optional>}},
    {"at": <world_time >= takeover>, "kind": "clear_mark", "id": "<id or mark_name or all>"},
    {"at": <world_time >= takeover>, "kind": "narrate", "salience": "high|normal|ambient", "visible_to": ["<player_body_key>"], "text": "<player-facing narration>"},
    {"at": <world_time >= takeover>, "kind": "change_room", "actor": "<key>", "to_room": "<room_id>", "note": "<optional context>"}
  ],
  "done_commands": ["<command_id>"],
  "next_judgment": "now" | <seconds> | "never",
  "watch": ["<optional temporary yes/no question>"],
  "next_cutoff": <optional float within realm bounds>
}"""


def _format_behaviors(level_data: dict[str, Any]) -> str:
    """Format Behaviors strictly in KV-cache order: realm -> region -> room."""
    sections: list[str] = []
    for key, label in (
        ("RealmBehaviors", "Realm Behaviors"),
        ("RegionBehaviors", "Region Behaviors"),
        ("RoomBehaviors", "Room Behaviors"),
        ("Behaviors", "Behaviors"),
    ):
        block = level_data.get(key)
        if isinstance(block, dict) and block:
            lines = [f"## {label}"]
            for name, text in block.items():
                lines.append(f"- {name}: {text}")
            sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _format_library(library: dict[str, LibraryEntry], mark_specs: dict[str, MarkSpec]) -> str:
    lines = ["## MovementLibrary"]
    for name, entry in library.items():
        desc = f" — {entry.description}" if entry.description else ""
        lines.append(f"- {name} (base={entry.base}, speed={entry.speed}x, stop={entry.stop.kind}{' ' + str(entry.stop.distance) if entry.stop.kind == 'distance' else ''}, anim={entry.animation}){desc}")
    if mark_specs:
        lines.append("\n## Marks")
        for name, spec in mark_specs.items():
            lines.append(f"- {name} (object={spec.object_key}, default_shape={spec.default_shape}, defaults={json.dumps(spec.default_params)})")
    return "\n".join(lines)


def format_board_state(board: Board) -> dict[str, Any]:
    positions: dict[str, list[list[int]]] = {}
    for r, row in enumerate(board.grid):
        for c, cell in enumerate(row):
            for tok in str(cell or "").split(";"):
                if not tok or tok == "Floor":
                    continue
                positions.setdefault(tok, []).append([r, c])
    objects_summary: dict[str, Any] = {}
    for key, obj in board.objects.items():
        if not isinstance(obj, dict):
            continue
        item: dict[str, Any] = {"state": obj.get("state", "")}
        if obj.get("RigidBody"):
            item["RigidBody"] = True
        if obj.get("Speed") is not None:
            item["Speed"] = obj["Speed"]
        if obj.get("Kind"):
            item["Kind"] = obj["Kind"]
        if key in board.facing:
            item["facing"] = list(board.facing[key])
        if key in positions and len(positions[key]) <= 8:
            item["at"] = positions[key][0] if len(positions[key]) == 1 else positions[key]
        objects_summary[key] = item
    return {
        "size": [board.rows, board.cols],
        "objects": objects_summary,
    }


def build_lockstep_prompt(
    *,
    room_id: str,
    level_data: dict[str, Any],
    library: dict[str, LibraryEntry],
    mark_specs: dict[str, MarkSpec],
    send_time: float,
    takeover_at: float,
    horizon_end: float,
    cutoff_min: float,
    cutoff_max: float,
    projected_board: Board,
    projected_movements: dict[str, dict[str, Any]],
    committed_in_window: list[dict[str, Any]],
    recent_events: list[dict[str, Any]],
    open_commands: list[dict[str, Any]],
    inbox: list[dict[str, Any]],
    wake_reason: Any = None,
) -> str:
    """Build the KV-cache-friendly prompt for a single scheduled lockstep call."""
    static_prefix = "\n\n".join(
        part for part in (
            ENGINE_RULES,
            _format_behaviors(level_data),
            _format_library(library, mark_specs),
        )
        if part
    )

    dynamic_payload = {
        "room": room_id,
        "send_time": round(send_time, 2),
        "plan_window": [round(takeover_at, 2), round(horizon_end, 2)],
        "cutoff_bounds": [cutoff_min, cutoff_max],
        "inbox": inbox,
        "wake_reason": wake_reason,
        "open_commands": open_commands,
        "projected_state_at_takeover": format_board_state(projected_board),
        "active_movements_at_takeover": projected_movements,
        "committed_events_before_takeover": committed_in_window[-16:],
        "recent_played_events": recent_events[-16:],
    }

    return f"{static_prefix}\n\n## Current Call\n{json.dumps(dynamic_payload, ensure_ascii=False)}"


def build_wake_question_prompt(*, room_id: str, board: Board, questions: list[str]) -> str:
    """Cheap dormant check: current board state + yes/no questions only (no Behaviors)."""
    payload = {
        "room": room_id,
        "state": format_board_state(board),
        "questions": questions,
    }
    return (
        'Answer each yes/no question from the current state. '
        'Reply with one JSON object only: {"answers": [<true|false>, ...]} matching the questions list in order.\n'
        + json.dumps(payload, ensure_ascii=False)
    )
