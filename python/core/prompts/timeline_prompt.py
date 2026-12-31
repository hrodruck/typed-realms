from __future__ import annotations

import json
import re
import uuid
from typing import Any

from core.engine.timeline import CallContext, TimelineEvent
from core.prompts.prompt_builder import _objects_for_prompt, _pretty_json, generate_random_array


TIMELINE_SYSTEM_HEADER = """Respond ONLY with valid JSON inside <response> ... </response>.

You write timestamped delta events onto a room's future event schedule (0.5 s resolution). The server clock plays due events verbatim without making world decisions.

Output JSON schema inside <response> ... </response>:
{
  "horizon_until": number,
  "events": [
    {
      "at": number,
      "kind": "intent" | "consequence",
      "actor": string,
      "perceivers": ["all"] | [actor_key, ...],
      "dangerous": boolean,
      "narration": string,
      "object_updates": { "<ObjectKey>": { "z_index": int, "in_grid": bool, "state": string, "sprite_description": string } | null },
      "grid_delta": { "<row>,<col>": "Tile;ObjA;ObjB" },
      "ending_status": { "HasEnded": bool, "HasWon": bool, "HasLost": bool, "NewLevel": string, "PersistencyKeys": [string], "MessageToNewLevel": string },
      "cross_room": [ { "target_room": string, "deliver_at": number, "kind": "arrival" | "message", "actor": string, "message": string, "persistency_keys": [string] } ]
    }
  ]
}

Scheduling contract:
- Every event MUST have reference_time <= "at" <= horizon_target, on 0.5 s steps. Never schedule before reference_time.
- State below is already projected to reference_time (all locked events before reference_time are applied). Each event's object_updates and grid_delta are incremental deltas applied in timestamp order on top of that state. When moving an object, clear it from its previous cell and add it to its new cell.
- Omit empty object_updates, grid_delta, ending_status, and cross_room fields.
- "kind": "intent" for an actor's chosen plan that may be rethought if the situation changes; "consequence" for a physical result already set in motion.
- "perceivers": ["all"] if everyone in the room can perceive the event, or the list of actor keys who can.
- "dangerous": true when an event telegraphs or lands harm or danger; false otherwise. Schedule any dangerous event's telegraph at least danger_lead_s seconds before its harm lands, and follow the Rules for longer wind-ups.
- Follow the Rules for action pacing, validity, multi-step or repeated commands, and what narration should contain. Keep narration concise and in-world, with no rules, rolls, coordinates, or meta-commentary.
- Set "horizon_until" to horizon_target.
- Use RandomData numbers in order for rolls.
"""


def _compact_events(events: list[TimelineEvent]) -> list[dict[str, Any]]:
    out = []
    for ev in events:
        item: dict[str, Any] = {
            "at": ev.at,
            "kind": ev.kind,
            "actor": ev.actor,
            "dangerous": ev.dangerous,
        }
        if ev.narration:
            item["narration"] = ev.narration if isinstance(ev.narration, str) else ev.narration
        if ev.object_updates:
            item["updated_objects"] = list(ev.object_updates.keys())
        if ev.grid_delta:
            item["grid_cells_changed"] = len(ev.grid_delta)
        out.append(item)
    return out


def build_timeline_prompt(
    ctx: CallContext,
    danger_lead_s: float = 4.5,
    random_data: list[int] | None = None,
) -> str:
    """Build a KV-cache friendly prompt: static header + Rules first, per-call state/times/mode last."""
    rolls = random_data if random_data is not None else generate_random_array()
    objs = _objects_for_prompt(ctx.projected_objects)
    object_names = list(objs.keys())
    pretty_grid = _pretty_json(ctx.projected_grid)
    pretty_objs = _pretty_json(objs)

    locked_summary = json.dumps(_compact_events(ctx.locked_events), ensure_ascii=False)
    future_summary = json.dumps(_compact_events(ctx.existing_future_events), ensure_ascii=False)
    cmds_payload = [
        {
            "id": c.id,
            "kind": c.kind,
            "actor": c.actor,
            "send_time": c.send_time,
            "text": c.text,
            **({"from_room": c.payload.get("from_room")} if c.payload.get("from_room") else {}),
        }
        for c in ctx.pending_commands
    ]

    call_type = ctx.call.call_type
    if call_type == "command":
        mode_instruction = (
            f"CALL MODE: COMMAND (rewrite from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s).\n"
            f"Rewrite the near future from reference_time={ctx.reference_time}s through horizon_target={ctx.horizon_target}s "
            f"to resolve Pending Commands while the world acts alongside them. You may replace unlocked 'intent' events "
            f"in Existing Future Schedule; preserve or resolve unlocked 'consequence' events already set in motion unless "
            f"physically interrupted. Commands take effect at or after cutoff={ctx.cutoff}s. danger_lead_s={danger_lead_s}s."
        )
    elif call_type == "arrival":
        mode_instruction = (
            f"CALL MODE: ARRIVAL (rewrite from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s; "
            f"elapsed_since_room_last_active={ctx.elapsed_since_active_s:.1f}s).\n"
            f"Place the arriving actor at the appropriate entrance tile (or a nearby open tile if occupied) at "
            f"at={ctx.cutoff}s, catch up elapsed time naturally, and schedule events through "
            f"horizon_target={ctx.horizon_target}s. danger_lead_s={danger_lead_s}s."
        )
    else:
        mode_instruction = (
            f"CALL MODE: REFILL (append from reference_time={ctx.reference_time}s to horizon_target={ctx.horizon_target}s).\n"
            f"Do not rewrite anything before reference_time={ctx.reference_time}s. Append only new future events with "
            f"reference_time <= at <= horizon_target, and set horizon_until={ctx.horizon_target}. "
            f"danger_lead_s={danger_lead_s}s."
        )

    return f"""{TIMELINE_SYSTEM_HEADER}

## Rules (Behaviors)
{ctx.behaviors}

## Room State at reference_time={ctx.reference_time}s (now={ctx.now}s, cutoff={ctx.cutoff}s)
- Object Names: {json.dumps(object_names, ensure_ascii=False)}
- Objects:
{pretty_objs}
- Grid:
{pretty_grid}

## Timeline Context
- Locked Events (already playing/locked before reference_time; do not contradict): {locked_summary}
- Existing Future Schedule (at >= reference_time): {future_summary}
- Pending Commands: {json.dumps(cmds_payload, ensure_ascii=False)}
- RandomData (d20 rolls, use sequentially): {json.dumps(rolls)}

## Call Instructions
{mode_instruction}
"""


def parse_timeline_response(
    raw_content: str,
    source_command_ids: list[str] | None = None,
) -> tuple[list[TimelineEvent], float | None, str | None]:
    """Parse model JSON inside <response>...</response> into TimelineEvent objects.

    Returns (events, horizon_until, error_message). Zero string matching on narration.
    """
    text = (raw_content or "").strip()
    m = re.search(r"<response>\s*(.*?)\s*</response>", text, re.DOTALL)
    body = m.group(1).strip() if m else text
    fence = chr(96) * 3
    if body.startswith(fence):
        body = re.sub(r"^" + fence + r"(?:json)?\s*", "", body)
        body = re.sub(r"\s*" + fence + r"$", "", body)

    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        start = body.find("{")
        end = body.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(body[start : end + 1])
            except json.JSONDecodeError:
                return [], None, f"json_decode_error: {e}"
        else:
            return [], None, f"json_decode_error: {e}"

    if not isinstance(data, dict):
        return [], None, "root_not_object"

    horizon_raw = data.get("horizon_until")
    horizon_until = float(horizon_raw) if isinstance(horizon_raw, (int, float)) else None

    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        return [], horizon_until, "events_not_list"

    events: list[TimelineEvent] = []
    cmd_ids = list(source_command_ids or [])
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        at_val = item.get("at")
        if not isinstance(at_val, (int, float)):
            continue
        kind_raw = str(item.get("kind") or "intent").strip().lower()
        kind = "consequence" if kind_raw == "consequence" else "intent"
        actor = str(item.get("actor") or "World")
        perc = item.get("perceivers")
        if isinstance(perc, list) and perc:
            perceivers = [str(p) for p in perc]
        else:
            perceivers = ["all"]
        narr = item.get("narration", "")
        if not isinstance(narr, (str, dict)):
            narr = str(narr)
        obj_upd = item.get("object_updates") if isinstance(item.get("object_updates"), dict) else {}
        grid_d = item.get("grid_delta") if isinstance(item.get("grid_delta"), dict) else {}
        end_st = item.get("ending_status") if isinstance(item.get("ending_status"), dict) else {}
        xroom = item.get("cross_room") if isinstance(item.get("cross_room"), list) else []
        dangerous = bool(item.get("dangerous", False))

        events.append(
            TimelineEvent(
                id=f"ev_{uuid.uuid4().hex[:8]}",
                at=float(at_val),
                kind=kind,
                actor=actor,
                perceivers=perceivers,
                narration=narr,
                object_updates=obj_upd,
                grid_delta=grid_d,
                ending_status=end_st,
                cross_room=xroom,
                source_command_ids=cmd_ids,
                dangerous=dangerous,
            )
        )

    events.sort(key=lambda e: e.at)
    return events, horizon_until, None
