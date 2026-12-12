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
    """Drop a guest (never the host) and free their slot. Returns the member, or None."""
    members = ensure_members(entry)
    for i, m in enumerate(members):
        if m.get("member_id") == member_id and not m.get("host"):
            return members.pop(i)
    return None


def is_multiplayer(entry: Dict[str, Any]) -> bool:
    members = entry.get("members")
    return isinstance(members, list) and len(members) > 1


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
        if line:
            out[m["member_id"]] = line
    return out


def join_note(name: str, body: str, inventory: str, host_body: str = "PlayerBody") -> str:
    return (
        f"{name} has joined. Add a player body for {name} (its state includes RigidBody) on a free floor "
        f"tile next to {host_body}, with its own inventory object {inventory} and its own health. Name "
        "each new player's body after that player, using only letters, numbers and underscores: this "
        f"one is {body}. From now on every command is prefixed with the acting player's name and body."
    )


def rename_note(old: str, new: str, old_body: str, old_inventory: str, body: str, inventory: str) -> str:
    """A guest changed their name: the model renames their body and inventory (no code renaming)."""
    return (
        f"{old} is now called {new}. Rename their body and inventory to {new}. "
        f"Their body is {old_body} and their inventory {old_inventory}: use {body} for the body and "
        f"{inventory} for the inventory (letters, numbers and underscores only)."
    )


def renamed_host_note(old: str, new: str) -> str:
    """The host's body stays PlayerBody (the rooms' rules use it): only the name changes."""
    return f"{old} is now called {new}. Their body keeps its name; use {new} in the story."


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


def leave_note(name: str, body: str) -> str:
    return f"{name} has left. Remove their body ({body})."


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
