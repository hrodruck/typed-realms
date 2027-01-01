"""Realm-defined geometric notices with false-to-true edge triggering and hysteresis.

Notices are purely informational and go into the room's inbox for the next scheduled call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .board import Board, chebyshev, controlled_by_name
from .marks import ActiveMark


@dataclass(frozen=True)
class NoticeRule:
    name: str
    kind: str  # "distance" | "in_mark" | "in_region"
    actor_kind: str = "any"   # "player" | "non_player_actor" | "<Kind field>" | "any"
    other_kind: str = "any"
    threshold: int = 1
    hysteresis: int = 1
    mark_name: str = ""
    region: tuple[int, int, int, int] = (0, 0, -1, -1)


def load_notice_rules(level_data: dict[str, Any]) -> list[NoticeRule]:
    raw = level_data.get("Notices")
    if not isinstance(raw, list):
        return []
    rules: list[NoticeRule] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        kind = str(item.get("kind", "")).strip().lower()
        if not name or kind not in ("distance", "in_mark", "in_region"):
            continue
        reg = item.get("region")
        region_t = (0, 0, -1, -1)
        if isinstance(reg, (list, tuple)) and len(reg) == 4:
            try:
                region_t = (int(reg[0]), int(reg[1]), int(reg[2]), int(reg[3]))
            except (TypeError, ValueError):
                pass
        rules.append(NoticeRule(
            name=name,
            kind=kind,
            actor_kind=str(item.get("actor_kind", "any") or "any").strip().lower(),
            other_kind=str(item.get("other_kind", "any") or "any").strip().lower(),
            threshold=int(item.get("threshold", 1) or 1),
            hysteresis=max(0, int(item.get("hysteresis", 1) if item.get("hysteresis") is not None else 1)),
            mark_name=str(item.get("mark", item.get("mark_name", "")) or "").strip(),
            region=region_t,
        ))
    return rules


def _matches_actor_kind(key: str, obj: dict[str, Any], wanted: str) -> bool:
    if not isinstance(obj, dict) or obj.get("in_grid") is False:
        return False
    is_player = bool(controlled_by_name(obj))
    has_speed = obj.get("Speed") is not None
    obj_kind = str(obj.get("Kind", "") or "").strip().lower()
    if wanted == "any":
        return has_speed or is_player
    if wanted == "player":
        return is_player
    if wanted in ("non_player_actor", "creature", "npc"):
        if obj_kind:
            return obj_kind == wanted or (wanted == "non_player_actor" and not is_player and has_speed)
        return (not is_player) and has_speed
    return obj_kind == wanted


class NoticeTracker:
    """Tracks active geometric notice keys so notices fire only on false -> true transitions."""

    def __init__(self) -> None:
        self.active: set[tuple[str, str, str]] = set()

    def clone(self) -> "NoticeTracker":
        copy_t = NoticeTracker()
        copy_t.active = set(self.active)
        return copy_t

    def evaluate(
        self,
        board: Board,
        rules: list[NoticeRule],
        active_marks: dict[str, ActiveMark],
        world_time: float,
    ) -> list[dict[str, Any]]:
        fired: list[dict[str, Any]] = []
        # Collect actors currently on the grid.
        actor_pos: dict[str, tuple[int, int]] = {}
        for key, obj in board.objects.items():
            if not isinstance(obj, dict) or obj.get("in_grid") is False:
                continue
            if obj.get("Speed") is not None or controlled_by_name(obj) or obj.get("Kind"):
                pos = board.find_actor(key)
                if pos is not None:
                    actor_pos[key] = pos

        seen_keys: set[tuple[str, str, str]] = set()

        for rule in rules:
            if rule.kind == "distance":
                left = [k for k in actor_pos if _matches_actor_kind(k, board.objects[k], rule.actor_kind)]
                right = [k for k in actor_pos if _matches_actor_kind(k, board.objects[k], rule.other_kind)]
                for a in left:
                    for b in right:
                        if a == b:
                            continue
                        pair_key = (rule.name, a, b)
                        seen_keys.add(pair_key)
                        dist = chebyshev(actor_pos[a], actor_pos[b])
                        if pair_key not in self.active:
                            if dist <= rule.threshold:
                                self.active.add(pair_key)
                                fired.append({
                                    "kind": "notice",
                                    "name": rule.name,
                                    "actor": a,
                                    "other": b,
                                    "distance": dist,
                                    "at": round(world_time, 2),
                                })
                        else:
                            if dist > rule.threshold + rule.hysteresis:
                                self.active.discard(pair_key)

            elif rule.kind == "in_mark":
                mark_tiles: set[tuple[int, int]] = set()
                for m in active_marks.values():
                    if not rule.mark_name or m.mark_name == rule.mark_name or m.object_key == rule.mark_name:
                        mark_tiles.update(m.tiles)
                actors = [k for k in actor_pos if _matches_actor_kind(k, board.objects[k], rule.actor_kind)]
                for a in actors:
                    mkey = (rule.name, a, rule.mark_name)
                    seen_keys.add(mkey)
                    inside = actor_pos[a] in mark_tiles
                    if mkey not in self.active and inside:
                        self.active.add(mkey)
                        fired.append({
                            "kind": "notice",
                            "name": rule.name,
                            "actor": a,
                            "mark": rule.mark_name,
                            "at": round(world_time, 2),
                        })
                    elif mkey in self.active and not inside:
                        self.active.discard(mkey)

            elif rule.kind == "in_region":
                r0, c0, r1, c1 = rule.region
                actors = [k for k in actor_pos if _matches_actor_kind(k, board.objects[k], rule.actor_kind)]
                for a in actors:
                    rkey = (rule.name, a, "region")
                    seen_keys.add(rkey)
                    pr, pc = actor_pos[a]
                    inside = (r0 <= pr <= r1) and (c0 <= pc <= c1)
                    if rkey not in self.active and inside:
                        self.active.add(rkey)
                        fired.append({
                            "kind": "notice",
                            "name": rule.name,
                            "actor": a,
                            "at": round(world_time, 2),
                        })
                    elif rkey in self.active and not inside:
                        self.active.discard(rkey)

        # Drop stale keys for actors that left the room.
        self.active.intersection_update(seen_keys)
        return fired
