"""Live scene edits: apply a designer's edit to a running session without resetting it.

The editor loads the live room (GET /sessions/{id}/level-snapshot), which the server keeps as
the edit's base. On apply (mode "live") the edited level is compared with that base, not with
the live world, so only what the designer touched changes and what happened in play since then
stays. The edit wins for every field the designer touched; play wins for everything else.

This is engine plumbing for the editor (like the carried message), not world logic.
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# The player's body (and, later, other players' bodies: PlayerBody2, ...).
PLAYER_KEY_RE = re.compile(r"^PlayerBody\w*$")
# Bases kept per session (one per Load Current); older ones are dropped.
MAX_BASES = 6
REALM_KEYS = (
    "LiveClock", "MaxTicks", "Recompute", "EachVisit", "SpriteStyle",
    "StarterChants", "Hotkeys", "LLM", "TickArrival", "TickSpeculate",
)
PROGRAM_KEYS = ("Glossary", "RuleContracts")
MAX_NOTE_CHARS = 1200
MAX_LISTED_CELLS = 8


def new_base_id() -> str:
    return uuid.uuid4().hex


def remember_base(entry: Dict[str, Any], snapshot: Dict[str, Any], member_id: str = "") -> str:
    """Store a Load Current snapshot as an edit base in the session entry; return its id.
    Each base belongs to the member who loaded it (multiplayer)."""
    base_id = new_base_id()
    bases = entry.setdefault("live_edit_bases", {})
    bases[base_id] = {
        "level_name": snapshot.get("level_name", ""),
        "edit_version": int(entry.get("edit_version", 0)),
        "member_id": member_id,
        "snapshot": copy.deepcopy(snapshot),
    }
    while len(bases) > MAX_BASES:
        bases.pop(next(iter(bases)))
    return base_id


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    return a == b


def _blank(v: Any) -> bool:
    return v is None or v is False or v == "" or v == [] or v == {}


def cell_tokens(cell: Any) -> List[str]:
    return [t.strip() for t in str(cell or "").split(";") if t.strip()]


def _cell(grid: List[List[Any]], y: int, x: int) -> Optional[str]:
    if 0 <= y < len(grid) and isinstance(grid[y], list) and 0 <= x < len(grid[y]):
        return str(grid[y][x] or "")
    return None


def _positions(grid: List[List[Any]], key: str) -> List[Tuple[int, int]]:
    out = []
    for y, row in enumerate(grid or []):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            if key in cell_tokens(cell):
                out.append((y, x))
    return out


def _strip(grid: List[List[str]], names: set) -> None:
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            toks = cell_tokens(cell)
            if any(t in names for t in toks):
                row[x] = ";".join(t for t in toks if t not in names)


def _place(grid: List[List[str]], key: str, pos: Tuple[int, int]) -> bool:
    y, x = pos
    if _cell(grid, y, x) is None:
        return False
    toks = cell_tokens(grid[y][x])
    if key not in toks:
        toks.append(key)
    grid[y][x] = ";".join(toks)
    return True


def _move_to(grid: List[List[str]], key: str, targets: List[Tuple[int, int]]) -> None:
    """Leave key only in the target cells (cells that already hold it keep their order)."""
    wanted = set(targets)
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            if (y, x) not in wanted and key in cell_tokens(cell):
                row[x] = ";".join(t for t in cell_tokens(cell) if t != key)
    for p in targets:
        _place(grid, key, p)


@dataclass
class LivePatch:
    behaviors: Dict[str, str]
    objects: Dict[str, Any]
    states: Dict[str, Any]
    grid: List[List[str]]
    template: Dict[str, Any]
    player_instructions: Optional[str] = None  # None: untouched
    initial_message: Optional[str] = None
    entrypoint: Optional[bool] = None
    program: Dict[str, Any] = field(default_factory=dict)
    applied: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)


def compute_live_patch(
    base: Dict[str, Any], edited: Dict[str, Any], live: Dict[str, Any], template: Dict[str, Any],
    extra_player_keys: Any = (),
) -> LivePatch:
    """Merge the designer's changes (base -> edited) into the live world and the room template.

    base: the Load Current snapshot. edited: the applied level (behaviors already validated).
    live: {"Behaviors", "Objects", "States", "Grid"} of the running room. template: the room's
    overlay or disk template. Nothing passed in is modified.
    """
    applied: List[str] = []
    conflicts: List[str] = []

    # --- Behaviors: per rule key ---
    lb = copy.deepcopy(live.get("Behaviors") or {})
    tb = copy.deepcopy(template.get("Behaviors") or {})
    bb = base.get("Behaviors") or {}
    eb = edited.get("Behaviors") or {}
    for k in sorted(set(bb) | set(eb)):
        if k in bb and k in eb and _same(bb[k], eb[k]):
            continue
        if k in bb and k in lb and not _same(lb[k], bb[k]):
            conflicts.append(f"rule {k} had changed during play; your edit replaced it")
        if k not in eb:
            applied.append(f"removed rule {k}")
            lb.pop(k, None)
            tb.pop(k, None)
        else:
            applied.append(("changed rule " if k in bb else "added rule ") + k)
            lb[k] = eb[k]
            tb[k] = eb[k]

    # --- Objects: per object, per field ---
    lo = copy.deepcopy(live.get("Objects") or {})
    ls = copy.deepcopy(live.get("States") or {})
    to = copy.deepcopy(template.get("Objects") or {})
    bo = base.get("Objects") or {}
    eo = edited.get("Objects") or {}
    deleted: set = set()
    for name in sorted(set(bo) | set(eo)):
        if name in bo and name not in eo:
            deleted.add(name)
            applied.append(f"removed object {name}")
            lo.pop(name, None)
            ls.pop(name, None)
            to.pop(name, None)
            continue
        e_obj = eo[name]
        if name not in bo:
            if name in lo:
                conflicts.append(f"object {name} appeared during play; your version replaced it")
            applied.append(f"added object {name}")
            lo[name] = copy.deepcopy(e_obj)
            to[name] = copy.deepcopy(e_obj)
            if isinstance(e_obj, dict) and "state" in e_obj:
                ls[name] = e_obj["state"]
            continue
        b_obj = bo[name]
        if not isinstance(b_obj, dict) or not isinstance(e_obj, dict):
            if not _same(b_obj, e_obj):
                applied.append(f"changed object {name}")
                lo[name] = copy.deepcopy(e_obj)
                to[name] = copy.deepcopy(e_obj)
            continue
        # A field the editor left out is not touched: the edit only sets fields, it never drops them.
        touched = [f for f in e_obj if not _same(b_obj.get(f), e_obj[f])
                   and not (f not in b_obj and _blank(e_obj[f]))]
        if not touched:
            continue
        if name not in lo or not isinstance(lo[name], dict):
            conflicts.append(f"object {name} was removed during play; your edit brought it back")
            lo[name] = copy.deepcopy(e_obj)
            if "state" in e_obj:
                ls[name] = e_obj["state"]
        else:
            for f in touched:
                if not _same(lo[name].get(f), b_obj.get(f)):
                    conflicts.append(f"{name}.{f} had changed during play; your edit replaced it")
                lo[name][f] = copy.deepcopy(e_obj[f])
                if f == "state":
                    ls[name] = e_obj[f]
        t_obj = to.get(name)
        if isinstance(t_obj, dict):
            for f in touched:
                t_obj[f] = copy.deepcopy(e_obj[f])
        else:
            to[name] = copy.deepcopy(e_obj)
        applied.append(f"changed {name} ({', '.join(touched)})")

    # --- Grid: per cell ---
    bg = base.get("Grid") or []
    eg = edited.get("Grid") or []
    lg = live.get("Grid") or []
    merged: List[List[str]] = []
    touched_cells: List[Tuple[int, int]] = []
    for y, row in enumerate(eg):
        out_row: List[str] = []
        for x, ecell in enumerate(row if isinstance(row, list) else []):
            bcell = _cell(bg, y, x)
            lcell = _cell(lg, y, x)
            if bcell is not None and cell_tokens(bcell) == cell_tokens(ecell):
                out_row.append(lcell if lcell is not None else str(ecell or ""))
                continue
            touched_cells.append((y, x))
            if bcell is not None and lcell is not None and cell_tokens(lcell) != cell_tokens(bcell):
                conflicts.append(f"cell {y},{x} had changed during play; your edit replaced it")
            out_row.append(str(ecell or ""))
        merged.append(out_row)
    resized = len(eg) != len(bg) or any(
        len(eg[y]) != len(bg[y]) for y in range(min(len(eg), len(bg))) if isinstance(eg[y], list) and isinstance(bg[y], list))
    if resized:
        applied.append(f"resized the grid to {len(eg)} rows")
    if touched_cells:
        listed = ", ".join(f"{y},{x}" for y, x in touched_cells[:MAX_LISTED_CELLS])
        more = f" and {len(touched_cells) - MAX_LISTED_CELLS} more" if len(touched_cells) > MAX_LISTED_CELLS else ""
        applied.append(f"changed cells {listed}{more}")

    # Player bodies stay where play put them, unless the designer moved them.
    extra = {k for k in (extra_player_keys or ()) if k}
    player_keys = sorted(k for k in (set(lo) | set(bo) | set(eo)) if PLAYER_KEY_RE.match(k) or k in extra)
    moved = any(_positions(bg, k) != _positions(eg, k) for k in player_keys)
    for k in player_keys:
        targets = _positions(eg, k) if moved else _positions(lg, k)
        if targets and not any(_cell(merged, y, x) is not None for y, x in targets):
            conflicts.append(f"{k} was outside the edited grid; placed where your edit has it")
            targets = _positions(eg, k)
        _move_to(merged, k, targets)
        if moved:
            applied.append("moved the player")
    if deleted:
        _strip(merged, deleted)

    # --- Template (overlay): the same design changes, without play state ---
    tg = copy.deepcopy(template.get("Grid") or [])
    if resized:
        stripped = [[";".join(t for t in cell_tokens(c) if t not in player_keys) for c in (r if isinstance(r, list) else [])] for r in eg]
        for y, r in enumerate(stripped):
            for x in range(len(r)):
                old = _cell(tg, y, x)
                if old is not None:
                    r[x] = old
        tg = stripped
    t_players = {k: _positions(tg, k) for k in player_keys}
    for y, x in touched_cells:
        if _cell(tg, y, x) is None:
            continue
        toks = [t for t in cell_tokens(eg[y][x]) if t not in player_keys]
        keep = [k for k in player_keys if not moved and (y, x) in t_players.get(k, [])]
        tg[y][x] = ";".join(toks + keep)
    if moved:
        for k in player_keys:
            _move_to(tg, k, _positions(eg, k))
    if deleted:
        _strip(tg, deleted)

    new_template = copy.deepcopy(template)
    new_template["Behaviors"] = tb
    new_template["Objects"] = to
    new_template["Grid"] = tg

    patch = LivePatch(behaviors=lb, objects=lo, states=ls, grid=merged, template=new_template)

    # --- Messages and per-realm keys ---
    if not _same(base.get("PlayerInstructions", ""), edited.get("PlayerInstructions", "")):
        patch.player_instructions = str(edited.get("PlayerInstructions") or "")[:2048]
        new_template["PlayerInstructions"] = patch.player_instructions
        applied.append("changed the player instructions")
    if not _same(base.get("InitialMessage", ""), edited.get("InitialMessage", "")):
        patch.initial_message = str(edited.get("InitialMessage") or "")[:2048]
        new_template["InitialMessage"] = patch.initial_message
        applied.append("changed the opening text (shown on the next visit)")
    if bool(base.get("Entrypoint", False)) != bool(edited.get("Entrypoint", False)):
        patch.entrypoint = bool(edited.get("Entrypoint"))
        new_template["Entrypoint"] = patch.entrypoint
        applied.append("changed Entrypoint")
    for key in PROGRAM_KEYS:
        bv, ev = base.get(key) or {}, edited.get(key) or {}
        if not _same(bv, ev):
            patch.program[key] = copy.deepcopy(ev)
            new_template[key] = copy.deepcopy(ev)
            applied.append(f"changed {key}")
    for key in REALM_KEYS:
        bv, ev = base.get(key), edited.get(key)
        if _same(bv, ev):
            continue
        if ev is None:
            new_template.pop(key, None)
        else:
            new_template[key] = copy.deepcopy(ev)
        applied.append(f"changed {key}")

    patch.applied = applied
    patch.conflicts = conflicts
    return patch


def designer_note(applied: List[str]) -> str:
    """One-shot note for the next turn prompt (cleared once a turn has used it)."""
    summary = "; ".join(applied)
    if len(summary) > MAX_NOTE_CHARS:
        summary = summary[: MAX_NOTE_CHARS - 1] + "…"
    return (
        "Designer edit: between ticks the scene designer changed this room: "
        f"{summary}. The Rules, Objects and Grid above already include these changes; "
        "treat them as true and do not undo them."
    )
