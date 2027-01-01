"""Prompt builder and streaming parser for Timeline primitives mode."""

from __future__ import annotations

import json
import random
import re
import uuid
from typing import Any, Iterable, Optional

from core.engine.timeline import CallContext
from core.engine.timeline_primitives import (
    DEFAULT_MOVEMENT_LIBRARY,
    ENGINE_PRIMITIVE_KEYS,
    PRIMITIVE_KEYS,
    PrimitiveEvent,
    normalize_salience,
    resolve_movement_library,
)

WANDER_GOAL_NOTE = (
    "Code doesn't know the actor's goals, so choose an area that fits them, "
    "and replace the primitive when a notice or outcome makes it unfit."
)

PRIMITIVES_CONTRACT_HEAD = """Respond ONLY with valid JSON inside <response> ... </response>.

You write primitives: high-level timestamped events for a room's outbox. Code turns movement, markers, placement and carrying into board changes, paths and timing. You decide what happens and why; do not write grid_delta or per-tile steps.

Output JSON inside <response> ... </response>:
{
  "done_commands": ["cmd_..."],
  "events": [
    {"at": number, "actor": string, "command_id": string,
     "<library_entry>": { ... },
     "continue": true,
     "mark": {"shape": "tiles" | "radius" | "cone" | "line", "tiles": [[row, col], ...], "origin": [row, col] | "<ObjectKey>", "radius": number, "direction": "north" | "south" | "east" | "west" | [dr, dc], "length": number, "width": number, "marker": "DangerMark", "duration": number},
     "place": {"object": "<ObjectKey>", "tile": [row, col]},
     "remove": {"object": "<ObjectKey>"},
     "set_state": {"<ObjectKey>": { ... } | null},
     "narrate": string,
     "salience": "high" | "normal" | "ambient",
     "closing_status": string,
     "change_room": {"NewLevel": string, "MessageToNewLevel": string, "PersistencyKeys": [string]},
     "cancel": {"actor": "<ObjectKey>"},
     "dangerous": boolean, "perceivers": ["all"]}
  ]
}"""

PRIMITIVES_CONTRACT_ENGINE = """Engine primitives (always available):
- One event holds one primitive (a movement library entry or an engine primitive below), and may add "narrate" (with "salience"). "at" is when it starts.
- continue: true: explicitly keeps an actor's ongoing primitive running unchanged.
- mark: code computes the tiles of the shape, places the marker, and clears it after duration.
- place / remove: puts an object on a tile or takes it off the board, keeping other objects in the cell. Also the explicit fallback for movement the library does not cover.
- set_state: merges fields into an object, creates it, or deletes it (null).
- cancel: stops that actor's ongoing primitive.
- change_room: moves an actor to another room with NewLevel, MessageToNewLevel, PersistencyKeys.

Rules:
- Call movement library entries by name with object targets (e.g. {"target": "IronDoor"} or {"from": "PlayerBody"}), not coordinates, whenever an object exists.
- Use one primitive per goal, not one per tile. Ongoing primitives continue until they finish or are cancelled.
- A new command for an actor replaces that actor's ongoing primitive from the cutoff. Other actors are unaffected unless you write them.
- Actions that depend on reaching a target wait for the movement's outcome (such as "arrived") before acting; do not resolve them before the actor arrives.
- "done_commands": list open command ids whose goal is reached. An ongoing goal, such as chasing, stays open while its primitive runs.
- Each actor listed under Required Actors needs an event or an explicit {"at": cutoff, "actor": "...", "continue": true}. An empty reply is not valid when actors are required.
- Your reply replaces the outbox from the cutoff onward for each actor you write; other actors' outbox entries stay.
- Narrate when an action starts and when its outcome lands, not while it continues; silence is the default for creatures going about their business. Tag each narrate with "salience": "high" (involves the player, danger, or something they asked for), "normal", or "ambient" (background color).
- All times are absolute seconds; keep cutoff <= at <= horizon_target. Omit empty fields."""


def format_movement_library(library: Optional[dict[str, dict[str, Any]]] = None) -> str:
    """Format the scene's resolved movement library as the prompt's tool list."""
    lib = library if library else DEFAULT_MOVEMENT_LIBRARY
    lines: list[str] = ["Movement library (call by entry name on an event):"]
    for name, entry in lib.items():
        base = str(entry.get("base") or "")
        meta: list[str] = [f"base: {base}"]
        if entry.get("speed") is not None and float(entry["speed"]) != 1.0:
            meta.append(f"speed: {entry['speed']}x")
        if entry.get("stop"):
            meta.append(f"stop: {entry['stop']}")
        if entry.get("animation"):
            meta.append(f"anim: {entry['animation']}")
        desc = str(entry.get("description") or "").strip()
        args_hint = ""
        if base == "toward":
            if str(entry.get("stop") or "") == "never":
                args_hint = 'Args: {"target": "<ObjectKey>", "keep_distance": number}. Outcomes: lost_target, blocked.'
            else:
                args_hint = 'Args: {"target": "<ObjectKey>", "stop": "on" | "adjacent"}. Outcomes: arrived, blocked, target_gone.'
        elif base == "away":
            args_hint = 'Args: {"from": "<ObjectKey>", "distance": number}. Outcomes: safe, safe_as_far_as_possible, cornered.'
        elif base == "random":
            args_hint = (
                'Args: {"center": [row, col], "radius": number, "pace": number} or {"tiles": [[row, col], ...], "pace": number}. '
                + WANDER_GOAL_NOTE
            )
        elif base == "jump":
            args_hint = 'Args: {"target": "<ObjectKey>"} (or {"offset": [dr, dc]}). Outcomes: arrived, blocked.'
        elif base == "attach":
            args_hint = 'Args: {"object": "<ObjectKey>", "by": "<ObjectKey>" | null}.'
        elif base == "hold":
            args_hint = 'Args: {"duration": number}. Outcome: expired.'
        body = " ".join(part for part in (desc + ("." if desc and not desc.endswith(".") else ""), args_hint) if part)
        lines.append(f"- {name} ({', '.join(meta)}): {body}")
    return "\n".join(lines)


# Backwards-compatible default contract string
PRIMITIVES_CONTRACT = (
    PRIMITIVES_CONTRACT_HEAD
    + "\n\n"
    + format_movement_library(DEFAULT_MOVEMENT_LIBRARY)
    + "\n\n"
    + PRIMITIVES_CONTRACT_ENGINE
)


def _format_compact_grid(grid: list[list[str]]) -> str:
    return "\n".join(f"{r}: " + " | ".join(row) for r, row in enumerate(grid))


def build_primitives_prompt(
    ctx: CallContext,
    *,
    retry_note: str = "",
) -> str:
    """Build the cache-ordered primitives prompt."""
    lines: list[str] = []
    lib = ctx.movement_library or resolve_movement_library(None)

    # 1. Static prefix: Rules (Behaviors) + Primitive Contract + Scene Movement Library
    lines.append("## Rules (Behaviors)")
    lines.append(ctx.behaviors)
    lines.append("")
    lines.append(PRIMITIVES_CONTRACT_HEAD)
    lines.append("")
    lines.append(format_movement_library(lib))
    lines.append("")
    lines.append(PRIMITIVES_CONTRACT_ENGINE)
    lines.append("")

    # 2. Projected World at cutoff
    lines.append(
        f"## Projected World at cutoff={ctx.cutoff:.1f}s "
        f"(now={ctx.now:.1f}s, horizon_target={ctx.horizon_target:.1f}s)"
    )
    if ctx.first_visit:
        lines.append("- First Visit: true")
    elif ctx.elapsed_dormant_s > 0:
        lines.append(f"- Dormant Elapsed: {ctx.elapsed_dormant_s:.1f}s")
    lines.append("- Objects:")
    lines.append(json.dumps(ctx.projected_objects, ensure_ascii=False))
    lines.append("- Grid:")
    lines.append(_format_compact_grid(ctx.projected_grid))
    lines.append("- Ongoing Primitives at cutoff:")
    ongoing = ctx.ongoing_primitives or {}
    if ongoing:
        for actor, desc in sorted(ongoing.items()):
            lines.append(f"  - {actor}: {desc}")
    else:
        lines.append("  (none)")
    lines.append("")

    # 3. Outbox from cutoff onward
    lines.append("## Outbox from the cutoff onward")
    outbox = ctx.future_primitive_events or []
    if outbox:
        for ev in outbox[:15]:
            lines.append("  " + json.dumps(ev.summary_dict(), ensure_ascii=False))
    else:
        lines.append("  (empty)")
    lines.append("")

    # 4. Recent played events in brief
    lines.append("## Recent Played Events")
    recent = ctx.played_since_last_call[-10:]
    if recent:
        for played_at, ev in recent:
            narr = str(ev.narration or "").replace("\n", " ").strip()
            if len(narr) > 90:
                narr = narr[:87] + "..."
            lines.append(f"  t={played_at:.1f}s {ev.actor}: {narr or '(move/update)'}")
    else:
        lines.append("  (none)")
    lines.append("")

    # 5. Inbox
    lines.append("## Inbox")
    lines.append(f"- Closing Status at cutoff: {json.dumps(ctx.closing_status, ensure_ascii=False)}")
    lines.append(f"- Open Commands: {json.dumps(ctx.open_commands, ensure_ascii=False)}")
    lines.append(f"- Outcomes: {json.dumps(ctx.inbox_outcomes, ensure_ascii=False)}")
    lines.append(f"- Notices: {json.dumps(ctx.inbox_notices, ensure_ascii=False)}")
    lines.append(f"- Required Actors: {json.dumps(ctx.required_actors, ensure_ascii=False)}")
    rolls = [random.randint(1, 100) for _ in range(6)]
    lines.append(f"- RandomData (d100 rolls): {rolls}")
    lines.append("")
    lines.append(
        f"Plan from cutoff={ctx.cutoff:.1f}s through horizon_target={ctx.horizon_target:.1f}s. "
        "Respond to Open Commands, Outcomes, and Notices. Address every actor in Required Actors."
    )
    if retry_note:
        lines.append("")
        lines.append(f"RETRY NOTE: {retry_note}")

    return "\n".join(lines)


def _allowed_primitive_keys(library_keys: Optional[Iterable[str]] = None) -> tuple[str, ...]:
    if not library_keys:
        return PRIMITIVE_KEYS
    ordered: list[str] = []
    seen: set[str] = set()
    for k in list(library_keys) + list(ENGINE_PRIMITIVE_KEYS):
        if k not in seen:
            seen.add(k)
            ordered.append(k)
    return tuple(ordered)


def _dict_to_primitive_event(
    item: dict[str, Any],
    default_at: float,
    library_keys: Optional[Iterable[str]] = None,
) -> Optional[PrimitiveEvent]:
    if not isinstance(item, dict):
        return None
    raw_at = item.get("at", default_at)
    try:
        at_val = float(raw_at)
    except (ValueError, TypeError):
        at_val = default_at

    actor = str(item.get("actor") or "World").strip() or "World"
    cmd_id = item.get("command_id")
    cmd_id_str = str(cmd_id).strip() if isinstance(cmd_id, str) and cmd_id.strip() else None

    prim_kind: Optional[str] = None
    prim_spec: Any = None
    for k in _allowed_primitive_keys(library_keys):
        if k in item and item[k] not in (None, "", {}, []):
            if k == "continue" and not item[k]:
                continue
            prim_kind = k
            prim_spec = item[k]
            break

    narr = item.get("narrate")
    if narr is None:
        narr = item.get("narration", "")
    if isinstance(narr, dict):
        narr_val: str | dict[str, str] = {str(k): str(v) for k, v in narr.items()}
    else:
        narr_val = str(narr or "")

    salience = normalize_salience(item.get("salience"))
    raw_cs = item.get("closing_status", "")
    if isinstance(raw_cs, list):
        closing_status = "\n".join(str(v) for v in raw_cs)
    elif isinstance(raw_cs, str):
        closing_status = raw_cs
    else:
        closing_status = ""

    perceivers = item.get("perceivers")
    if not isinstance(perceivers, list) or not perceivers:
        perceivers = ["all"]
    else:
        perceivers = [str(p) for p in perceivers]

    ending = item.get("ending_status") if isinstance(item.get("ending_status"), dict) else {}
    cross = item.get("cross_room") if isinstance(item.get("cross_room"), list) else []

    if prim_kind is None and not narr_val and not closing_status and not ending and not cross:
        return None

    return PrimitiveEvent(
        id=f"pev_{uuid.uuid4().hex[:8]}",
        at=round(at_val, 2),
        actor=actor,
        command_id=cmd_id_str,
        primitive_kind=prim_kind,
        primitive_spec=prim_spec,
        narrate=narr_val,
        salience=salience,
        closing_status=closing_status,
        dangerous=bool(item.get("dangerous", False)),
        perceivers=perceivers,
        ending_status=ending,
        cross_room=cross,
        raw=dict(item),
    )


class IncrementalEventsParser:
    """Incrementally extracts complete JSON event objects from a streamed reply."""

    def __init__(self, default_at: float, library_keys: Optional[Iterable[str]] = None):
        self.default_at = default_at
        self.library_keys: Optional[tuple[str, ...]] = tuple(library_keys) if library_keys else None
        self._scan_pos: int = 0
        self._array_start: Optional[int] = None
        self._array_done: bool = False
        self.emitted_count: int = 0

    def feed(self, text_so_far: str) -> list[PrimitiveEvent]:
        if self._array_done or not text_so_far:
            return []

        if self._array_start is None:
            m = re.search(r'"events"\s*:\s*\[', text_so_far)
            if not m:
                return []
            self._array_start = m.end()
            self._scan_pos = self._array_start

        newly_parsed: list[PrimitiveEvent] = []
        i = self._scan_pos
        n = len(text_so_far)

        while i < n:
            ch = text_so_far[i]
            if ch in " \t\r\n,":
                i += 1
                self._scan_pos = i
                continue
            if ch == "]":
                self._array_done = True
                self._scan_pos = i + 1
                break
            if ch != "{":
                i += 1
                continue

            start_idx = i
            depth = 0
            in_str = False
            esc = False
            found_end = -1
            j = i
            while j < n:
                c = text_so_far[j]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0:
                            found_end = j
                            break
                j += 1

            if found_end == -1:
                break

            obj_str = text_so_far[start_idx : found_end + 1]
            self._scan_pos = found_end + 1
            i = found_end + 1
            try:
                obj = json.loads(obj_str)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                ev = _dict_to_primitive_event(obj, self.default_at, self.library_keys)
                if ev is not None:
                    self.emitted_count += 1
                    newly_parsed.append(ev)

        return newly_parsed


def parse_primitives_reply(
    raw_content: str,
    default_at: float,
    library_keys: Optional[Iterable[str]] = None,
) -> tuple[list[PrimitiveEvent], list[str], Optional[str]]:
    """Parse a complete primitives reply into (events, done_commands, error)."""
    text = (raw_content or "").strip()
    if not text:
        return [], [], "empty_reply"

    m = re.search(r"<response>(.*?)</response>", text, re.S)
    candidate = m.group(1).strip() if m else text
    candidate = re.sub(r"^```(?:json)?\s*", "", candidate)
    candidate = re.sub(r"\s*```$", "", candidate)

    first = candidate.find("{")
    last = candidate.rfind("}")
    if first == -1 or last == -1 or last <= first:
        return [], [], "no_json_object"

    try:
        data = json.loads(candidate[first : last + 1])
    except json.JSONDecodeError as exc:
        return [], [], f"json_decode_error: {exc}"

    if not isinstance(data, dict):
        return [], [], "root_not_object"

    done_commands: list[str] = []
    raw_done = data.get("done_commands")
    if isinstance(raw_done, list):
        for cid in raw_done:
            if isinstance(cid, str) and cid.strip():
                done_commands.append(cid.strip())

    events: list[PrimitiveEvent] = []
    raw_events = data.get("events")
    if isinstance(raw_events, list):
        for item in raw_events:
            ev = _dict_to_primitive_event(item, default_at, library_keys)
            if ev is not None:
                events.append(ev)

    events.sort(key=lambda e: e.at)
    return events, done_commands, None
