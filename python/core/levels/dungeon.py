"""Find where a dungeon starts, for "Play from start" in the level editor.

Levels link to each other only through free text in their Behaviors ("NorthExit leads to
'one_tool_exit'", "Set NewLevel to 02_wine_vault"). A level links to another when one of its
behavior texts names that level as a whole word. A dungeon's start is an Entrypoint level from
which the edited level can be reached by following those links.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

_NAME_CHARS = "A-Za-z0-9_"


def _texts(level: Mapping[str, Any]) -> Iterable[str]:
    behaviors = level.get("Behaviors")
    if isinstance(behaviors, Mapping):
        for value in behaviors.values():
            if isinstance(value, str):
                yield value


def _mentions(text: str, name: str) -> bool:
    pattern = rf"(?<![{_NAME_CHARS}]){re.escape(name)}(?![{_NAME_CHARS}])"
    return re.search(pattern, text) is not None


def level_links(levels: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    """Map each level to the other known levels its behaviors name."""
    names = [n for n in levels if n]
    links: dict[str, set[str]] = {}
    for source, level in levels.items():
        joined = "\n".join(_texts(level if isinstance(level, Mapping) else {}))
        links[source] = {n for n in names if n != source and n in joined and _mentions(joined, n)}
    return links


def reachable_from(start: str, links: Mapping[str, set[str]]) -> set[str]:
    seen = {start}
    queue = deque([start])
    while queue:
        for nxt in links.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def entrypoint_names(levels: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(n for n, lvl in levels.items() if isinstance(lvl, Mapping) and bool(lvl.get("Entrypoint")))


def dungeon_entrypoints(level_name: str, levels: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Entrypoint levels whose links reach `level_name` (an Entrypoint level starts its own dungeon)."""
    level = levels.get(level_name)
    if isinstance(level, Mapping) and bool(level.get("Entrypoint")):
        return [level_name]
    links = level_links(levels)
    return [e for e in entrypoint_names(levels) if level_name in reachable_from(e, links)]


@dataclass
class PlayFromStart:
    """Where "Play from start" begins, and why."""

    entrypoint: str | None
    reason: str  # "edited_level_is_entrypoint", "single_dungeon", "last_entrypoint", "first_candidate", "none"
    candidates: list[str] = field(default_factory=list)
    entrypoints: list[str] = field(default_factory=list)


def resolve_play_from_start(
    level_name: str,
    levels: Mapping[str, Mapping[str, Any]],
    last_entrypoint: str | None = None,
) -> PlayFromStart:
    """Pick the start room for playing the dungeon that contains `level_name`.

    One matching Entrypoint wins. With none or several, the last entrypoint played is used when it
    is a valid choice (one of the matches, or any Entrypoint when nothing matched). Otherwise the
    first match (alphabetical) is used, and with no match and no usable last entrypoint, nothing is
    chosen and the designer picks from `entrypoints`.
    """
    all_entrypoints = entrypoint_names(levels)
    candidates = dungeon_entrypoints(level_name, levels)
    last = (last_entrypoint or "").strip()
    if len(candidates) == 1:
        reason = "edited_level_is_entrypoint" if candidates[0] == level_name else "single_dungeon"
        return PlayFromStart(candidates[0], reason, candidates, all_entrypoints)
    pool = candidates or all_entrypoints
    if last and last in pool:
        return PlayFromStart(last, "last_entrypoint", candidates, all_entrypoints)
    if candidates:
        return PlayFromStart(candidates[0], "first_candidate", candidates, all_entrypoints)
    return PlayFromStart(None, "none", candidates, all_entrypoints)


def merge_levels(
    published: Mapping[str, Mapping[str, Any]],
    library: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Mapping[str, Any]]:
    """Library levels overlay published ones with the same name (as in a synced session)."""
    merged: dict[str, Mapping[str, Any]] = dict(published)
    for name, level in (library or {}).items():
        if isinstance(level, Mapping):
            merged[str(name)] = level
    return merged


# A dungeon is the set of levels connected to each other by links, in either direction.
# At most this many levels per dungeon, and at most one Entrypoint (Rodrigo, Nov 27, 2026).
DUNGEON_MAX_LEVELS = 10
MAX_ENTRYPOINTS_PER_DUNGEON = 1


def _neighbors(levels: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    neighbors: dict[str, set[str]] = {n: set() for n in levels}
    for source, targets in level_links(levels).items():
        for target in targets:
            neighbors[source].add(target)
            neighbors[target].add(source)
    return neighbors


def dungeon_of(
    level_name: str,
    levels: Mapping[str, Mapping[str, Any]],
    neighbors: Mapping[str, set[str]] | None = None,
) -> set[str]:
    """Names of every level connected to `level_name` through links in either direction (itself included)."""
    if not level_name:
        return set()
    if level_name not in levels:
        return {level_name}
    return reachable_from(level_name, neighbors if neighbors is not None else _neighbors(levels))


def dungeons(levels: Mapping[str, Mapping[str, Any]]) -> list[set[str]]:
    """Every dungeon (connected group of levels), largest first, then by name."""
    seen: set[str] = set()
    groups: list[set[str]] = []
    neighbors = _neighbors(levels)
    for name in sorted(levels):
        if name and name not in seen:
            group = dungeon_of(name, levels, neighbors)
            seen |= group
            groups.append(group)
    return sorted(groups, key=lambda g: (-len(g), min(g)))


def entrypoints_in(names: Iterable[str], levels: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return sorted(
        n for n in names if isinstance(levels.get(n), Mapping) and bool(levels[n].get("Entrypoint"))
    )


def check_dungeon_change(
    level_names: Iterable[str],
    before: Mapping[str, Mapping[str, Any]],
    after: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Problems that a change (levels `before` -> `after`) creates in the dungeons of `level_names`.

    The one shared check for the dungeon rules: at most DUNGEON_MAX_LEVELS levels and at most one
    Entrypoint per dungeon. Only problems the change makes worse are reported, so a dungeon that
    already broke a rule (for example two published entrypoints) can still be edited, but it cannot
    grow past the cap or gain another entrypoint. Returns [] when the change is fine.
    """
    problems: list[str] = []
    checked: set[str] = set()
    after_nb = _neighbors(after)
    before_nb = _neighbors(before)
    for name in level_names:
        if not name or name in checked or name not in after:
            continue
        group = dungeon_of(name, after, after_nb)
        checked |= group
        # The same levels before the change; a merge joins several old dungeons.
        old_groups = [dungeon_of(n, before, before_nb) for n in group if n in before]
        old_size = max((len(g) for g in old_groups), default=0)
        old_entries = max((len(entrypoints_in(g, before)) for g in old_groups), default=0)
        entries = entrypoints_in(group, after)
        if len(group) > DUNGEON_MAX_LEVELS and len(group) > old_size:
            problems.append(
                f"A dungeon can have at most {DUNGEON_MAX_LEVELS} levels; this change would make the dungeon "
                f"of '{name}' {len(group)} levels."
            )
        if len(entries) > MAX_ENTRYPOINTS_PER_DUNGEON and len(entries) > old_entries:
            problems.append(
                f"A dungeon can have only one entry level; this change would give the dungeon of '{name}' "
                f"{len(entries)}: {', '.join(entries)}. Unmark all but one first."
            )
    return problems


def entrypoint_warning(level_name: str, levels: Mapping[str, Mapping[str, Any]]) -> str:
    """A note for Play from start when the dungeon of `level_name` has no entry level, or several."""
    group = dungeon_of(level_name, levels)
    entries = entrypoints_in(group, levels)
    if not entries:
        return "This dungeon has no entry level yet. Mark its first room as Entrypoint."
    if len(entries) > MAX_ENTRYPOINTS_PER_DUNGEON:
        return f"This dungeon has {len(entries)} entry levels ({', '.join(entries)}); keep only one."
    return ""
