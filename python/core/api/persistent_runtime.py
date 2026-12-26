"""Live shared-world rooms: hydrate, join, checkpoint, transition, hibernate."""

from __future__ import annotations

import copy
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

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
    new_player_token,
    new_resume_code,
    player_record,
    remove_body_from_grid,
    remove_player_from_room,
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
from core.persistence.world_store import WorldStore, get_world_store

# (world_id, room_id) -> room session id
_ROOM_SIDS: Dict[Tuple[str, str], str] = {}
# room session id -> live entry
_ROOM_ENTRIES: Dict[str, Dict[str, Any]] = {}
# room session id -> player session ids currently in the room
_OCCUPANTS: Dict[str, List[str]] = {}
# player session id -> persistent identity
_PLAYERS: Dict[str, Dict[str, Any]] = {}
# World-wide monotonic version so every occupant (and a player changing rooms) sees a
# strictly newer world_version than the last state their client applied.
_WORLD_VERSION = 0
_WORLD_VERSION_READY = False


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
    _ROOM_SIDS.clear()
    _ROOM_ENTRIES.clear()
    _OCCUPANTS.clear()
    _PLAYERS.clear()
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
    player_entry["shared"] = True
    # Drop stale copies from older binds so /state cannot clobber the room mid-tick.
    for key in (
        "chain_pending", "chain_tick", "mp_pending", "mp_pending_ts", "mp_playing", "mp_seq",
        "mp_steps", "open_notes", "edit_version", "live_edit_bases", "last_editor_snapshot",
        "last_edit", "window_opened_at", "last_reaction_window_ms", "last_actor_sid",
    ):
        player_entry.pop(key, None)


def next_default_display_name(world_id: str, store: Optional[WorldStore] = None) -> str:
    """Lowest unused 'Player N' among saved players and live occupants of this world."""
    taken = set()
    db = _store(store)
    try:
        for player in db.list_players(world_id):
            name = str(player.get("display_name") or "").strip().lower()
            if name:
                taken.add(name)
    except Exception:
        pass
    for meta in _PLAYERS.values():
        if str(meta.get("world_id") or "") != world_id:
            continue
        name = str(meta.get("display_name") or "").strip().lower()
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
    if saved and saved.get("world_id") == world_id:
        if language:
            saved["language"] = normalize_language(language)
        # Only an explicit client name replaces the saved one. A blank value (or a
        # server-synthesized default the caller chose not to send) keeps the character.
        if display_name:
            saved["display_name"] = mp.clean_name(display_name, saved.get("display_name") or "Player")
        saved["last_seen"] = time.time()
        db.save_player(saved)
        return saved
    token = token or new_player_token()
    fallback_name = display_name or next_default_display_name(world_id, db)
    record = {
        "player_token": token,
        "resume_code": new_resume_code(world_id, db),
        "world_id": world_id,
        "display_name": mp.clean_name(display_name, fallback_name),
        "language": normalize_language(language),
        "current_room": "",
        "body_state": "",
        "sprite_description": "",
        "inventory": None,
        "hotkeys": [],
        "hotkey_class": "",
        "last_seen": time.time(),
    }
    db.save_player(record)
    return record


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

    session: GameSession = room["session"]
    members = mp.ensure_members(player_entry)
    host = members[0]
    display_name = identity.get("display_name") or host.get("name") or "Player"
    host["name"] = display_name
    body, inventory = unique_body_name(
        session, display_name, members, notes=room.get("open_notes") or []
    )
    # First body in an empty room may keep a readable starter name.
    if not occupants_now and "Player_1" not in (session.current_objects or {}):
        body, inventory = "Player_1", "Inventory"
        host["body"] = body
        host["inventory"] = inventory
    else:
        host["body"] = body
        host["inventory"] = inventory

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
        place=place_on_grid,
    )
    if identity.get("hotkeys"):
        host["hotkeys"] = list(identity["hotkeys"])

    meta = {
        "player_token": identity["player_token"],
        "resume_code": identity["resume_code"],
        "world_id": world_id,
        "room_id": room_id,
        "room_session_id": room_sid,
        "language": normalize_language(identity.get("language")),
        "display_name": display_name,
    }
    bind_player_session(player_entry, room, meta)
    _PLAYERS[player_session_id] = meta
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
) -> None:
    meta = player_entry.get("persistent") or _PLAYERS.get(player_session_id)
    if not meta:
        return
    save_player_from_room(player_session_id, player_entry, store=store)
    session: GameSession = player_entry["session"]
    member = mp.ensure_members(player_entry)[0]
    remove_player_from_room(session, member.get("body") or "", member.get("inventory") or "")
    room_sid = meta.get("room_session_id") or ""
    occ = _OCCUPANTS.get(room_sid) or []
    if player_session_id in occ:
        occ.remove(player_session_id)
    world_id, room_id = meta["world_id"], meta["room_id"]
    empty = not occ
    checkpoint_room(world_id, room_id, empty=empty, store=store)
    if empty and hibernate:
        _ROOM_ENTRIES.pop(room_sid, None)
        _ROOM_SIDS.pop((world_id, room_id), None)
        _OCCUPANTS.pop(room_sid, None)
    _PLAYERS.pop(player_session_id, None)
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
    if not dest_cfg or dest_cfg.get("world") != world_id:
        dest = resolve_resume_room("", world_id, lambda n: trusted_builtin_level(repo, n), fallback=ENTRY_FALLBACK_ROOM)

    save_player_from_room(player_session_id, player_entry, store=store)
    identity = _store(store).get_player(meta["player_token"]) or {}
    leave_room(player_session_id, player_entry, store=store, hibernate=True)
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


def after_tick(
    player_session_id: str,
    player_entry: Dict[str, Any],
    *,
    command: str,
    player_view: str,
    repo: Any,
    make_entry: Callable[[str], Dict[str, Any]],
    store: Optional[WorldStore] = None,
) -> Optional[str]:
    """Checkpoint the room and move this player if the tick set NewLevel. Returns dest or None."""
    meta = player_entry.get("persistent") or _PLAYERS.get(player_session_id)
    if not meta:
        return None
    room_sid = meta["room_session_id"]
    room = _ROOM_ENTRIES.get(room_sid)
    if room is not None:
        room["room_history"] = append_history(room.get("room_history"), command, player_view)
        if player_view:
            room["last_narrative"] = player_view
        room["last_actor_sid"] = player_session_id
    session: GameSession = player_entry["session"]
    pending = dict(getattr(session, "pending_shared_transition", None) or {})
    session.pending_shared_transition = {}
    member = (mp.ensure_members(player_entry) or [{}])[0]
    old_body = str(member.get("body") or "")
    old_inventory = str(member.get("inventory") or "")
    save_player_from_room(player_session_id, player_entry, store=store)
    checkpoint_room(meta["world_id"], meta["room_id"], empty=False, store=store)
    bump_world_version()
    dest = str(pending.get("new_level") or "").strip()
    if dest:
        previous = str(meta.get("room_id") or session.current_level_name or "")
        moved = move_player(
            player_session_id=player_session_id,
            player_entry=player_entry,
            dest_room=dest,
            repo=repo,
            make_entry=make_entry,
            store=store,
        )
        new_member = (mp.ensure_members(player_entry) or [{}])[0]
        new_body = str(new_member.get("body") or "")
        new_inventory = str(new_member.get("inventory") or "")
        keys = _remap_persistency_keys(
            list(pending.get("persistency_keys") or []),
            old_body=old_body,
            old_inventory=old_inventory,
            new_body=new_body,
            new_inventory=new_inventory,
        )
        _merge_carried_into_destination(
            player_entry["session"],
            pending.get("persistent_player_data") or {},
            pending.get("persistent_player_behaviors") or {},
            old_body=old_body,
            old_inventory=old_inventory,
            new_body=new_body,
            new_inventory=new_inventory,
        )
        player_entry["pending_arrival"] = {
            "previous_level_id": previous,
            "persistency_keys": keys,
            "message_to_new_level": str(pending.get("message_to_new_level") or ""),
            "dest": moved,
        }
        return moved
    return None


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


def starting_room_for(identity: Dict[str, Any], requested: str, repo: Any, world_id: str) -> str:
    saved = identity.get("current_room") or ""
    if saved:
        return resolve_resume_room(
            saved, world_id, lambda n: trusted_builtin_level(repo, n), fallback=requested or ENTRY_FALLBACK_ROOM
        )
    requested_cfg = trusted_persistent_world_config(repo, requested)
    if requested_cfg and requested_cfg.get("world") == world_id:
        return GameSession.normalize_level_stem(requested)
    return ENTRY_FALLBACK_ROOM
