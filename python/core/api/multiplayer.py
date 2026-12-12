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
# Seconds a pending command waits for the other players before the tick runs anyway.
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


def add_member(entry: Dict[str, Any], name: Any) -> Dict[str, Any]:
    members = ensure_members(entry)
    if len(members) >= MAX_MEMBERS:
        raise MembersFull(f"This session already has {len(members)} players.")
    index = len(members)
    taken = {m.get("name") for m in members}
    nice = clean_name(name, f"Player {index + 1}")
    if nice in taken:
        nice = f"{nice} {index + 1}"[:NAME_MAX]
    member = {"member_id": new_member_id(), "name": nice, "body": body_for(index),
              "inventory": inventory_for(index), "host": False}
    members.append(member)
    return member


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


def merged_command(members: List[Dict[str, Any]], pending: Dict[str, str], chain_pending: str = "") -> str:
    """One line per player, in member order: "Name (Body): command". No command means wait."""
    lines = [f"{m.get('name')} ({m.get('body')}): {(pending.get(m.get('member_id')) or 'wait').strip()}"
             for m in members]
    text = "\n".join(lines)
    if chain_pending:
        text += ("\nUnfinished actions from the previous tick, for any player above who sent no new "
                 f"command: {chain_pending}")
    return text


def join_note(name: str, body: str, inventory: str, host_body: str = "PlayerBody") -> str:
    return (
        f"{name} has joined as {body}. Add {body} (a second player body whose state includes RigidBody) "
        f"on a free floor tile next to {host_body}, with its own inventory object {inventory} and its "
        "own health. From now on every command is prefixed with the acting player's name and body."
    )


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
        "player in the third person, naming each player by name (for example \u201cAna opens the chest; Bo waits by the door\u201d), never as \u201cyou\u201d. Show players by their names only, never by body or object names such as PlayerBody or PlayerBody2: the health line lists each player by name (for example \u201cHealth: Ana 20/20, Bo 10/10\u201d), and each inventory line uses the player's name (for example \u201cAna's inventory now has: pebble\u201d), never \u201cyour\u201d. When one player "
        "takes an exit to another level, both player bodies go to the next room together: put every "
        "player body and every player's inventory in PersistencyKeys and name them in MessageToNewLevel."
    )
