"""Persistent shared-world rooms: opt-in via level JSON, no hardcoded scene names."""

from __future__ import annotations

import copy
import os
import random
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.api import multiplayer as mp
from core.domain.players import level_body_key, player_body_keys
from core.engine.session import GameSession
from core.persistence.world_store import RESUME_ALPHABET, WorldStore, get_world_store

HISTORY_WINDOW = 10
DEFAULT_RESET_SECONDS = 900
ENTRY_FALLBACK_ROOM = "10_oakhaven_square"
MAX_ROOM_PLAYERS = int(os.getenv("PERSISTENT_WORLD_MAX_PLAYERS", "8"))


def persistent_world_config(level: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The level's PersistentWorld block, or None when the scene is a private session."""
    if not isinstance(level, dict):
        return None
    raw = level.get("PersistentWorld")
    if not isinstance(raw, dict):
        return None
    world = str(raw.get("world") or "").strip()
    if not world:
        return None
    cfg: Dict[str, Any] = {"world": world}
    if "reset_after_empty_seconds" in raw and raw.get("reset_after_empty_seconds") is not None:
        try:
            cfg["reset_after_empty_seconds"] = max(0, int(raw["reset_after_empty_seconds"]))
        except (TypeError, ValueError):
            pass
    return cfg


def strip_persistent_world(data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Drop PersistentWorld from client-supplied level JSON. Mutates and returns data."""
    if isinstance(data, dict):
        data.pop("PersistentWorld", None)
        data.pop("persistent_world", None)
    return data


def trusted_builtin_level(repo: Any, level_name: str) -> Optional[Dict[str, Any]]:
    """A level loaded from the server's published python/levels/*.json files, else None.

    Client overlays, editor drafts, and archive files are not trusted sources.
    """
    name = GameSession.normalize_level_stem(level_name)
    if not name or repo is None:
        return None
    published = getattr(repo, "levels", None)
    if not isinstance(published, dict) or name not in published:
        return None
    level = repo.get_level(name)
    return level if isinstance(level, dict) else None


def trusted_persistent_world_config(repo: Any, level_name: str) -> Optional[Dict[str, Any]]:
    """PersistentWorld is honored only for built-in levels from the trusted levels directory."""
    return persistent_world_config(trusted_builtin_level(repo, level_name))


def reset_after_empty_seconds(cfg: Optional[Dict[str, Any]]) -> Optional[int]:
    """Seconds a resettable room may sit empty. Env PERSISTENT_ROOM_RESET_SECONDS overrides."""
    if not cfg or "reset_after_empty_seconds" not in cfg:
        return None
    env = (os.getenv("PERSISTENT_ROOM_RESET_SECONDS") or "").strip()
    if env:
        try:
            return max(0, int(env))
        except ValueError:
            pass
    return int(cfg["reset_after_empty_seconds"])


def should_reset_room(
    room: Optional[Dict[str, Any]],
    cfg: Optional[Dict[str, Any]],
    *,
    now: Optional[float] = None,
    occupied: bool = False,
) -> bool:
    """True when a resettable room has been empty for at least the cooldown."""
    if occupied or not room:
        return False
    seconds = reset_after_empty_seconds(cfg)
    if seconds is None:
        return False
    last_empty = room.get("last_empty_at")
    if last_empty is None:
        return False
    return (now if now is not None else time.time()) - float(last_empty) >= seconds


def new_player_token() -> str:
    return uuid.uuid4().hex


def new_resume_code(world_id: str, store: Optional[WorldStore] = None) -> str:
    prefix = re.sub(r"[^A-Za-z]", "", world_id or "WLD")[:3].upper() or "WLD"
    db = store or get_world_store()
    for _ in range(64):
        tail = "".join(random.choice(RESUME_ALPHABET) for _ in range(4))
        code = f"{prefix}-{tail}"
        if not db.resume_code_taken(code):
            return code
    return f"{prefix}-{uuid.uuid4().hex[:4].upper()}"


def room_session_id(world_id: str, room_id: str) -> str:
    safe_world = re.sub(r"[^A-Za-z0-9_-]", "", world_id)[:32]
    safe_room = re.sub(r"[^A-Za-z0-9_-]", "", room_id)[:32]
    return f"pw-{safe_world}-{safe_room}"


def snapshot_room(session: GameSession, history: Optional[List[Any]] = None) -> Dict[str, Any]:
    snap = session.get_level_editor_snapshot()
    snap["states"] = copy.deepcopy(session.current_states)
    if history is not None:
        snap["history"] = list(history)[-HISTORY_WINDOW:]
    return snap


def apply_room_snapshot(session: GameSession, room_id: str, level: Dict[str, Any]) -> None:
    session.current_level_name = GameSession.normalize_level_stem(room_id)
    session.current_objects = copy.deepcopy(level.get("Objects") or {})
    session.current_grid = copy.deepcopy(level.get("Grid") or [])
    session.current_behaviors = copy.deepcopy(level.get("Behaviors") or {})
    session._initial_behaviors = copy.deepcopy(session.current_behaviors)
    states = level.get("states")
    if isinstance(states, dict) and states:
        session.current_states = copy.deepcopy(states)
    else:
        session.current_states = session._extract_states_from_objects(session.current_objects)
    session._level_initial_message = str(level.get("InitialMessage") or "")
    session._level_player_instructions = str(level.get("PlayerInstructions") or "")
    session._level_entrypoint = bool(level.get("Entrypoint", False))
    session._set_prompt_program(level)
    session.hold_shared_transition = True
    session.persistent_shared_room = True


def trim_history(history: Optional[List[Any]]) -> List[Any]:
    items = list(history or [])
    return items[-HISTORY_WINDOW:]


def append_history(history: Optional[List[Any]], command: str, player_view: str) -> List[Any]:
    items = list(history or [])
    items.append({"command": command, "player_view": player_view, "at": time.time()})
    return trim_history(items)


def cell_names(cell: Any) -> List[str]:
    if not isinstance(cell, str):
        return []
    return [part.strip() for part in cell.split(";") if part.strip()]


def body_on_grid(grid: List[List[Any]], body: str) -> bool:
    for row in grid or []:
        if not isinstance(row, list):
            continue
        for cell in row:
            if body in cell_names(cell):
                return True
    return False


def remove_body_from_grid(grid: List[List[Any]], body: str) -> List[List[Any]]:
    out = copy.deepcopy(grid or [])
    for y, row in enumerate(out):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            names = [n for n in cell_names(cell) if n != body]
            out[y][x] = ";".join(names)
    return out


def body_tile(grid: List[List[Any]], body: str) -> Optional[Tuple[int, int]]:
    """Grid coordinates of `body`, or None when it is not on the grid."""
    for y, row in enumerate(grid or []):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            if body in cell_names(cell):
                return (y, x)
    return None


def _floor_like(names: List[str]) -> bool:
    return any(
        "floor" in n.lower() or "cobble" in n.lower() or "grass" in n.lower() or "road" in n.lower()
        for n in names
    )


def find_open_tile(
    session: GameSession,
    *,
    ignore_body: str = "",
    near: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[int, int]]:
    """A walkable tile with no other player body or solid object. Prefer cells near spawn."""
    objects = session.current_objects or {}
    occupied_bodies = set(player_body_keys(objects, on_grid_only=True))
    if ignore_body:
        occupied_bodies.discard(ignore_body)
    grid = session.current_grid or []
    spawn = near if near is not None else getattr(session, "persistent_spawn_tile", None)
    candidates: List[Tuple[int, int, int, int]] = []
    fallback: Optional[Tuple[int, int]] = None
    for y, row in enumerate(grid):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            names = cell_names(cell)
            if not names:
                continue
            if any(n in occupied_bodies for n in names):
                continue
            blocked = False
            for n in names:
                obj = objects.get(n) if isinstance(objects.get(n), dict) else {}
                state = str((obj or {}).get("state") or "").lower()
                if "rigidbody" in state.replace(" ", "") and n not in occupied_bodies:
                    blocked = True
                    break
                if n.lower() in ("wall", "townwall", "palisade"):
                    blocked = True
                    break
            if blocked:
                continue
            floor = 0 if _floor_like(names) else 1
            if spawn is not None:
                dist = abs(y - int(spawn[0])) + abs(x - int(spawn[1]))
            else:
                dist = y * 1000 + x
            candidates.append((floor, dist, y, x))
            if fallback is None:
                fallback = (y, x)
    if candidates:
        candidates.sort()
        return (candidates[0][2], candidates[0][3])
    return fallback


def place_body(session: GameSession, body: str, tile: Optional[Tuple[int, int]] = None) -> None:
    session.current_grid = remove_body_from_grid(session.current_grid, body)
    spot = tile or find_open_tile(session, ignore_body=body)
    if spot is None:
        return
    y, x = spot
    if y < 0 or y >= len(session.current_grid) or x < 0 or x >= len(session.current_grid[y]):
        return
    # Never stack onto another live player body; pick a different open cell instead.
    others = set(player_body_keys(session.current_objects or {}, on_grid_only=True))
    others.discard(body)
    names = cell_names(session.current_grid[y][x])
    if any(n in others for n in names):
        spot = find_open_tile(session, ignore_body=body)
        if spot is None:
            return
        y, x = spot
        if y < 0 or y >= len(session.current_grid) or x < 0 or x >= len(session.current_grid[y]):
            return
        names = cell_names(session.current_grid[y][x])
        if any(n in others for n in names):
            return
    if body not in names:
        names.append(body)
    session.current_grid[y][x] = ";".join(names)


def extract_player_from_room(
    session: GameSession,
    *,
    body: str,
    inventory: str,
    display_name: str,
) -> Dict[str, Any]:
    objects = session.current_objects or {}
    body_obj = objects.get(body) if isinstance(objects.get(body), dict) else {}
    inv_obj = objects.get(inventory) if isinstance(objects.get(inventory), dict) else {}
    inv_state = inv_obj.get("state", "[]") if inv_obj else "[]"
    inventory_value: Any = inv_state
    if isinstance(inv_state, str):
        try:
            import json

            inventory_value = json.loads(inv_state)
        except Exception:
            inventory_value = inv_state
    hotkey_class = ""
    state = str((body_obj or {}).get("state") or session.current_states.get(body) or "")
    m = re.search(r"Class:\s*([^;]+)", state)
    if m:
        hotkey_class = m.group(1).strip()
    return {
        "body": body,
        "inventory_key": inventory,
        "body_state": state,
        "sprite_description": str((body_obj or {}).get("sprite_description") or ""),
        "inventory": inventory_value,
        "hotkey_class": hotkey_class,
        "display_name": display_name,
        "body_object": copy.deepcopy(body_obj) if body_obj else {},
        "inventory_object": copy.deepcopy(inv_obj) if inv_obj else {},
    }


def remove_player_from_room(session: GameSession, body: str, inventory: str = "") -> None:
    session.current_grid = remove_body_from_grid(session.current_grid, body)
    if body in session.current_objects:
        session.current_objects.pop(body, None)
        session.current_states.pop(body, None)
    if inventory and inventory in session.current_objects:
        session.current_objects.pop(inventory, None)
        session.current_states.pop(inventory, None)


def inventory_key_for_body(body: str) -> str:
    """Starter bodies keep Inventory; later joiners use {body}_Inventory."""
    return "Inventory" if body == "Player_1" else f"{body}_Inventory"


def strip_unoccupied_player_bodies(session: GameSession, keep_bodies: Optional[set] = None) -> List[str]:
    """Drop leftover player bodies (and their inventories) that no live occupant owns."""
    keep = set(keep_bodies or [])
    objects = session.current_objects or {}
    removed: List[str] = []
    for body in list(player_body_keys(objects, on_grid_only=False)):
        if body in keep:
            continue
        inv = inventory_key_for_body(body)
        if inv not in (session.current_objects or {}):
            inv = ""
        remove_player_from_room(session, body, inv)
        removed.append(body)
    leftover = session.current_objects or {}
    keep_inventories = {inventory_key_for_body(body) for body in keep}
    for key in list(leftover):
        if key in keep_inventories:
            continue
        if key == "Inventory" or str(key).endswith("_Inventory"):
            session.current_objects.pop(key, None)
            session.current_states.pop(key, None)
    return removed


def entrypoint_inventory_state(repo: Any, world_id: str) -> str:
    """Starter Inventory.state from this world's Entrypoint scene, else the fallback room."""
    published = getattr(repo, "levels", None)
    names = list(published) if isinstance(published, dict) else []
    for name in names:
        level = trusted_builtin_level(repo, name)
        cfg = persistent_world_config(level)
        if cfg and cfg.get("world") == world_id and isinstance(level, dict) and level.get("Entrypoint"):
            inv = (level.get("Objects") or {}).get("Inventory")
            if isinstance(inv, dict) and inv.get("state"):
                return str(inv.get("state"))
    fallback = trusted_builtin_level(repo, ENTRY_FALLBACK_ROOM) or {}
    inv = (fallback.get("Objects") or {}).get("Inventory") if isinstance(fallback, dict) else {}
    if isinstance(inv, dict) and inv.get("state"):
        return str(inv.get("state"))
    return "[]"


def snapshot_other_players(session: GameSession, arriver_body: str) -> Dict[str, Any]:
    """Bodies, inventories, and tiles of every player already in the room except the arriver."""
    objects = session.current_objects or {}
    snap: Dict[str, Any] = {"bodies": {}, "inventories": {}}
    for body in player_body_keys(objects, on_grid_only=False):
        if body == arriver_body:
            continue
        inv = inventory_key_for_body(body)
        snap["bodies"][body] = {
            "object": copy.deepcopy(objects.get(body)) if isinstance(objects.get(body), dict) else None,
            "state": (session.current_states or {}).get(body),
            "tile": body_tile(session.current_grid, body),
        }
        if inv in objects:
            snap["inventories"][inv] = {
                "object": copy.deepcopy(objects.get(inv)),
                "state": (session.current_states or {}).get(inv),
            }
    return snap


def restore_other_players(session: GameSession, snapshot: Dict[str, Any]) -> None:
    """Put other occupants back exactly where they were before an arrival delta."""
    for inv, info in (snapshot.get("inventories") or {}).items():
        if info.get("object") is not None:
            session.current_objects[inv] = copy.deepcopy(info["object"])
        if info.get("state") is not None:
            session.current_states[inv] = info["state"]
    for body, info in (snapshot.get("bodies") or {}).items():
        if info.get("object") is not None:
            session.current_objects[body] = copy.deepcopy(info["object"])
        if info.get("state") is not None:
            session.current_states[body] = info["state"]
        session.current_grid = remove_body_from_grid(session.current_grid, body)
        tile = info.get("tile")
        if tile is not None:
            place_body(session, body, tile)


def spawn_player_in_room(
    session: GameSession,
    *,
    display_name: str,
    body: str,
    inventory: str,
    body_state: str = "",
    sprite_description: str = "",
    inventory_state: Any = None,
    template: Optional[Dict[str, Any]] = None,
    starter_inventory: Optional[str] = None,
) -> None:
    """Put this player's body and inventory into the live room on an open tile."""
    template = template or session.current_level_template() or {}
    tmpl_objects = template.get("Objects") or {}
    start_body_key = level_body_key(tmpl_objects) or "Player_1"
    start_body = tmpl_objects.get(start_body_key) if isinstance(tmpl_objects.get(start_body_key), dict) else {}
    start_inv = tmpl_objects.get("Inventory") if isinstance(tmpl_objects.get("Inventory"), dict) else {}

    state = body_state or str((start_body or {}).get("state") or "Healthy traveler (health 20/20); RigidBody")
    state = mp.with_controller(mp.without_controller(state), display_name)
    look = sprite_description or str((start_body or {}).get("sprite_description") or "traveler")
    session.current_objects[body] = {
        "z_index": int((start_body or {}).get("z_index") or 500),
        "in_grid": True,
        "state": state,
        "sprite_description": look,
    }
    session.current_states[body] = state

    if isinstance(inventory_state, list):
        import json

        inv_text = json.dumps(inventory_state, ensure_ascii=False)
    elif isinstance(inventory_state, str) and inventory_state:
        inv_text = inventory_state
    else:
        inv_text = str(starter_inventory or (start_inv or {}).get("state") or "[]")
    session.current_objects[inventory] = {
        "z_index": 0,
        "in_grid": False,
        "state": inv_text,
        "sprite_description": "",
    }
    session.current_states[inventory] = inv_text

    # Fresh rooms already drop the template starter in ensure_room. Never delete another
    # live player's body here: Browser 1 stays Player_1 when Browser 2 joins.
    place_body(session, body)


def unique_body_name(
    session: GameSession,
    display_name: str,
    members: List[Dict[str, Any]],
    extra_taken: Any = (),
    notes: Any = (),
) -> Tuple[str, str]:
    taken = mp.reserved_object_names(
        (session.current_objects or {}).keys(), members, notes, extra_taken
    )
    body = mp.body_name_for(display_name, taken)
    inventory = mp.body_name_for(f"{body}_Inventory", taken | {body})
    return body, inventory


def player_record(
    *,
    player_token: str,
    resume_code: str,
    world_id: str,
    display_name: str,
    language: str,
    current_room: str,
    extracted: Dict[str, Any],
    hotkeys: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "player_token": player_token,
        "resume_code": resume_code,
        "world_id": world_id,
        "display_name": display_name,
        "language": language,
        "current_room": current_room,
        "body_state": extracted.get("body_state") or "",
        "sprite_description": extracted.get("sprite_description") or "",
        "inventory": extracted.get("inventory") if extracted.get("inventory") is not None else [],
        "hotkeys": list(hotkeys or []),
        "hotkey_class": extracted.get("hotkey_class") or "",
        "last_seen": time.time(),
    }


def resolve_resume_room(
    saved_room: str,
    world_id: str,
    repo_get,
    *,
    fallback: str = ENTRY_FALLBACK_ROOM,
) -> str:
    room = GameSession.normalize_level_stem(saved_room or "")
    if room:
        level = repo_get(room)
        cfg = persistent_world_config(level)
        if cfg and cfg.get("world") == world_id:
            return room
    return fallback
