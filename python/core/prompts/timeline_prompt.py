from __future__ import annotations

import json
import re
import uuid
from typing import Any

from core.engine.timeline import CallContext, TimelineEvent
from core.prompts.prompt_builder import _objects_for_prompt, _pretty_json, generate_random_array


TIMELINE_SYSTEM_HEADER = """Respond ONLY with valid JSON inside <response> ... </response>.

You write timestamped delta events onto a room's future event schedule (0.1 s resolution). The server clock plays due events verbatim without making world decisions.

Output JSON schema inside <response> ... </response>:
{
  "events": [
    {
      "at": number,
      "kind": "intent" | "consequence" | "cancel",
      "actor": string,
      "perceivers": ["all"] | [actor_key, ...],
      "dangerous": boolean,
      "narration": string,
      "closing_status": string,
      "object_updates": { "<ObjectKey>": { "z_index": int, "in_grid": bool, "state": string, "sprite_description": string } | null },
      "grid_delta": { "<row>,<col>": "Tile;ObjA;ObjB" },
      "ending_status": { "HasEnded": bool, "HasWon": bool, "HasLost": bool, "NewLevel": string, "PersistencyKeys": [string], "MessageToNewLevel": string },
      "cross_room": [ { "target_room": string, "deliver_at": number, "kind": "arrival" | "message", "actor": string, "message": string, "persistency_keys": [string] } ]
    }
  ]
}

Scheduling contract:
- All times are absolute seconds on one clock shared by all rooms; "now" is the time of this call, "cutoff" is the earliest time a new decision can take effect, and "reference_time" is where your new events start.
- Every event MUST have reference_time <= "at" <= horizon_target, on 0.1 s steps. Never schedule before reference_time.
- State below is already projected to reference_time (all locked events at or before reference_time are applied). Each event's object_updates and grid_delta are incremental deltas applied in timestamp order on top of that state. Each "grid_delta" value replaces the whole cell, so keep every object that remains in it. When moving an object, clear it from its previous cell and add it to its new cell.
- "object_updates" merges only the fields given into an object, or creates it if the key is new; null deletes it and removes it from the grid. "z_index" is drawing order (higher on top), "in_grid" marks objects on the map, "state" is its full current condition, and "sprite_description" is its appearance; unchanged objects need no update.
- Omit empty object_updates, grid_delta, ending_status, and cross_room fields.
- "kind": "intent" for an actor's chosen plan that may be rethought if the situation changes; "consequence" for a physical result already set in motion. The engine plays, replaces, and cancels both the same way.
- "actor" is the key of whoever performs the event, or "World". A reacting reply removes all of each included actor's previous events from that actor's first time in the reply, so write that actor's full plan from then on; refills only add. One "kind": "cancel" event removes that actor's previous events at and after its time, in either mode; other actors' events stay.
- "HasEnded" is true only when the whole game ends; a room move sets only "NewLevel". Use either "NewLevel" or "cross_room" for a move, not both.
- "NewLevel" and "target_room" name a destination room exactly. "PersistencyKeys" and "persistency_keys" list the objects copied there with their current state; "MessageToNewLevel" and "message" deliver text to that room without showing it to the player.
- In Pending Commands, "command" is a player's request made at "send_time", "arrival" brings a character or objects from "from_room", and "message" only delivers information. Carried objects are already in Objects; place arrivals with "grid_delta", keeping each object in one cell, and do not show arrival or message text directly.
- "perceivers" decides only who receives the event's narration and closing status; use ["all"] unless some characters should not receive them.
- "dangerous": true when an event telegraphs or lands actual harm; false otherwise. Schedule any dangerous event's telegraph at least danger_lead_s seconds before its harm lands, and follow the Rules for longer wind-ups. This flag only labels the event; write any warnings as separate grid or object changes according to the Rules.
- A result may arrive late and be placed later than planned, after other events have played. Keep the timeline consistent with everything that has already played and with the current state; if earlier scheduled events no longer fit what has played, continue from the current state instead.
- Anything that enters the room is placed where the Rules say it enters, or on a nearby open place if that place is taken.
- Follow the Rules for action pacing, validity, multi-step or repeated commands, and what narration should contain. Keep narration concise and in-world, with no rules, rolls, coordinates, or meta-commentary.
- Narrate only what the player would notice as new; otherwise leave narration empty while still applying the event's changes. A continuation of the same routine activity is not new, including on later calls.
- An event's narration must not contain closing status lines. Put the full closing lines required by the Rules in "closing_status" when no status is shown yet and whenever those lines change; otherwise omit it.
- Refills plan every active actor through the whole window up to horizon_target.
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
            item["narration"] = ev.narration
        if ev.closing_status:
            item["closing_status"] = ev.closing_status
        if ev.object_updates:
            item["object_updates"] = ev.object_updates
        if ev.grid_delta:
            item["grid_delta"] = ev.grid_delta
        out.append(item)
    return out


def build_timeline_prompt(
    ctx: CallContext,
    danger_lead_s: float = 8.0,
    random_data: list[int] | None = None,
) -> str:
    """Static header + Rules first, per-call state/times/mode last (KV cache)."""
    rolls = random_data if random_data is not None else generate_random_array()
    objs = _objects_for_prompt(ctx.projected_objects)
    object_names = list(objs.keys())
    pretty_grid = _pretty_json(ctx.projected_grid)
    pretty_objs = _pretty_json(objs)

    locked_summary = json.dumps(_compact_events(ctx.locked_events), ensure_ascii=False)
    future_summary = json.dumps(_compact_events(ctx.existing_future_events), ensure_ascii=False)
    played_summary = json.dumps(
        [{"played_at": t, **item} for (t, ev) in ctx.played_since_last_call for item in _compact_events([ev])],
        ensure_ascii=False,
    )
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

    if ctx.call.call_type == "player_fast":
        actor = ctx.target_actor or ctx.call.target_actor or "PlayerBody"
        mode_instruction = (
            f"CALL MODE: PLAYER_FAST (plan only {actor} from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s).\n"
            f'Write events ONLY with "actor": "{actor}" to resolve {actor}\'s Pending Commands from '
            f"reference_time={ctx.reference_time}s through horizon_target={ctx.horizon_target}s. "
            f"Do not emit events for any other actor; their existing events stay untouched and a follow-up call will update them. "
            f"Keep {actor}'s plan consistent with the projected state and Existing Future Schedule. "
            f"Queued entries take effect at or after cutoff={ctx.cutoff}s."
        )
    elif ctx.call.call_type == "reacting" and ctx.excluded_actors:
        excl = ", ".join(ctx.excluded_actors)
        mode_instruction = (
            f"CALL MODE: REACTING (rewrite from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s).\n"
            f"Rewrite the near future from reference_time={ctx.reference_time}s through horizon_target={ctx.horizon_target}s "
            f"so creatures and the world react to Pending Commands. "
            f"Events for {excl} come from a separate call; do not write events for {excl}. "
            f"Continue any unfinished player order. "
            f"Keep your changes consistent with the preserved events of other actors. Queued entries take effect at or after cutoff={ctx.cutoff}s."
        )
    elif ctx.call.call_type == "reacting" and ctx.followup and not ctx.pending_commands:
        mode_instruction = (
            f"CALL MODE: REACTING FOLLOW-UP (rewrite from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s).\n"
            f"A player's plan was just updated and appears in Existing Future Schedule. "
            f"Update other actors to react from reference_time={ctx.reference_time}s through horizon_target={ctx.horizon_target}s, "
            f"and resolve any interactions or conflicts. Continue any unfinished player order. "
            f"Keep unchanged player plans consistent unless an interaction or conflict changes them."
        )
    elif ctx.call.call_type == "reacting":
        mode_instruction = (
            f"CALL MODE: REACTING (rewrite from cutoff={ctx.cutoff}s to horizon_target={ctx.horizon_target}s).\n"
            f"Rewrite the near future from reference_time={ctx.reference_time}s through horizon_target={ctx.horizon_target}s "
            f"to resolve everything new in Pending Commands while the world acts alongside it. "
            f"Continue any unfinished player order. "
            f"Keep your changes consistent with the preserved events of other actors. Queued entries take effect at or after cutoff={ctx.cutoff}s."
        )
    else:
        mode_instruction = (
            f"CALL MODE: REFILL (append from reference_time={ctx.reference_time}s to horizon_target={ctx.horizon_target}s).\n"
            f"Do not rewrite anything before reference_time={ctx.reference_time}s. Append only new future events with "
            f"reference_time <= at <= horizon_target. Continue any unfinished player order."
        )
    if ctx.first_visit:
        mode_instruction += "\n- This is the first visit to this room; begin from the state shown."
    elif ctx.elapsed_dormant_s > 0:
        mode_instruction += (
            f"\nThis room was dormant for {ctx.elapsed_dormant_s:.1f}s before this call; "
            f"catch up that elapsed time naturally in the scheduled events."
        )
    mode_instruction += f" danger_lead_s={danger_lead_s:.1f}s."
    latest_cmds_line = (
        f"\n- Latest Player Commands: {json.dumps(ctx.latest_player_commands, ensure_ascii=False)}"
        if ctx.call.call_type in ("reacting", "refill")
        else ""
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
- Played Since The Previous Call (already happened; do not contradict): {played_summary}
- Locked Events (scheduled at or before reference_time, already included in the state above and still to play; do not contradict): {locked_summary}
- Existing Future Schedule (at > reference_time): {future_summary}
- Closing Status at reference_time: {json.dumps(ctx.closing_status, ensure_ascii=False)}
- Pending Commands: {json.dumps(cmds_payload, ensure_ascii=False)}{latest_cmds_line}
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
        kind = kind_raw if kind_raw in ("consequence", "cancel") else "intent"
        actor = str(item.get("actor") or "World")
        perc = item.get("perceivers")
        perceivers = [str(p) for p in perc] if isinstance(perc, list) and perc else ["all"]
        narr = item.get("narration", "")
        if narr is None:
            narr = ""
        elif not isinstance(narr, (str, dict)):
            narr = str(narr)
        events.append(
            TimelineEvent(
                id=f"ev_{uuid.uuid4().hex[:8]}",
                at=float(at_val),
                kind=kind,
                actor=actor,
                perceivers=perceivers,
                narration=narr,
                object_updates=item.get("object_updates") if isinstance(item.get("object_updates"), dict) else {},
                grid_delta=item.get("grid_delta") if isinstance(item.get("grid_delta"), dict) else {},
                ending_status=item.get("ending_status") if isinstance(item.get("ending_status"), dict) else {},
                cross_room=item.get("cross_room") if isinstance(item.get("cross_room"), list) else [],
                source_command_ids=cmd_ids,
                dangerous=bool(item.get("dangerous", False)),
                closing_status=("\n".join(str(v) for v in item["closing_status"])
                                if isinstance(item.get("closing_status"), list)
                                else item.get("closing_status", "") if isinstance(item.get("closing_status"), str) else ""),
            )
        )

    events.sort(key=lambda e: e.at)
    return events, horizon_until, None
