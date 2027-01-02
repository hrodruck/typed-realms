"""Live shared-world rooms: hydrate, join, checkpoint, transition, hibernate."""

from __future__ import annotations

from pathlib import Path

import asyncio
import copy
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.api import hotkeys as hk
from core.api import multiplayer as mp
from core.api.language import normalize_language
from core.api.persistent_world import (
    ENTRY_FALLBACK_ROOM,
    MAX_ROOM_PLAYERS,
    append_history,
    apply_room_snapshot,
    body_tile,
    entrypoint_inventory_state,
    extract_player_from_room,
    inventory_key_for_body,
    world_entrypoint_room,
    new_player_token,
    new_private_world_id,
    place_body_on_authored_tile,
    new_resume_code,
    player_record,
    remove_body_from_grid,
    remove_player_from_room,
    realm_template_world,
    resolve_resume_room,
    room_session_id,
    should_reset_room,
    snapshot_room,
    spawn_player_in_room,
    strip_unoccupied_player_bodies,
    trusted_builtin_level,
    trusted_persistent_world_config,
    unique_body_name,
)
from core.engine import GameSession, TurnOrchestrator
from core.persistence.world_store import (
    DuplicateDisplayNameError,
    WorldStore,
    display_name_taken_message,
    get_world_store,
    normalize_display_name,
)

# (world_id, room_id) -> room session id
_ROOM_SIDS: Dict[Tuple[str, str], str] = {}
# room session id -> live entry
_ROOM_ENTRIES: Dict[str, Dict[str, Any]] = {}
# room session id -> player session ids currently in the room
_OCCUPANTS: Dict[str, List[str]] = {}
# player session id -> persistent identity
_PLAYERS: Dict[str, Dict[str, Any]] = {}
# player session id -> that player's live entry (holds their current member body/inventory)
_PLAYER_ENTRIES: Dict[str, Dict[str, Any]] = {}
# World-wide monotonic version so every occupant (and a player changing rooms) sees a
# strictly newer world_version than the last state their client applied.
_WORLD_VERSION = 0
_WORLD_VERSION_READY = False
# Empty-room event wakes: one continuation loop per live room.
EMPTY_ROOM_CONTINUE_INTERVAL_S = 3.0
EMPTY_ROOM_CONTINUE_MAX_TICKS = 10
_EMPTY_CONTINUE_GEN: Dict[str, int] = {}
_EMPTY_CONTINUE_TASKS: Dict[str, asyncio.Task] = {}


def _seed_world_version(store: Optional[WorldStore] = None) -> int:
    """Keep world_version ahead of any value a client or restored session already saw."""
    global _WORLD_VERSION, _WORLD_VERSION_READY
    stored = 0
    try:
        stored = int(_store(store).get_world_version() or 0)
    except Exception:
        stored = 0
    now_ms = int(time.time() * 1000)
    _WORLD_VERSION = max(int(_WORLD_VERSION), stored, now_ms)
    try:
        _store(store).set_world_version(_WORLD_VERSION)
    except Exception:
        pass
    _WORLD_VERSION_READY = True
    return _WORLD_VERSION


def reset_runtime() -> None:
    global _WORLD_VERSION, _WORLD_VERSION_READY
    for room_sid in list(_EMPTY_CONTINUE_TASKS):
        cancel_empty_room_continuation(room_sid)
    _EMPTY_CONTINUE_GEN.clear()
    _EMPTY_CONTINUE_TASKS.clear()
    _ROOM_SIDS.clear()
    _ROOM_ENTRIES.clear()
    _OCCUPANTS.clear()
    _PLAYERS.clear()
    _PLAYER_ENTRIES.clear()
    _WORLD_VERSION = 0
    _WORLD_VERSION_READY = False


def world_version() -> int:
    if not _WORLD_VERSION_READY:
        _seed_world_version()
    return int(_WORLD_VERSION)


def bump_world_version() -> int:
    """Advance the shared persistent-world version after any room mutation."""
    global _WORLD_VERSION
    if not _WORLD_VERSION_READY:
        _seed_world_version()
    _WORLD_VERSION += 1
    try:
        _store().set_world_version(_WORLD_VERSION)
    except Exception:
        pass
    return _WORLD_VERSION


def player_meta(session_id: str) -> Optional[Dict[str, Any]]:
    return _PLAYERS.get(session_id)


def is_persistent_session(entry: Optional[Dict[str, Any]]) -> bool:
    return bool(entry and entry.get("persistent"))


def room_entry_for(session_id: str) -> Optional[Dict[str, Any]]:
    meta = _PLAYERS.get(session_id)
    if not meta:
        return None
    return _ROOM_ENTRIES.get(meta.get("room_session_id") or "")


def live_room_entry(room_sid: str) -> Optional[Dict[str, Any]]:
    return _ROOM_ENTRIES.get(room_sid or "")


def is_room_session_id(session_id: str) -> bool:
    return bool(session_id) and session_id in _ROOM_ENTRIES


def occupants(room_sid: str) -> List[str]:
    return list(_OCCUPANTS.get(room_sid) or [])


def room_sid_of(session_id: str, entry: Optional[Dict[str, Any]] = None) -> str:
    """Shared room session id for a persistent player, else the session id itself."""
    meta = None
    if isinstance(entry, dict):
        meta = entry.get("persistent")
    if not isinstance(meta, dict) or not meta:
        meta = _PLAYERS.get(session_id)
    room_sid = str((meta or {}).get("room_session_id") or "")
    if room_sid:
        return room_sid
    if session_id in _ROOM_ENTRIES:
        return session_id
    return session_id


def room_entry_of(entry: Optional[Dict[str, Any]], session_id: str = "") -> Optional[Dict[str, Any]]:
    """The shared room entry for a persistent player, else the session entry itself."""
    if not entry:
        return entry
    if entry.get("persistent_room"):
        return entry
    meta = entry.get("persistent") if isinstance(entry.get("persistent"), dict) else None
    if not meta and session_id:
        meta = _PLAYERS.get(session_id)
    if isinstance(meta, dict) and meta:
        room = _ROOM_ENTRIES.get(str(meta.get("room_session_id") or ""))
        if room is not None:
            return room
        if session_id:
            room = room_entry_for(session_id)
            if room is not None:
                return room
    return entry


def occupant_members(
    room_sid: str,
    session_lookup: Callable[[str], Optional[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Live member dicts for every occupant currently in this persistent room."""
    members: List[Dict[str, Any]] = []
    for sid in occupants(room_sid):
        other = session_lookup(sid)
        if other is not None:
            members.extend(mp.ensure_members(other))
    return members


def occupant_entries(
    room_sid: str,
    session_lookup: Callable[[str], Optional[Dict[str, Any]]],
) -> List[Tuple[str, Dict[str, Any]]]:
    out: List[Tuple[str, Dict[str, Any]]] = []
    for sid in occupants(room_sid):
        other = session_lookup(sid)
        if other is not None:
            out.append((sid, other))
    return out


def live_sessions_for_identity(*, player_token: str = "", resume_code: str = "") -> List[str]:
    """Player session ids currently bound to this token or resume code."""
    token = (player_token or "").strip()
    code = (resume_code or "").strip().upper()
    found: List[str] = []
    for sid, meta in _PLAYERS.items():
        if token and str(meta.get("player_token") or "") == token:
            found.append(sid)
        elif code and str(meta.get("resume_code") or "").upper() == code:
            found.append(sid)
    return found


def occupant_bodies(room_sid: str, body_for_session: Optional[Callable[[str], str]] = None) -> set:
    keep = set()
    for sid in occupants(room_sid):
        body = ""
        if body_for_session is not None:
            body = str(body_for_session(sid) or "")
        if body:
            keep.add(body)
    return keep


def _store(store: Optional[WorldStore] = None) -> WorldStore:
    return store or get_world_store()


def _history(room_sid: str) -> List[Any]:
    entry = _ROOM_ENTRIES.get(room_sid) or {}
    return list(entry.get("room_history") or [])


def checkpoint_room(world_id: str, room_id: str, *, empty: bool = False, store: Optional[WorldStore] = None) -> None:
    db = _store(store)
    sid = _ROOM_SIDS.get((world_id, room_id))
    entry = _ROOM_ENTRIES.get(sid or "")
    if not entry:
        return
    session: GameSession = entry["session"]
    history = _history(sid)
    last_empty = time.time() if empty else None
    clock = getattr(session, "world_clock", None)
    if empty and clock is not None and clock.get("empty_since") is not None:
        # Keep an unreported gap if the room is saved again before its catch-up tick.
        last_empty = clock["empty_since"]
    db.save_room(world_id, room_id, snapshot_room(session, history), history, last_empty_at=last_empty)
    if not empty:
        db.clear_room_empty(world_id, room_id)


def save_player_from_room(
    session_id: str,
    entry: Dict[str, Any],
    *,
    store: Optional[WorldStore] = None,
) -> None:
    meta = entry.get("persistent") or _PLAYERS.get(session_id)
    if not meta:
        return
    if entry.get("run_ended") and (entry.get("run_lost") or entry.get("run_won")):
        # Permadeath or win: never write the ended body back over the reset character.
        if not entry.get("character_reset") and not meta.get("character_reset"):
            reset_lost_character(meta, store=store)
            entry["character_reset"] = True
        return
    session: GameSession = entry["session"]
    member = (mp.ensure_members(entry) or [{}])[0]
    extracted = extract_player_from_room(
        session,
        body=member.get("body") or "",
        inventory=member.get("inventory") or "",
        display_name=member.get("name") or meta.get("display_name") or "Player",
    )
    record = player_record(
        player_token=meta["player_token"],
        resume_code=meta["resume_code"],
        world_id=meta["world_id"],
        display_name=member.get("name") or meta.get("display_name") or "",
        language=meta.get("language") or "English",
        current_room=meta.get("room_id") or session.current_level_name or "",
        extracted=extracted,
        hotkeys=list(hk.slots_for(member, entry)),
    )
    _store(store).save_player(record)
    meta.update({
        "display_name": record["display_name"],
        "language": record["language"],
        "room_id": record["current_room"],
    })


def _world_entry_room(world_id: str) -> str:
    """The entry room of this world's realm, read from the published level files."""
    try:
        from core.levels.repository import LevelRepository

        levels_dir = Path(__file__).resolve().parents[2] / "levels"
        return world_entrypoint_room(LevelRepository(str(levels_dir)), world_id)
    except Exception:
        return ENTRY_FALLBACK_ROOM


def is_world_shared(world_id: str, *, store: Optional[WorldStore] = None) -> bool:
    wid = str(world_id or "").strip()
    if not wid:
        return True
    return _store(store).is_world_shared(wid)


def mark_world_shared(world_id: str, *, store: Optional[WorldStore] = None) -> None:
    wid = str(world_id or "").strip()
    if not wid:
        return
    _store(store).set_world_shared(wid, True)


def drop_private_world(world_id: str, *, store: Optional[WorldStore] = None) -> None:
    """Drop a private world's live rooms and all saved room/world state."""
    wid = str(world_id or "").strip()
    if not wid:
        return
    for key in [k for k in list(_ROOM_SIDS) if k[0] == wid]:
        room_sid = _ROOM_SIDS.pop(key, None)
        if room_sid:
            stop_empty_room_continuation(room_sid)
            _ROOM_ENTRIES.pop(room_sid, None)
            _OCCUPANTS.pop(room_sid, None)
    _store(store).delete_world(wid)


def reset_lost_character(
    meta: Dict[str, Any],
    *,
    store: Optional[WorldStore] = None,
) -> None:
    """Drop an ended persistent character so the next join starts fresh at the entry room.

    In a shared world, only this player's character resets (the world stays intact).
    In a private solo world, the whole world is dropped and the player gets a fresh private world.
    """
    token = str((meta or {}).get("player_token") or "").strip()
    if not token:
        return
    db = _store(store)
    saved = db.get_player(token) or {}
    world_id = str(meta.get("world_id") or saved.get("world_id") or "")
    resume_code = str(meta.get("resume_code") or saved.get("resume_code") or "")
    if not resume_code or not world_id:
        return
    next_world_id = world_id
    if not db.is_world_shared(world_id):
        drop_private_world(world_id, store=db)
        base_world = realm_template_world(world_id)
        next_world_id = new_private_world_id(base_world, db)
        db.ensure_world(next_world_id, {"world": next_world_id, "shared": False})
        meta["world_id"] = next_world_id
    record = {
        "player_token": token,
        "resume_code": resume_code,
        "world_id": next_world_id,
        "display_name": saved.get("display_name") or meta.get("display_name") or "",
        "language": saved.get("language") or meta.get("language") or "English",
        "current_room": _world_entry_room(next_world_id),
        "body_state": "",
        "sprite_description": "",
        "inventory": None,
        "hotkeys": [],
        "hotkey_class": "",
        "last_seen": time.time(),
    }
    db.save_player(record)
    meta["character_reset"] = True


def _load_trusted_room(session: GameSession, repo: Any, room_id: str) -> bool:
    level = trusted_builtin_level(repo, room_id)
    if not level:
        return False
    session.current_level_name = GameSession.normalize_level_stem(room_id)
    session.current_objects = copy.deepcopy(level.get("Objects") or {})
    session.current_grid = copy.deepcopy(level.get("Grid") or [])
    session._initial_behaviors = copy.deepcopy(level.get("Behaviors") or {})
    session.current_behaviors = copy.deepcopy(session._initial_behaviors)
    session.current_states = session._extract_states_from_objects(session.current_objects)
    session._set_prompt_program(level)
    session._level_initial_message = str(level.get("InitialMessage") or "")
    session._level_player_instructions = str(level.get("PlayerInstructions") or "")
    session._level_entrypoint = bool(level.get("Entrypoint", False))
    session._registered_levels[session.current_level_name] = {
        k: copy.deepcopy(v) for k, v in level.items() if k != "PersistentWorld"
    }
    session.hold_shared_transition = True
    session.persistent_shared_room = True
    return True


def _reset_ticks_for(repo: Any, room_id: str) -> Optional[int]:
    """ResetTicks from the trusted level JSON: world ticks between timed resets. None: never."""
    level = trusted_builtin_level(repo, room_id) or {}
    raw = level.get("ResetTicks")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _reset_meta_key(world_id: str, room_id: str) -> str:
    return f"room_reset:{world_id}:{GameSession.normalize_level_stem(room_id)}"


def _stored_reset_boundary(db: WorldStore, world_id: str, room_id: str) -> Optional[int]:
    raw = db.get_meta(_reset_meta_key(world_id, room_id))
    try:
        return None if raw is None else int(raw)
    except ValueError:
        return None


def _player_character_keys(session: GameSession) -> List[str]:
    """Player bodies in the room plus their inventories."""
    from core.domain.players import player_body_keys

    objects = session.current_objects or {}
    keys: List[str] = []
    for body in player_body_keys(objects, on_grid_only=False):
        keys.append(body)
        for inv in (inventory_key_for_body(body), f"{body}_Inventory"):
            if inv in objects and inv not in keys:
                keys.append(inv)
    return keys


def _restore_room_keeping_characters(session: GameSession, repo: Any, room_id: str) -> None:
    """Reload the room from its level JSON, carrying every player character over unchanged.

    Bodies keep their grid cells; if a cell is now shared with something else, both stay
    there and the model resolves it.
    """
    keep = _player_character_keys(session)
    objects = session.current_objects or {}
    kept_objects = {k: copy.deepcopy(objects[k]) for k in keep if k in objects}
    kept_states = {k: copy.deepcopy(session.current_states[k]) for k in keep if k in session.current_states}
    tiles = {body: body_tile(session.current_grid, body) for body in keep}

    if not _load_trusted_room(session, repo, room_id):
        return
    from core.domain.players import level_body_key

    starter = level_body_key(session.current_objects or {})
    if starter and starter not in kept_objects:
        remove_player_from_room(session, starter, "Inventory")
    for key, obj in kept_objects.items():
        session.current_objects[key] = obj
    session.current_states.update(kept_states)
    for body, tile in tiles.items():
        if tile is not None and body in kept_objects:
            place_body_on_authored_tile(session, body, tile)


def check_timed_reset(session: GameSession, *, store: Optional[WorldStore] = None,
                      now: Optional[float] = None) -> bool:
    """Timed world reset, checked lazily before a room's prompt is built.

    When a reset boundary (a multiple of the room's ResetTicks) has passed since the room
    last saw one, the room returns to its level JSON while player characters stay as they are.
    """
    from core.prompts.world_clock import reset_boundary, world_tick

    clock = getattr(session, "world_clock", None)
    if not clock or not clock.get("reset_ticks") or not clock.get("world_id"):
        return False
    db = _store(store)
    world_id, room_id = clock["world_id"], clock["room_id"]
    now = time.time() if now is None else now
    boundary = reset_boundary(world_tick(float(clock["created_at"]), now), int(clock["reset_ticks"]))
    stored = _stored_reset_boundary(db, world_id, room_id)
    if stored is None:
        saved_at = clock.get("saved_updated_at")
        from core.prompts.world_clock import tick_seconds

        boundary_at = float(clock["created_at"]) + boundary * tick_seconds()
        if not (saved_at is not None and boundary > 0 and float(saved_at) < boundary_at):
            # Saved after the boundary (or never saved): nothing from before it to undo.
            db.set_meta(_reset_meta_key(world_id, room_id), str(boundary))
            clock["reset_boundary"] = boundary
            return False
        stored = 0
    clock["reset_boundary"] = stored
    if boundary <= stored:
        return False
    _restore_room_keeping_characters(session, session.level_repo, room_id)
    db.set_meta(_reset_meta_key(world_id, room_id), str(boundary))
    clock["reset_boundary"] = boundary
    clock["new_day_pending"] = True
    sid = _ROOM_SIDS.get((world_id, room_id))
    entry = _ROOM_ENTRIES.get(sid or "")
    if entry is not None and entry.get("session") is session:
        entry["room_history"] = []
    occupied = bool(sid and _OCCUPANTS.get(sid))
    checkpoint_room(world_id, room_id, empty=not occupied, store=db)
    bump_world_version()
    return True


def ensure_room(
    *,
    world_id: str,
    room_id: str,
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Return the live room entry, hydrating or resetting from the trusted template as needed."""
    db = _store(store)
    db.ensure_world(world_id, {"world": world_id})
    key = (world_id, room_id)
    sid = _ROOM_SIDS.get(key)
    live = _ROOM_ENTRIES.get(sid or "")
    occupied = bool(sid and _OCCUPANTS.get(sid))
    cfg = trusted_persistent_world_config(repo, room_id)
    saved = db.get_room(world_id, room_id)
    reset = should_reset_room(saved, cfg, now=now, occupied=occupied)

    if live is not None and not reset:
        live["session"].hold_shared_transition = True
        live["session"].persistent_shared_room = True
        return live

    if live is not None and reset:
        stop_empty_room_continuation(sid)
        _ROOM_ENTRIES.pop(sid, None)
        _OCCUPANTS.pop(sid, None)
        db.delete_room(world_id, room_id)
        saved = None

    room_sid = room_session_id(world_id, room_id)
    entry = make_entry(room_sid)
    session: GameSession = entry["session"]
    if saved and not reset and isinstance(saved.get("level"), dict) and saved["level"].get("Objects"):
        apply_room_snapshot(session, room_id, saved["level"])
        entry["room_history"] = list(saved.get("history") or [])
        trusted = trusted_builtin_level(repo, room_id) or {}
        session._registered_levels[room_id] = {k: copy.deepcopy(v) for k, v in trusted.items() if k != "PersistentWorld"}
        # Snapshots keep bodies from the previous process; live occupants re-spawn on join.
        strip_unoccupied_player_bodies(session, occupant_bodies(room_sid))
        tmpl = trusted
        entry["fresh_empty"] = False
    else:
        if not _load_trusted_room(session, repo, room_id):
            session.load_level(room_id, trigger="persistent")
        session.hold_shared_transition = True
        session.persistent_shared_room = True
        entry["room_history"] = []
        # Drop the template player body; joiners spawn their own saved or starter bodies.
        tmpl = trusted_builtin_level(repo, room_id) or {}
        from core.domain.players import level_body_key

        starter = level_body_key(tmpl.get("Objects") or {})
        if starter:
            remove_player_from_room(session, starter, "Inventory")
        entry["fresh_empty"] = True
    # Loading the room clears last_empty_at in SQLite; keep it until the next arrival or event.
    restored = not bool(entry.get("fresh_empty"))
    world = db.get_world(world_id)
    reset_ticks = _reset_ticks_for(repo, room_id)
    session.world_clock = {
        "created_at": float(world["created_at"]),
        "empty_since": saved.get("last_empty_at") if restored and saved else None,
        "world_id": world_id,
        "room_id": GameSession.normalize_level_stem(room_id),
        "reset_ticks": reset_ticks,
        "reset_boundary": _stored_reset_boundary(db, world_id, room_id) or 0,
        "new_day_pending": False,
        # Last save before this load (loading checkpoints and bumps updated_at).
        "saved_updated_at": saved.get("updated_at") if saved else None,
    }

    starter_key = ""
    try:
        from core.domain.players import level_body_key as _level_body_key

        starter_key = _level_body_key((tmpl or {}).get("Objects") or {})
    except Exception:
        starter_key = ""
    spawn = body_tile((tmpl or {}).get("Grid") or [], starter_key) if starter_key else None
    session.persistent_spawn_tile = spawn
    entry["spawn_tile"] = spawn
    entry["persistent_room"] = {"world_id": world_id, "room_id": room_id}
    entry["shared"] = True
    entry.setdefault("mp_pending", {})
    entry.setdefault("mp_pending_ts", {})
    entry.setdefault("mp_playing", False)
    entry.setdefault("mp_seq", 0)
    entry.setdefault("mp_steps", {})
    entry.setdefault("open_notes", [])
    entry.setdefault("live_edit_bases", {})
    entry.setdefault("chain_pending", "")
    entry.setdefault("chain_tick", 0)
    entry.setdefault("edit_version", 0)
    _ROOM_SIDS[key] = room_sid
    _ROOM_ENTRIES[room_sid] = entry
    _OCCUPANTS.setdefault(room_sid, [])
    db.clear_room_empty(world_id, room_id)
    checkpoint_room(world_id, room_id, empty=False, store=db)
    return entry


def bind_player_session(player_entry: Dict[str, Any], room_entry: Dict[str, Any], meta: Dict[str, Any]) -> None:
    """Attach this seat to the shared room. Room-level state stays on the room entry."""
    player_entry["session"] = room_entry["session"]
    player_entry["orchestrator"] = room_entry["orchestrator"]
    player_entry["persistent"] = meta
    for sid, known in _PLAYERS.items():
        if known is meta:
            _PLAYER_ENTRIES[sid] = player_entry  # rebound entry after a restart
            break
    player_entry["shared"] = True
    # Drop stale copies from older binds so /state cannot clobber the room mid-tick.
    for key in (
        "chain_pending", "chain_tick", "mp_pending", "mp_pending_ts", "mp_playing", "mp_seq",
        "mp_steps", "open_notes", "edit_version", "live_edit_bases", "last_editor_snapshot",
        "last_edit", "window_opened_at", "last_reaction_window_ms", "last_actor_sid",
    ):
        player_entry.pop(key, None)


class DisplayNameTaken(Exception):
    """A persistent-world display name is already used by another player."""


def display_name_taken_in_world(
    world_id: str,
    display_name: str,
    *,
    exclude_player_token: str = "",
    exclude_session_id: str = "",
    store: Optional[WorldStore] = None,
) -> bool:
    """True when a saved player or live occupant in this world already uses the name."""
    key = normalize_display_name(display_name)
    if not key:
        return False
    exclude_token = (exclude_player_token or "").strip()
    db = _store(store)
    if db.is_display_name_taken(world_id, display_name, exclude_player_token=exclude_token or None):
        return True
    for sid, meta in _PLAYERS.items():
        if exclude_session_id and sid == exclude_session_id:
            continue
        if str(meta.get("world_id") or "") != world_id:
            continue
        token = str(meta.get("player_token") or "")
        if exclude_token and token == exclude_token:
            continue
        if normalize_display_name(meta.get("display_name")) == key:
            return True
    return False


def ensure_display_name_available(
    world_id: str,
    display_name: str,
    *,
    exclude_player_token: str = "",
    exclude_session_id: str = "",
    store: Optional[WorldStore] = None,
) -> None:
    if display_name_taken_in_world(
        world_id,
        display_name,
        exclude_player_token=exclude_player_token,
        exclude_session_id=exclude_session_id,
        store=store,
    ):
        raise DisplayNameTaken(display_name_taken_message(display_name))


def next_default_display_name(world_id: str, store: Optional[WorldStore] = None) -> str:
    """Lowest unused 'Player N' among saved players and live occupants of this world."""
    taken = set()
    db = _store(store)
    try:
        for player in db.list_players(world_id):
            name = normalize_display_name(player.get("display_name"))
            if name:
                taken.add(name)
    except Exception:
        pass
    for meta in _PLAYERS.values():
        if str(meta.get("world_id") or "") != world_id:
            continue
        name = normalize_display_name(meta.get("display_name"))
        if name:
            taken.add(name)
    n = 1
    while f"player {n}" in taken:
        n += 1
    return f"Player {n}"


def resolve_identity(
    *,
    player_token: str = "",
    resume_code: str = "",
    language: str = "",
    display_name: str = "",
    world_id: str,
    store: Optional[WorldStore] = None,
) -> Dict[str, Any]:
    db = _store(store)
    saved = None
    code = (resume_code or "").strip().upper()
    token = (player_token or "").strip()
    if code:
        saved = db.get_player_by_resume_code(code)
    if saved is None and token:
        saved = db.get_player(token)
    if saved and saved.get("world_id") != world_id:
        # A token or resume code from another shard must not restore or overwrite that character.
        saved_token = str(saved.get("player_token") or "")
        saved_code = str(saved.get("resume_code") or "").upper()
        if token and saved_token == token:
            token = ""
        if code and saved_code == code:
            code = ""
        saved = None
        if token:
            saved = db.get_player(token)
    if token:
        token_owner = db.get_player(token)
        if token_owner and token_owner.get("world_id") != world_id:
            token = ""
            if saved and str(saved.get("player_token") or "") == str(token_owner.get("player_token") or ""):
                saved = None
    if saved and saved.get("world_id") == world_id:
        if language:
            saved["language"] = normalize_language(language)
        # Only an explicit client name replaces the saved one. A blank value (or a
        # server-synthesized default the caller chose not to send) keeps the character.
        if display_name:
            cleaned = mp.clean_name(display_name, saved.get("display_name") or "Player")
            ensure_display_name_available(
                world_id,
                cleaned,
                exclude_player_token=str(saved.get("player_token") or token),
                store=db,
            )
            saved["display_name"] = cleaned
        saved["last_seen"] = time.time()
        try:
            db.save_player(saved)
        except DuplicateDisplayNameError as exc:
            raise DisplayNameTaken(str(exc)) from exc
        return saved
    token = token or new_player_token()
    explicit = bool(str(display_name or "").strip())
    fallback_name = display_name or next_default_display_name(world_id, db)
    cleaned = mp.clean_name(display_name, fallback_name)
    if explicit:
        ensure_display_name_available(
            world_id,
            cleaned,
            exclude_player_token=token,
            store=db,
        )
    elif display_name_taken_in_world(world_id, cleaned, exclude_player_token=token, store=db):
        cleaned = next_default_display_name(world_id, db)
    record = {
        "player_token": token,
        "resume_code": new_resume_code(world_id, db),
        "world_id": world_id,
        "display_name": cleaned,
        "language": normalize_language(language),
        "current_room": "",
        "body_state": "",
        "sprite_description": "",
        "inventory": None,
        "hotkeys": [],
        "hotkey_class": "",
        "last_seen": time.time(),
    }
    try:
        db.save_player(record)
    except DuplicateDisplayNameError as exc:
        raise DisplayNameTaken(str(exc)) from exc
    return record


def _occupant_body_names(sid: str) -> Dict[str, Any]:
    """Current body and inventory keys of a live occupant (falls back to its join-time meta)."""
    other = _PLAYER_ENTRIES.get(sid)
    if other is not None:
        member = (mp.ensure_members(other) or [{}])[0]
        if member.get("body") or member.get("inventory"):
            return {"body": member.get("body") or "", "inventory": member.get("inventory") or ""}
    meta = _PLAYERS.get(sid) or {}
    return {"body": meta.get("body") or "", "inventory": meta.get("inventory") or ""}


def drop_leave_notes_for(room: Dict[str, Any], display_name: str, body_keys: Optional[List[str]] = None) -> None:
    """Remove pending leave notes for this player from the room and from its next prompt."""
    keys = {k for k in (body_keys or []) if k}
    notes = room.get("open_notes") or []
    stale = [
        n for n in notes
        if n.get("kind") == "leave"
        and ((display_name and n.get("name") == display_name) or keys & set(n.get("keys") or []))
    ]
    if not stale:
        return
    stale_texts = {n.get("text") for n in stale}
    room["open_notes"] = [n for n in notes if not any(n is s for s in stale)]
    session = room.get("session")
    if session is not None and isinstance(getattr(session, "prompt_notes", None), list):
        kept_texts = {n.get("text") for n in room["open_notes"]}
        session.prompt_notes = [
            t for t in session.prompt_notes if t not in stale_texts or t in kept_texts
        ]


def join_room(
    *,
    player_session_id: str,
    player_entry: Dict[str, Any],
    world_id: str,
    room_id: str,
    identity: Dict[str, Any],
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
    place_on_grid: bool = True,
) -> Dict[str, Any]:
    room = ensure_room(
        world_id=world_id, room_id=room_id, repo=repo, make_entry=make_entry, store=store
    )
    room_sid = room_session_id(world_id, room_id)
    occupants_now = _OCCUPANTS.setdefault(room_sid, [])
    if player_session_id not in occupants_now and len(occupants_now) >= MAX_ROOM_PLAYERS:
        raise RuntimeError("This room is full.")
    # A live player in the room ends any empty-room event continuation.
    stop_empty_room_continuation(room_sid)

    session: GameSession = room["session"]
    members = mp.ensure_members(player_entry)
    host = members[0]
    display_name = identity.get("display_name") or host.get("name") or "Player"
    host["name"] = display_name
    # Reserve only the destination room's OTHER occupants' bodies: this player's own
    # members still carry the body key from the room they just left, which would
    # otherwise collide with itself (Player_002 -> Player_002_2).
    other_members = [
        _occupant_body_names(sid)
        for sid in occupants_now
        if sid != player_session_id
    ]
    body, inventory = unique_body_name(
        session, display_name, other_members, notes=room.get("open_notes") or []
    )
    host["body"] = body
    host["inventory"] = inventory

    owned_bodies = {
        str((_PLAYERS.get(sid) or {}).get("body") or "")
        for sid in occupants_now
    }
    owned_bodies.discard("")
    leftover = mp.find_body(session.current_objects or {}, display_name)
    if leftover and leftover in owned_bodies:
        leftover = ""
    if leftover and not str(identity.get("body_state") or "").strip():
        # A reset or new character must not reclaim a leftover corpse.
        leftover = ""
    if leftover:
        host["body"] = leftover
        inv = inventory_key_for_body(leftover)
        if inv not in (session.current_objects or {}) and f"{leftover}_Inventory" in (session.current_objects or {}):
            inv = f"{leftover}_Inventory"
        host["inventory"] = inv
    # This player is back: any leave note queued by their earlier logout is stale, whether or not
    # they reclaim the old body (after a death/reset a new body such as Player_1_2 is spawned).
    drop_leave_notes_for(room, display_name, [leftover] if leftover else [])

    first_fresh = (
        not occupants_now
        and bool(room.get("fresh_empty"))
        and place_on_grid
        and not leftover
    )
    if not leftover:
        spawn_player_in_room(
            session,
            display_name=display_name,
            body=host["body"],
            inventory=host["inventory"],
            body_state=identity.get("body_state") or "",
            sprite_description=identity.get("sprite_description") or "",
            inventory_state=identity.get("inventory"),
            template=trusted_builtin_level(repo, room_id),
            starter_inventory=entrypoint_inventory_state(repo, world_id),
            place=first_fresh,
        )
    if first_fresh:
        room["fresh_empty"] = False
    player_entry["pending_join_arrival"] = (not first_fresh and place_on_grid and not leftover)
    if player_entry["pending_join_arrival"]:
        returning = bool(str(identity.get("body_state") or "").strip())
        player_entry["pending_arrival"] = {
            "previous_level_id": "",
            "persistency_keys": [host["body"], host["inventory"]],
            "message_to_new_level": (
                f"{host['body']} returns where they left off."
                if returning
                else f"{host['body']} arrives."
            ),
            "dest": room_id,
            "join": True,
        }
    else:
        player_entry.pop("pending_arrival", None)
    # New characters take the realm's Hotkeys. Saved characters keep the slots they already have.
    level = trusted_builtin_level(repo, room_id)
    defaults = hk.realm_slots(level if isinstance(level, dict) else None)
    player_entry["hotkey_defaults"] = list(defaults)
    saved_slots = identity.get("hotkeys")
    if isinstance(saved_slots, list) and saved_slots:
        host["hotkeys"] = hk.normalize(saved_slots)
    else:
        host["hotkeys"] = list(defaults)

    meta = {
        "player_token": identity["player_token"],
        "resume_code": identity["resume_code"],
        "world_id": world_id,
        "room_id": room_id,
        "room_session_id": room_sid,
        "language": normalize_language(identity.get("language")),
        "display_name": display_name,
        "body": host.get("body") or "",
        "inventory": host.get("inventory") or "",
    }
    bind_player_session(player_entry, room, meta)
    _PLAYERS[player_session_id] = meta
    _PLAYER_ENTRIES[player_session_id] = player_entry
    if player_session_id not in occupants_now:
        occupants_now.append(player_session_id)
    save_player_from_room(player_session_id, player_entry, store=store)
    checkpoint_room(world_id, room_id, empty=False, store=store)
    bump_world_version()
    return room


def leave_room(
    player_session_id: str,
    player_entry: Dict[str, Any],
    *,
    store: Optional[WorldStore] = None,
    hibernate: bool = True,
    remove_body: bool = True,
) -> None:
    meta = player_entry.get("persistent") or _PLAYERS.get(player_session_id)
    if not meta:
        return
    save_player_from_room(player_session_id, player_entry, store=store)
    session: GameSession = player_entry["session"]
    member = mp.ensure_members(player_entry)[0]
    room_sid = meta.get("room_session_id") or ""
    occ = _OCCUPANTS.get(room_sid) or []
    remaining = [sid for sid in occ if sid != player_session_id]
    # Disconnect/quit while others remain: the model removes the body on the next tick.
    keep_for_model = (not remove_body) and bool(remaining)
    if keep_for_model:
        room = _ROOM_ENTRIES.get(room_sid) or {}
        name = str(member.get("name") or meta.get("display_name") or "Player")
        keys = [k for k in (member.get("body"), member.get("inventory")) if k]
        text = mp.leave_note(name, member.get("body") or "")
        notes = room.setdefault("open_notes", [])
        notes.append({
            "kind": "leave",
            "text": text,
            "tries": 0,
            "name": name,
            "keys": keys,
            "member_id": member.get("member_id"),
        })
        prompt_notes = getattr(session, "prompt_notes", None)
        if isinstance(prompt_notes, list) and text not in prompt_notes:
            prompt_notes.append(text)
    else:
        remove_player_from_room(session, member.get("body") or "", member.get("inventory") or "")
    if player_session_id in occ:
        occ.remove(player_session_id)
    world_id, room_id = meta["world_id"], meta["room_id"]
    empty = not occ
    checkpoint_room(world_id, room_id, empty=empty, store=store)
    if empty:
        live_room = _ROOM_ENTRIES.get(room_sid)
        clock = getattr(live_room["session"], "world_clock", None) if live_room else None
        if clock is not None and clock.get("empty_since") is None:
            saved_room = _store(store).get_room(world_id, room_id)
            clock["empty_since"] = saved_room.get("last_empty_at") if saved_room else None
    if empty and hibernate:
        stop_empty_room_continuation(room_sid)
        _ROOM_ENTRIES.pop(room_sid, None)
        _ROOM_SIDS.pop((world_id, room_id), None)
        _OCCUPANTS.pop(room_sid, None)
    _PLAYERS.pop(player_session_id, None)
    _PLAYER_ENTRIES.pop(player_session_id, None)
    player_entry.pop("persistent", None)
    bump_world_version()


def move_player(
    *,
    player_session_id: str,
    player_entry: Dict[str, Any],
    dest_room: str,
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
) -> str:
    """Move only this player to dest_room. Other occupants stay in the old room."""
    meta = player_entry.get("persistent") or _PLAYERS.get(player_session_id)
    if not meta:
        return dest_room
    world_id = meta["world_id"]
    dest = GameSession.normalize_level_stem(dest_room)
    dest_cfg = trusted_persistent_world_config(repo, dest)
    if not dest_cfg or dest_cfg.get("world") != realm_template_world(world_id):
        print(f"[persistent] unknown destination {dest!r} in world {world_id}; player stays in {meta.get('room_id')}")
        return ""

    save_player_from_room(player_session_id, player_entry, store=store)
    identity = _store(store).get_player(meta["player_token"]) or {}
    leave_room(player_session_id, player_entry, store=store, hibernate=True, remove_body=True)
    # leave_room clears persistent meta; restore identity for the destination join.
    player_entry["members"] = player_entry.get("members") or mp.ensure_members(player_entry)
    join_room(
        player_session_id=player_session_id,
        player_entry=player_entry,
        world_id=world_id,
        room_id=dest,
        identity=identity,
        repo=repo,
        make_entry=make_entry,
        store=store,
        place_on_grid=False,
    )
    return dest


def pending_shared_transitions(session: GameSession) -> List[Dict[str, Any]]:
    items = getattr(session, "pending_shared_transitions", None)
    if isinstance(items, list):
        return [dict(item) for item in items if isinstance(item, dict)]
    return []


def destination_rooms_for_pending(session: GameSession) -> List[str]:
    dests: List[str] = []
    for item in pending_shared_transitions(session):
        dest = GameSession.normalize_level_stem(str(item.get("target_level") or ""))
        if dest and dest not in dests:
            dests.append(dest)
    return dests


MAX_EVENT_HOPS = 4


def _player_keys_of(occupants: List[Tuple[str, Dict[str, Any]]]) -> set:
    keys = set()
    for _sid, other in occupants:
        member = (mp.ensure_members(other) or [{}])[0]
        keys.update(k for k in (member.get("body"), member.get("inventory")) if k)
    return keys


def _matching_unclaimed_players(
    occupants: List[Tuple[str, Dict[str, Any]]],
    keys: List[Any],
    claimed: set,
) -> List[Tuple[str, Dict[str, Any]]]:
    """Live unclaimed occupants whose body key appears in this transition's PersistencyKeys."""
    keyset = {k for k in keys if isinstance(k, str) and k}
    matches: List[Tuple[str, Dict[str, Any]]] = []
    for sid, other in occupants:
        if sid in claimed:
            continue
        member = (mp.ensure_members(other) or [{}])[0]
        body = str(member.get("body") or "")
        if body and body in keyset:
            matches.append((sid, other))
    return matches


def _assign_player_transitions(
    occupants: List[Tuple[str, Dict[str, Any]]],
    pending: List[Dict[str, Any]],
) -> List[Tuple[Dict[str, Any], str, Dict[str, Any]]]:
    """Assign Transitions to leaving players independently of join order and key order.

    Entries with fewer matching unclaimed occupants are assigned first, so a
    1-player entry is not swallowed by an earlier combined carry entry. Any
    player body still listed after that pass (a single group-exit entry) also
    leaves with that entry.
    """
    claimed: set = set()
    assignments: List[Tuple[Dict[str, Any], str, Dict[str, Any]]] = []
    remaining: List[Tuple[int, Dict[str, Any]]] = []
    for idx, item in enumerate(pending):
        dest = str(item.get("target_level") or "").strip()
        if not dest:
            continue
        keys = list(item.get("persistency_keys") or [])
        if _matching_unclaimed_players(occupants, keys, set()):
            remaining.append((idx, item))

    while remaining:
        scored: List[Tuple[int, int, Dict[str, Any], List[Tuple[str, Dict[str, Any]]]]] = []
        for idx, item in remaining:
            keys = list(item.get("persistency_keys") or [])
            matches = _matching_unclaimed_players(occupants, keys, claimed)
            if matches:
                scored.append((len(matches), idx, item, matches))
        if not scored:
            break
        scored.sort(key=lambda row: (row[0], row[1]))
        _count, idx, item, matches = scored[0]
        remaining = [(i, it) for i, it in remaining if i != idx]
        sid, other = matches[0]
        claimed.add(sid)
        assignments.append((item, sid, other))

    for item in pending:
        dest = str(item.get("target_level") or "").strip()
        if not dest:
            continue
        keys = list(item.get("persistency_keys") or [])
        for sid, other in _matching_unclaimed_players(occupants, keys, claimed):
            claimed.add(sid)
            assignments.append((item, sid, other))
    return assignments


def _filter_unmoved_occupants(
    keys: List[str],
    data: Dict[str, Any],
    occupants: List[Tuple[str, Dict[str, Any]]],
    leaving_sid: str,
) -> Tuple[List[str], Dict[str, Any]]:
    """Drop other occupants' bodies and inventories from a carried payload."""
    blocked = set()
    leaving_keys = set()
    for sid, other in occupants:
        member = (mp.ensure_members(other) or [{}])[0]
        own = {k for k in (member.get("body"), member.get("inventory")) if k}
        if sid == leaving_sid:
            leaving_keys = own
            continue
        blocked.update(own)
    blocked -= leaving_keys
    kept_keys = [k for k in keys if k not in blocked]
    kept_data = {k: v for k, v in (data or {}).items() if k not in blocked}
    return kept_keys, kept_data


def valid_world_destination(repo: Any, world_id: str, dest_room: str) -> str:
    """Normalized destination stem when it belongs to this persistent world, else ''."""
    dest = GameSession.normalize_level_stem(dest_room)
    if not dest:
        return ""
    dest_cfg = trusted_persistent_world_config(repo, dest)
    if not dest_cfg or dest_cfg.get("world") != realm_template_world(world_id):
        return ""
    return dest


def unique_world_object_key(session: GameSession, key: str) -> str:
    """Keep `key` when it is free in the destination; otherwise suffix until unique."""
    name = str(key or "").strip()
    if not name:
        return ""
    objects = session.current_objects or {}
    if name not in objects:
        return name
    n = 2
    while f"{name}_{n}" in objects:
        n += 1
    return f"{name}_{n}"


def _remove_world_object(session: GameSession, key: str) -> None:
    if not key:
        return
    session.current_grid = remove_body_from_grid(session.current_grid, key)
    if key in (session.current_objects or {}):
        session.current_objects.pop(key, None)
        session.current_states.pop(key, None)


def transfer_world_objects(
    source: GameSession,
    dest: GameSession,
    keys: List[Any],
    data: Dict[str, Any],
    behaviors: Dict[str, Any],
    *,
    blocked_keys: Optional[set] = None,
) -> List[str]:
    """Move non-player objects from source to dest, keeping destination keys unique.

    Placement stays with the destination event tick: transferred in_grid objects
    are merged off the destination Grid.
    """
    blocked = set(blocked_keys or [])
    remap: Dict[str, str] = {}
    carried_keys: List[str] = []
    for raw in keys or []:
        if not isinstance(raw, str) or not raw or raw in blocked:
            continue
        if raw not in carried_keys:
            carried_keys.append(raw)
        is_object = raw in (source.current_objects or {}) or raw in (data or {})
        if not is_object:
            continue
        dest_key = unique_world_object_key(dest, raw)
        remap[raw] = dest_key

    remapped_data: Dict[str, Any] = {}
    for key, payload in (data or {}).items():
        src_key = str(key)
        if src_key in blocked:
            continue
        dest_key = remap.get(src_key, src_key)
        remapped_data[dest_key] = copy.deepcopy(payload)
    remapped_behaviors: Dict[str, Any] = {}
    for key, rule in (behaviors or {}).items():
        src_key = str(key)
        dest_key = remap.get(src_key, src_key)
        remapped_behaviors[dest_key] = copy.deepcopy(rule)

    dest.persistent_player_data = remapped_data
    dest.persistent_player_behaviors = remapped_behaviors
    dest.apply_persistent_data()
    remapped_keys: List[str] = []
    for key in carried_keys:
        dest_key = remap.get(key, key)
        if dest_key not in remapped_keys:
            remapped_keys.append(dest_key)
        if dest_key in (dest.current_objects or {}):
            dest.current_grid = remove_body_from_grid(dest.current_grid, dest_key)
    for src_key in remap:
        _remove_world_object(source, src_key)
    return remapped_keys


def hibernate_empty_room(
    world_id: str,
    room_id: str,
    *,
    store: Optional[WorldStore] = None,
) -> None:
    """Checkpoint and drop a live room that has no occupants."""
    sid = _ROOM_SIDS.get((world_id, room_id))
    if not sid or _OCCUPANTS.get(sid):
        return
    stop_empty_room_continuation(sid)
    checkpoint_room(world_id, room_id, empty=True, store=store)
    _ROOM_ENTRIES.pop(sid, None)
    _ROOM_SIDS.pop((world_id, room_id), None)
    _OCCUPANTS.pop(sid, None)


def route_world_transitions(
    *,
    world_id: str,
    source_room: str,
    source_session: GameSession,
    pending: List[Dict[str, Any]],
    hop: int,
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
    blocked_keys: Optional[set] = None,
    skip_items: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """Transfer NPC/object exits and deliver pure cross-room signals.

    `hop` is the hop of the destination that will process each event. Events
    beyond MAX_EVENT_HOPS are ignored. Unknown destinations are skipped.
    """
    if hop > MAX_EVENT_HOPS:
        return []
    blocked = set(blocked_keys or [])
    skipped = skip_items or set()
    events: List[Dict[str, Any]] = []
    previous = GameSession.normalize_level_stem(source_room)
    for idx, item in enumerate(pending or []):
        if idx in skipped:
            continue
        dest = valid_world_destination(repo, world_id, str(item.get("target_level") or ""))
        if not dest:
            raw = str(item.get("target_level") or "").strip()
            if raw:
                print(f"[persistent] unknown destination {raw!r} in world {world_id}; world event skipped")
            continue
        keys = [k for k in (item.get("persistency_keys") or []) if isinstance(k, str) and k]
        message = str(item.get("message_to_new_level") or "")
        player_hit = any(k in blocked for k in keys)
        if player_hit:
            continue
        if not keys and not message:
            continue
        dest_entry = ensure_room(
            world_id=world_id,
            room_id=dest,
            repo=repo,
            make_entry=make_entry,
            store=store,
        )
        remapped = list(keys)
        if keys:
            remapped = transfer_world_objects(
                source_session,
                dest_entry["session"],
                keys,
                dict(item.get("persistent_player_data") or {}),
                dict(item.get("persistent_player_behaviors") or {}),
                blocked_keys=blocked,
            )
        occupied = bool(_OCCUPANTS.get(room_session_id(world_id, dest)))
        checkpoint_room(world_id, dest, empty=not occupied, store=store)
        events.append({
            "dest": dest,
            "previous": previous,
            "persistency_keys": remapped,
            "message_to_new_level": message,
            "hop": hop,
            "occupied": occupied,
            "world_id": world_id,
        })
    if events:
        checkpoint_room(world_id, previous, empty=not bool(_OCCUPANTS.get(room_session_id(world_id, previous))), store=store)
        bump_world_version()
    return events


def after_tick(
    player_session_id: str,
    player_entry: Dict[str, Any],
    *,
    command: str,
    player_view: str,
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
    session_lookup: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """Checkpoint the room and move each leaving player named in Transitions.

    Returns one record per successful move: session_id, dest, previous.
    Non-player exits and cross-room signals are stored on the requesting
    player entry as `pending_world_events` for the API to resolve.
    """
    meta = player_entry.get("persistent") or _PLAYERS.get(player_session_id)
    if not meta:
        player_entry["pending_world_events"] = []
        return []
    room_sid = meta["room_session_id"]
    room = _ROOM_ENTRIES.get(room_sid)
    if room is not None:
        room["room_history"] = append_history(room.get("room_history"), command, player_view)
        if player_view:
            room["last_narrative"] = player_view
        room["last_actor_sid"] = player_session_id
    session: GameSession = player_entry["session"]
    pending = pending_shared_transitions(session)
    session.pending_shared_transitions = []
    lookup = session_lookup or (lambda sid: player_entry if sid == player_session_id else None)
    occupants = occupant_entries(room_sid, lookup)
    if not occupants:
        occupants = [(player_session_id, player_entry)]
    original_occupants = list(occupants)
    for sid, other in occupants:
        save_player_from_room(sid, other, store=store)
    checkpoint_room(meta["world_id"], meta["room_id"], empty=False, store=store)
    bump_world_version()
    previous = str(meta.get("room_id") or session.current_level_name or "")
    assignments = _assign_player_transitions(original_occupants, pending)
    assigned_ids = {id(item) for item, _sid, _other in assignments}
    world_events = route_world_transitions(
        world_id=meta["world_id"],
        source_room=previous,
        source_session=session,
        pending=pending,
        hop=1,
        repo=repo,
        make_entry=make_entry,
        store=store,
        blocked_keys=_player_keys_of(original_occupants),
        skip_items={idx for idx, item in enumerate(pending) if id(item) in assigned_ids},
    )
    player_entry["pending_world_events"] = world_events
    moved: List[Dict[str, Any]] = []
    live_occupants = list(original_occupants)
    for item, sid, other in assignments:
        dest = str(item.get("target_level") or "").strip()
        member = (mp.ensure_members(other) or [{}])[0]
        old_body = str(member.get("body") or "")
        old_inventory = str(member.get("inventory") or "")
        keys, carried = _filter_unmoved_occupants(
            [k for k in (item.get("persistency_keys") or []) if isinstance(k, str) and k],
            dict(item.get("persistent_player_data") or {}),
            original_occupants,
            sid,
        )
        moved_to = move_player(
            player_session_id=sid,
            player_entry=other,
            dest_room=dest,
            repo=repo,
            make_entry=make_entry,
            store=store,
        )
        if not moved_to:
            continue
        new_member = (mp.ensure_members(other) or [{}])[0]
        new_body = str(new_member.get("body") or "")
        new_inventory = str(new_member.get("inventory") or "")
        remapped = _remap_persistency_keys(
            keys,
            old_body=old_body,
            old_inventory=old_inventory,
            new_body=new_body,
            new_inventory=new_inventory,
        )
        _merge_carried_into_destination(
            other["session"],
            carried,
            item.get("persistent_player_behaviors") or {},
            old_body=old_body,
            old_inventory=old_inventory,
            new_body=new_body,
            new_inventory=new_inventory,
        )
        other["pending_arrival"] = {
            "previous_level_id": previous,
            "persistency_keys": remapped,
            "message_to_new_level": str(item.get("message_to_new_level") or ""),
            "dest": moved_to,
        }
        moved.append({"session_id": sid, "dest": moved_to, "previous": previous})
        live_occupants = [(s, e) for s, e in live_occupants if s != sid]
    return moved


def _remap_persistency_keys(
    keys: List[Any],
    *,
    old_body: str,
    old_inventory: str,
    new_body: str,
    new_inventory: str,
) -> List[str]:
    """Keep carried keys, rewriting the departing body/inventory onto the destination names."""
    remapped: List[str] = []
    for key in keys:
        if not isinstance(key, str) or not key:
            continue
        dest = key
        if old_body and key == old_body and new_body:
            dest = new_body
        elif old_inventory and key == old_inventory and new_inventory:
            dest = new_inventory
        if dest not in remapped:
            remapped.append(dest)
    return remapped


def _merge_carried_into_destination(
    session: GameSession,
    carried: Dict[str, Any],
    behaviors: Dict[str, Any],
    *,
    old_body: str,
    old_inventory: str,
    new_body: str,
    new_inventory: str,
) -> None:
    """Merge carried PersistencyKeys objects/states into the destination room without grid placement."""
    remapped: Dict[str, Any] = {}
    for key, data in (carried or {}).items():
        dest_key = str(key)
        if old_body and dest_key == old_body and new_body:
            dest_key = new_body
        elif old_inventory and dest_key == old_inventory and new_inventory:
            dest_key = new_inventory
        remapped[dest_key] = copy.deepcopy(data)
    session.persistent_player_data = remapped
    session.persistent_player_behaviors = copy.deepcopy(behaviors or {})
    session.apply_persistent_data()
    # Arrival places the arriver; keep that body off the destination grid until then.
    if new_body:
        session.current_grid = remove_body_from_grid(session.current_grid, new_body)


def empty_room_continue_generation(room_sid: str) -> int:
    return int(_EMPTY_CONTINUE_GEN.get(room_sid or "") or 0)


def cancel_empty_room_continuation(room_sid: str) -> None:
    """Cancel a pending follow-up tick for this room, if one is scheduled."""
    sid = str(room_sid or "")
    task = _EMPTY_CONTINUE_TASKS.pop(sid, None)
    if task is not None and not task.done():
        task.cancel()


def stop_empty_room_continuation(room_sid: str) -> None:
    """Drop any continuation loop for this room and invalidate in-flight follow-ups."""
    sid = str(room_sid or "")
    if not sid:
        return
    cancel_empty_room_continuation(sid)
    _EMPTY_CONTINUE_GEN[sid] = empty_room_continue_generation(sid) + 1


def begin_empty_room_wake(room_sid: str) -> int:
    """Start a new empty-room wake, superseding any prior continuation for this room."""
    stop_empty_room_continuation(room_sid)
    return empty_room_continue_generation(room_sid)


def empty_room_continuation_current(room_sid: str, generation: int) -> bool:
    sid = str(room_sid or "")
    if not sid or empty_room_continue_generation(sid) != int(generation):
        return False
    if occupants(sid) or live_room_entry(sid) is None:
        return False
    return True


def empty_room_should_continue(
    room_sid: str,
    generation: int,
    ticks_done: int,
    continue_flag: bool,
) -> bool:
    if not continue_flag:
        return False
    if int(ticks_done) >= EMPTY_ROOM_CONTINUE_MAX_TICKS:
        return False
    return empty_room_continuation_current(room_sid, generation)


def schedule_empty_room_continuation(
    room_sid: str,
    generation: int,
    callback: Callable[[int], Awaitable[None]],
    *,
    delay: Optional[float] = None,
) -> None:
    """Run `callback` after the continuation interval if this wake is still current."""
    sid = str(room_sid or "")
    if not sid or not empty_room_continuation_current(sid, generation):
        return
    existing = _EMPTY_CONTINUE_TASKS.get(sid)
    if existing is not None and existing is not asyncio.current_task() and not existing.done():
        existing.cancel()
    wait = EMPTY_ROOM_CONTINUE_INTERVAL_S if delay is None else float(delay)

    async def _run() -> None:
        try:
            if wait > 0:
                await asyncio.sleep(wait)
            if not empty_room_continuation_current(sid, generation):
                return
            await callback(generation)
        except asyncio.CancelledError:
            return
        finally:
            current = _EMPTY_CONTINUE_TASKS.get(sid)
            if current is asyncio.current_task():
                _EMPTY_CONTINUE_TASKS.pop(sid, None)

    _EMPTY_CONTINUE_TASKS[sid] = asyncio.create_task(_run())


async def wait_empty_room_continuations(timeout: float = 5.0) -> None:
    """Wait until every scheduled empty-room continuation has finished or been cancelled."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        pending = [task for task in list(_EMPTY_CONTINUE_TASKS.values()) if task is not None and not task.done()]
        if not pending:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("empty-room continuation did not finish")
        await asyncio.wait(pending, timeout=remaining)


def starting_room_for(identity: Dict[str, Any], requested: str, repo: Any, world_id: str) -> str:
    saved = identity.get("current_room") or ""
    if saved:
        return resolve_resume_room(
            saved, world_id, lambda n: trusted_builtin_level(repo, n), fallback=requested or ENTRY_FALLBACK_ROOM
        )
    requested_cfg = trusted_persistent_world_config(repo, requested)
    if requested_cfg and requested_cfg.get("world") == realm_template_world(world_id):
        return GameSession.normalize_level_stem(requested)
    return world_entrypoint_room(repo, world_id)
