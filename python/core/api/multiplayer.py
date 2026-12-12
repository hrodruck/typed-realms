"""Multiplayer sessions: members, merged tick commands, and the engine's prompt notes.

Plumbing only. The engine never places bodies or moves players: when the world must change
(a second body appears, both players change rooms), it adds a short note or rule to the prompt
and the model does it.
"""

from __future__ import annotations

import os
import re
import uuid
from typing import Any, Dict, List, Optional

MAX_MEMBERS = int(os.getenv("MP_MAX_MEMBERS", "2"))
# Seconds a pending command waits for the other players before the tick runs anyway, used only
# when no typing window (the model's Reaction Window) is running, e.g. before the first tick.
MERGE_WINDOW_SEC = float(os.getenv("MP_MERGE_WINDOW_SEC", "8"))
NAME_MAX = 24
HOST_DEFAULT_NAME = "Player 1"


class MembersFull(Exception):
    pass


def new_member_id() -> str:
    return uuid.uuid4().hex


def clean_name(name: Any, fallback: str) -> str:
    """Letters, digits, spaces and - _ ' . only; collapsed; at most NAME_MAX characters."""
    text = re.sub(r"[^\w '\-.]", "", str(name or ""), flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip()[:NAME_MAX].strip()
    return text or fallback


def body_for(index: int) -> str:
    return "PlayerBody" if index == 0 else f"PlayerBody{index + 1}"


def inventory_for(index: int) -> str:
    return "Inventory" if index == 0 else f"Inventory{index + 1}"


def ensure_members(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The member list, created with the host on first use (sessions saved before multiplayer too)."""
    members = entry.get("members")
    if not isinstance(members, list) or not members:
        members = [{"member_id": new_member_id(), "name": HOST_DEFAULT_NAME, "body": body_for(0),
                    "inventory": inventory_for(0), "host": True}]
        entry["members"] = members
    return members


def find_member(entry: Dict[str, Any], member_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The member with this id. No id means the host (old single-player clients)."""
    members = ensure_members(entry)
    if not member_id:
        return members[0]
    return next((m for m in members if m.get("member_id") == member_id), None)


def body_name_for(name: str, taken: Any = ()) -> str:
    """The body name the join note asks the model to use: the player's name with only letters,
    numbers and underscores, made unique among the room's objects. Only the model creates it."""
    base = re.sub(r"[^A-Za-z0-9_]", "", str(name or "").replace(" ", "_")).strip("_")[:NAME_MAX]
    if not base or base[0].isdigit() or base.lower().startswith("playerbody") or base.lower().startswith("inventory"):
        base = "Player_" + base if base else "Player"
    taken = set(taken or ())
    out, n = base, 2
    while out in taken:
        out = f"{base}_{n}"
        n += 1
    return out


def add_member(entry: Dict[str, Any], name: Any, taken_objects: Any = ()) -> Dict[str, Any]:
    members = ensure_members(entry)
    if len(members) >= MAX_MEMBERS:
        raise MembersFull(f"This session already has {len(members)} players.")
    index = len(members)
    taken = {m.get("name") for m in members}
    nice = clean_name(name, f"Player {index + 1}")
    if nice in taken:
        nice = f"{nice} {index + 1}"[:NAME_MAX]
    used = set(taken_objects or ()) | {m.get("body") for m in members} | {m.get("inventory") for m in members}
    body = body_name_for(nice, used)
    inventory = body_name_for(f"{body}_Inventory", used | {body})
    member = {"member_id": new_member_id(), "name": nice, "body": body,
              "inventory": inventory, "host": False}
    members.append(member)
    return member


def remove_member(entry: Dict[str, Any], member_id: str) -> Optional[Dict[str, Any]]:
    """Drop a member and free their slot; never the last one (the session ends instead). When the host
    leaves, the role passes to the longest-connected remaining member (members are in join order)."""
    members = ensure_members(entry)
    if len(members) < 2:
        return None
    for i, m in enumerate(members):
        if m.get("member_id") == member_id:
            left = members.pop(i)
            if left.get("host"):
                for other in members:
                    other["host"] = False
                members[0]["host"] = True
            return left
    return None


def is_multiplayer(entry: Dict[str, Any]) -> bool:
    """More than one player, or a session that has been shared (it stays multiplayer for the run)."""
    members = entry.get("members")
    return isinstance(members, list) and (len(members) > 1 or bool(entry.get("shared")))


def public_members(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"name": m.get("name", ""), "body": m.get("body", ""), "host": bool(m.get("host"))}
            for m in (entry.get("members") or [])]


def party(members: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """What the prompt needs about the players (no ids)."""
    return [{"name": m.get("name", ""), "body": m.get("body", ""), "inventory": m.get("inventory", "")}
            for m in members]


def merged_command(members: List[Dict[str, Any]], pending: Dict[str, str], chain_pending: str = "",
                   steps: Optional[Dict[str, str]] = None) -> str:
    """One line per player, in member order: "Name (Body): command". A player who sent nothing
    continues their own queued steps (held by the server), else waits."""
    steps = steps or {}
    lines = []
    for m in members:
        cmd = (pending.get(m.get("member_id")) or "").strip()
        if not cmd:
            cmd = (steps.get(m.get("member_id")) or "").strip() or "wait"
        lines.append(f"{m.get('name')} ({m.get('body')}): {cmd}")
    text = "\n".join(lines)
    if chain_pending and not steps:
        text += ("\nUnfinished actions from the previous tick, for any player above who sent no new "
                 f"command: {chain_pending}")
    return text


def split_steps(members: List[Dict[str, Any]], next_actions: str) -> Dict[str, str]:
    """Each player's own queued steps from the model's Next Actions ("Name: steps" lines), by member id.
    A single unnamed line belongs to the only player who could have it: the one who acted alone."""
    out: Dict[str, str] = {}
    text = str(next_actions or "").strip()
    if not text:
        return out
    for m in members:
        line = suggestion_for(m, text)
        if line and not _NOTHING_LEFT_RE.match(line):
            out[m["member_id"]] = line
    return out


# A Next Actions line that says the player has nothing left ("(none - the action is resolved)").
_NOTHING_LEFT_RE = re.compile(r"^\W*(none|nothing|n/a|no further|no remaining)\b", re.IGNORECASE)


_CONTROLLED_RE = re.compile(r"ControlledBy\s*:\s*([^;,()\n]+)", re.IGNORECASE)


def controlled_by(state: Any) -> str:
    """The player named in a state's "ControlledBy: <name>" ("" when none)."""
    m = _CONTROLLED_RE.search(str(state or ""))
    return m.group(1).strip().rstrip(".") if m else ""


def with_controller(state: Any, name: str) -> str:
    """The state with "ControlledBy: <name>" set (replaced, or appended)."""
    text = str(state or "").strip()
    if _CONTROLLED_RE.search(text):
        return _CONTROLLED_RE.sub(f"ControlledBy: {name}", text, count=1)
    return f"{text}; ControlledBy: {name}" if text else f"ControlledBy: {name}"


def without_controller(state: Any) -> str:
    text = _CONTROLLED_RE.sub("", str(state or ""))
    return re.sub(r"\s*;\s*;\s*", "; ", text).strip().strip(";").strip()


def find_body(objects: Dict[str, Any], name: str) -> str:
    """The object whose state says ControlledBy <name> ("" when none)."""
    want = str(name or "").strip().lower()
    if not want or not isinstance(objects, dict):
        return ""
    for key, obj in objects.items():
        if isinstance(obj, dict) and controlled_by(obj.get("state", "")).lower() == want:
            return key
    return ""


def level_body_key(objects: Dict[str, Any]) -> str:
    """The level's own player body: the object with a ControlledBy state, else PlayerBody (older levels)."""
    if not isinstance(objects, dict):
        return ""
    for key, obj in objects.items():
        if isinstance(obj, dict) and controlled_by(obj.get("state", "")):
            return key
    return "PlayerBody" if "PlayerBody" in objects else ""


def starting_states(level: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The starting body and inventory states of the level file's own player (no ControlledBy)."""
    objects = (level or {}).get("Objects") or {}
    body = level_body_key(objects)
    body_state = without_controller((objects.get(body) or {}).get("state", "")) if body else ""
    inv = objects.get("Inventory") or {}
    return {"body": body_state, "inventory": str(inv.get("state", "")) if isinstance(inv, dict) else ""}


def join_note(name: str, body: str, inventory: str, host_body: str = "PlayerBody",
              start: Optional[Dict[str, str]] = None) -> str:
    start = start or {}
    exact = ""
    if start.get("body"):
        exact = (f" Create their body {body} with exactly this state: {start['body']}; ControlledBy: {name}. "
                 f"Create their inventory {inventory} with exactly this state: {start.get('inventory') or '[]'}.")
    else:
        exact = (f" Create their body {body} (its state includes RigidBody and ControlledBy: {name}) with its "
                 f"own health, and their own inventory object {inventory}.")
    return (
        f"{name} joins.{exact} Put the body on a free floor tile next to {host_body}. Name each new "
        "player's body after that player, using only letters, numbers and underscores. From now on "
        "every command is prefixed with the acting player's name and body."
    )


def rename_note(old: str, new: str, old_body: str, old_inventory: str, body: str, inventory: str) -> str:
    """A player changed their name: the model renames their body and inventory (no code renaming)."""
    return (
        f"{old} is now called {new}. Rename their body and inventory to {new}. Remove {old_body} and "
        f"{old_inventory} entirely and create {body} and {inventory} in their place, with the same contents, "
        f"the body's state saying ControlledBy: {new}."
    )


def suggestion_for(member: Dict[str, Any], next_actions: str) -> str:
    """This player's own line of the model's Next Actions ("Name: steps"). Empty when the model
    wrote no line for them (a shared line is never shown, it could mention another player)."""
    name = str(member.get("name") or "").strip()
    if not name or not next_actions:
        return ""
    pattern = re.compile(r"^\s*(?:[-*\u2022]\s*)?" + re.escape(name) + r"\s*(?:\([^)]*\))?\s*:\s*(.+?)\s*$",
                         re.IGNORECASE)
    for line in str(next_actions).splitlines():
        m = pattern.match(line)
        if m:
            return m.group(1).strip()
    return ""


def leave_note(name: str, body: str = "", inventory: str = "") -> str:
    return f"{name} has left. Mention it and remove their body."


def remove_note(key: str, reason: str) -> str:
    return f"Remove {key} entirely: {reason}."


def replaced_note(players: List[Dict[str, str]]) -> str:
    bodies = ", ".join(f"{p['body']} ({p['name']}, inventory {p['inventory']})" for p in players)
    return (
        "The designer replaced this scene. Make sure every player body is on its own free floor tile, "
        f"each with its own inventory object and health: {bodies}."
    )


def multiplayer_rules(players: List[Dict[str, str]]) -> str:
    """The engine's multiplayer prompt section, used only when more than one player is in the session."""
    who = "; ".join(f"{p['name']} controls {p['body']} (inventory {p['inventory']})" for p in players)
    return (
        f"Multiplayer: {len(players)} players share this world. {who}. Each line of the Command "
        "starts with the acting player's name and body; a player controls only their own body, and a "
        "line that says wait means that body holds still. Player View describes what happens to every "
        "player in the third person, naming each player by name (for example \u201cAna opens the chest; Bo waits by the door\u201d), never as \u201cyou\u201d. Show players by their names only, never by body or object names such as PlayerBody: the health line lists each player by name (for example \u201cHealth: Ana 20/20, Bo 10/10\u201d), and each inventory line uses the player's name (for example \u201cAna's inventory now has: pebble\u201d), never \u201cyour\u201d. When one player "
        "takes an exit to another level, both player bodies go to the next room together: put every "
        "player body and every player's inventory in PersistencyKeys and name them in MessageToNewLevel. "
        "When several players act in the same tick, use the first RandomData number to choose who acts "
        "first: divide it by the number of players and take the remainder, where 0 is the first player "
        "listed under Command, 1 the second, and so on. The other players follow in listed order. "
        "Resolve each player's action fully before the next one. Under Next Actions, write each "
        "player's remaining steps on their own line that starts with that player's name and a colon "
        "(for example \u201cAna: open the chest\u201d), and leave out any player who has nothing left; "
        "a line never mentions another player's actions."
    )
