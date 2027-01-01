"""Room simulation, exact projection to s + c, takeover, model-set alarm, wake questions, and multi-room world.

Invariants:
- One rule: whoever owns the future gets the input.
  - Dormant: arrow steps execute instantly in code (no main call); NPCs run active primitives;
    wake questions are checked only on board/state change, throttled by question_check_interval_s.
  - Scheduled: arrow steps queue for the next call and apply atomically at takeover (s + c),
    included in both the inbox and exact s + c projection.
- Every entity belongs to at most one room at any time (atomic change_room).
- Takeover happens strictly at world_time == s + c, discarding old events with at >= s + c.
- Only narration events are shown as player narration; closing lines are derived from state.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .board import Board, parse_direction, player_body_keys
from .clock import LockstepConfig, WorldClock
from .library import ActiveMovement, LibraryEntry, load_movement_library, step_movement
from .marks import ActiveMark, MarkSpec, load_mark_specs, sync_marks_to_board
from .notices import NoticeRule, NoticeTracker, load_notice_rules
from .state_view import find_inventory_key, format_player_narration

# The inbox holds only world events; engine wake reasons (scheduled check, watch hits) live apart.
WAKE_INBOX_KINDS = frozenset({"notice", "outcome", "command", "command_interrupted"})


@dataclass
class ScheduledEvent:
    at: float
    kind: str  # "set_state" | "place" | "remove" | "mark" | "clear_mark" | "narrate" | "change_room" | "queued_step"
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScheduledMovement:
    at: float
    actor: str
    entry: str
    target: Optional[str] = None
    command_id: Optional[str] = None


@dataclass
class RoomPlan:
    takeover_at: float
    events: list[ScheduledEvent] = field(default_factory=list)
    movements: list[ScheduledMovement] = field(default_factory=list)
    done_commands: list[str] = field(default_factory=list)
    next_cutoff: Optional[float] = None
    # "now" | "after" | "never" (safe default: "now")
    next_judgment_mode: str = "now"
    alarm_delay_s: Optional[float] = None
    # None means keep existing temporary watch questions; a list replaces them.
    watch: Optional[list[str]] = None


@dataclass
class OpenCommand:
    id: str
    actor: str
    text: str
    received_at: float


class RoomSim:
    """Deterministic simulation of a single room."""

    def __init__(self, room_id: str, level_data: dict[str, Any]) -> None:
        self.room_id: str = room_id
        self.level_data: dict[str, Any] = copy.deepcopy(level_data)
        self.config: LockstepConfig = LockstepConfig.from_level(self.level_data)
        self.clock: WorldClock = WorldClock(self.config)
        self.board: Board = Board(
            self.level_data.get("Grid") or [],
            self.level_data.get("Objects") or {},
        )
        self.library: dict[str, LibraryEntry] = load_movement_library(self.level_data)
        self.mark_specs: dict[str, MarkSpec] = load_mark_specs(self.level_data)
        self.notice_rules: list[NoticeRule] = load_notice_rules(self.level_data)
        self.anchors: dict[str, tuple[int, int]] = self._load_anchors(self.level_data)
        self.standing_questions: list[str] = [
            str(q).strip() for q in (self.level_data.get("WakeQuestions") or []) if str(q).strip()
        ]
        self.temp_questions: list[str] = []

        self.active_movements: dict[str, ActiveMovement] = {}
        self.active_marks: dict[str, ActiveMark] = {}
        self.attachments: dict[str, set[str]] = {}
        self.notice_tracker: NoticeTracker = NoticeTracker()

        self.committed_events: list[ScheduledEvent] = []
        self.committed_movements: list[ScheduledMovement] = []
        self.recent_events: list[dict[str, Any]] = []
        self.inbox: list[dict[str, Any]] = []
        self.wake_reasons: list[dict[str, Any]] = []
        self.open_commands: dict[str, OpenCommand] = {}
        self.step_cooldown_until: dict[str, float] = {}
        self.queued_steps: dict[str, dict[str, Any]] = {}

        # Track board/state changes so wake questions are checked ONLY on change, throttled.
        self.state_revision: int = 0
        self.last_question_check_revision: int = 0
        self.last_question_check_time: float = -1e9

        initial_msg = str(self.level_data.get("InitialMessage", "") or "").strip()
        self.player_narrations: dict[str, str] = {}
        self.player_salience: dict[str, str] = {}
        self.ambient_narrative: str = ""
        self.initial_message: str = initial_msg

        self.pending_animations: list[dict[str, Any]] = []
        self.pending_room_transfers: list[dict[str, Any]] = []
        self.has_ended: bool = False
        self.has_won: bool = False
        self.has_lost: bool = False
        self.dirty: bool = True

        if initial_msg:
            for body_key in self.player_bodies():
                self.player_narrations[body_key] = format_player_narration(
                    initial_msg, self.board.objects, body_key
                )
                self.player_salience[body_key] = "normal"

        sync_marks_to_board(self.board, self.active_marks, self.mark_specs)

    def _mark_state_changed(self) -> None:
        self.state_revision += 1
        self.dirty = True

    @staticmethod
    def _load_anchors(level_data: dict[str, Any]) -> dict[str, tuple[int, int]]:
        raw = level_data.get("Anchors")
        out: dict[str, tuple[int, int]] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, (list, tuple)) and len(v) == 2:
                    try:
                        out[str(k)] = (int(v[0]), int(v[1]))
                    except (TypeError, ValueError):
                        pass
        return out

    @property
    def mark_object_keys(self) -> set[str]:
        keys = {spec.object_key for spec in self.mark_specs.values()}
        for m in self.active_marks.values():
            keys.add(m.object_key)
        return keys

    def player_bodies(self) -> list[str]:
        return [
            k for k in player_body_keys(self.board.objects)
            if self.board.find_actor(k) is not None
        ]

    def has_players(self) -> bool:
        return bool(self.player_bodies())

    def all_wake_questions(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for q in self.standing_questions + self.temp_questions:
            if q and q not in seen:
                seen.add(q)
                out.append(q)
        return out

    def should_check_questions(self, now_world: float) -> bool:
        """True iff dormant, players present, questions exist, board/state changed, and throttle elapsed."""
        if not self.clock.is_dormant or not self.has_players():
            return False
        if not self.all_wake_questions():
            return False
        if self.state_revision == self.last_question_check_revision:
            return False
        return (now_world - self.last_question_check_time) + 1e-9 >= self.config.question_check_interval_s

    def record_question_check(self, now_world: float) -> None:
        """Note that a check started now (throttle); the revision is marked checked only on success."""
        self.last_question_check_time = now_world

    def confirm_question_check(self, revision: int) -> None:
        """Mark the board revision a successful check covered; a failed check leaves it for retry."""
        self.last_question_check_revision = max(self.last_question_check_revision, revision)

    def has_wake_trigger(self) -> bool:
        """True when a notice, outcome, command, or interruption is waiting, or a wake reason is pending."""
        if self.wake_reasons:
            return True
        return any(item.get("kind") in WAKE_INBOX_KINDS for item in self.inbox)

    def add_wake_reason(self, reason: dict[str, Any]) -> None:
        """Record why the model is being called (not a world event)."""
        self.wake_reasons.append(reason)
        self.dirty = True

    def drain_wake_reasons(self) -> list[dict[str, Any]]:
        items = list(self.wake_reasons)
        self.wake_reasons.clear()
        return items

    def requeue_wake_reasons(self, items: list[dict[str, Any]]) -> None:
        if items:
            self.wake_reasons = list(items) + self.wake_reasons

    def enqueue_command(self, actor: str, text: str) -> OpenCommand:
        """Record a typed player command for the next scheduled call (wakes if dormant)."""
        clean = str(text or "").strip()
        prev = self.open_commands.get(actor)
        cmd = OpenCommand(
            id=f"cmd-{uuid.uuid4().hex[:8]}",
            actor=actor,
            text=clean,
            received_at=round(self.clock.world_time, 2),
        )
        self.open_commands[actor] = cmd
        entry: dict[str, Any] = {
            "kind": "command",
            "id": cmd.id,
            "actor": actor,
            "text": clean,
            "at": cmd.received_at,
        }
        if prev is not None:
            entry["replaced_command"] = prev.text
        self.inbox.append(entry)
        self._mark_state_changed()
        return cmd

    def handle_arrow_step(self, actor: str, direction: Any) -> dict[str, Any]:
        """Route an arrow press by who owns the future: instant while dormant, queued while scheduled."""
        if self.clock.is_scheduled:
            return self.queue_scheduled_step(actor, direction)
        return self.instant_step(actor, direction)

    def queue_scheduled_step(self, actor: str, direction: Any) -> dict[str, Any]:
        """Queue an arrow press while scheduled: applied atomically at the next send's takeover s + c."""
        delta = parse_direction(direction)
        if delta is None:
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "invalid direction"}
        pos = self.board.find_actor(actor)
        if pos is None:
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "actor not in room"}

        dr, dc = delta
        nr, nc = pos[0] + dr, pos[1] + dc
        ignored = set(self.attachments.get(actor, ()))
        if not self.board.is_walkable(nr, nc, actor, self.mark_object_keys, ignored):
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "blocked"}

        now = self.clock.world_time
        rec = {
            "actor": actor,
            "direction": [dr, dc],
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
            "queued_at": round(now, 2),
            "takeover_at": None,
        }
        self.queued_steps[actor] = rec

        cancelled_cmd = self.open_commands.pop(actor, None)
        if cancelled_cmd is not None:
            self.inbox.append({
                "kind": "command_interrupted",
                "actor": actor,
                "command_id": cancelled_cmd.id,
                "command": cancelled_cmd.text,
                "reason": "cancelled by the player's step",
                "at": round(now, 2),
            })

        self.inbox.append({
            "kind": "player_step_queued",
            "actor": actor,
            "direction": [dr, dc],
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
            "at": round(now, 2),
        })
        self._mark_state_changed()
        return {
            "ok": True,
            "blocked": False,
            "queued": True,
            "cooldown_ms": 0,
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
            "cancelled_command": cancelled_cmd.text if cancelled_cmd else None,
        }

    def bind_queued_steps_to_takeover(self, takeover_at: float) -> list[ScheduledEvent]:
        """Bind all unassigned queued arrow steps to this call's takeover_at (s + c)."""
        bound: list[ScheduledEvent] = []
        for actor, rec in list(self.queued_steps.items()):
            if rec.get("takeover_at") is None:
                rec["takeover_at"] = takeover_at
                bound.append(ScheduledEvent(
                    at=takeover_at,
                    kind="queued_step",
                    payload={"actor": actor, "direction": list(rec["direction"])},
                ))
        return bound

    def instant_step(self, actor: str, direction: Any) -> dict[str, Any]:
        """Execute an instant one-tile arrow step while dormant (no main call)."""
        delta = parse_direction(direction)
        if delta is None:
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "invalid direction"}
        pos = self.board.find_actor(actor)
        if pos is None:
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "actor not in room"}

        now = self.clock.world_time
        cd_until = self.step_cooldown_until.get(actor, 0.0)
        if now + 1e-6 < cd_until:
            rem_ms = int(round((cd_until - now) * 1000.0))
            return {"ok": False, "blocked": False, "queued": False, "cooldown_ms": rem_ms, "reason": "cooldown"}

        dr, dc = delta
        nr, nc = pos[0] + dr, pos[1] + dc
        ignored = set(self.attachments.get(actor, ()))
        if not self.board.is_walkable(nr, nc, actor, self.mark_object_keys, ignored):
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0, "reason": "blocked"}

        dur = self.board.step_duration(actor, dr, dc, 1.0)
        self.board.move_actor(actor, (nr, nc), self.attachments)
        self.step_cooldown_until[actor] = round(now + dur, 4)

        self.active_movements.pop(actor, None)
        self.committed_movements = [m for m in self.committed_movements if m.actor != actor]

        cancelled_cmd = self.open_commands.pop(actor, None)
        if cancelled_cmd is not None:
            self.inbox.append({
                "kind": "command_interrupted",
                "actor": actor,
                "command_id": cancelled_cmd.id,
                "command": cancelled_cmd.text,
                "reason": "cancelled by the player's step",
                "at": round(now, 2),
            })

        sync_marks_to_board(self.board, self.active_marks, self.mark_specs)
        notices = self.notice_tracker.evaluate(self.board, self.notice_rules, self.active_marks, now)
        self.inbox.extend(notices)

        anim = {
            "actor": actor,
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
            "animation": "walk",
            "duration_s": dur,
        }
        self.pending_animations.append(anim)
        self._record_recent({
            "at": round(now, 2),
            "kind": "player_step",
            "actor": actor,
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
        })
        self._mark_state_changed()
        return {
            "ok": True,
            "blocked": False,
            "queued": False,
            "cooldown_ms": int(round(dur * 1000.0)),
            "from": [pos[0], pos[1]],
            "to": [nr, nc],
            "cancelled_command": cancelled_cmd.text if cancelled_cmd else None,
        }

    def _record_recent(self, item: dict[str, Any]) -> None:
        self.recent_events.append(item)
        if len(self.recent_events) > 40:
            self.recent_events = self.recent_events[-40:]

    def apply_takeover(self, plan: RoomPlan, *, bound_steps: Optional[list[ScheduledEvent]] = None) -> None:
        """Apply a model plan at fixed world time s + c, discarding old events at >= s + c."""
        cutoff_t = plan.takeover_at
        self.committed_events = [e for e in self.committed_events if e.at < cutoff_t - 1e-9]
        self.committed_movements = [m for m in self.committed_movements if m.at < cutoff_t - 1e-9]

        for st_ev in (bound_steps or []):
            self.committed_events.append(ScheduledEvent(at=round(cutoff_t, 4), kind="queued_step", payload=dict(st_ev.payload)))

        for ev in plan.events:
            at = max(cutoff_t, float(ev.at))
            self.committed_events.append(ScheduledEvent(at=round(at, 4), kind=ev.kind, payload=dict(ev.payload)))
        self.committed_events.sort(key=lambda e: (e.at, 0 if e.kind == "queued_step" else 1))

        for mv in plan.movements:
            at = max(cutoff_t, float(mv.at))
            self.committed_movements.append(
                ScheduledMovement(at=round(at, 4), actor=mv.actor, entry=mv.entry, target=mv.target, command_id=mv.command_id)
            )
        self.committed_movements.sort(key=lambda m: m.at)

        done_set = {str(x).strip() for x in plan.done_commands if str(x).strip()}
        if done_set:
            to_remove = [
                actor for actor, cmd in self.open_commands.items()
                if cmd.id in done_set or actor in done_set
            ]
            for actor in to_remove:
                self.open_commands.pop(actor, None)

        if plan.watch is not None:
            self.temp_questions = [str(q).strip() for q in plan.watch if str(q).strip()]

        self.clock.complete_takeover(plan.next_cutoff)
        self._mark_state_changed()

    def apply_next_judgment(self, plan: RoomPlan) -> bool:
        """Apply the model's next_judgment ('now' | 'after' N s | 'never').

        Returns True iff the room transitioned to dormant.
        """
        if plan.next_judgment_mode == "now":
            return False
        if self.open_commands or self.queued_steps or self.has_wake_trigger():
            return False
        if plan.next_judgment_mode == "after" and plan.alarm_delay_s is not None and plan.alarm_delay_s > 0:
            alarm_t = round(plan.takeover_at + plan.alarm_delay_s, 6)
            self.clock.sleep(alarm_at=alarm_t)
            self.last_question_check_revision = self.state_revision
            self.dirty = True
            return True
        if plan.next_judgment_mode == "never":
            self.clock.sleep(alarm_at=None)
            self.last_question_check_revision = self.state_revision
            self.dirty = True
            return True
        return False

    def _apply_one_off(self, ev: ScheduledEvent, *, record_for_display: bool) -> dict[str, Any]:
        """Apply a single one-off event to this RoomSim."""
        p = ev.payload
        summary: dict[str, Any] = {"at": round(ev.at, 2), "kind": ev.kind}

        if ev.kind == "queued_step":
            actor = str(p.get("actor") or "").strip()
            delta = parse_direction(p.get("direction"))
            if record_for_display:
                rec = self.queued_steps.get(actor)
                if rec is not None and rec.get("takeover_at") is not None and rec["takeover_at"] <= ev.at + 1e-6:
                    self.queued_steps.pop(actor, None)
            pos = self.board.find_actor(actor) if actor else None
            if actor and delta is not None and pos is not None:
                dr, dc = delta
                nr, nc = pos[0] + dr, pos[1] + dc
                ignored = set(self.attachments.get(actor, ()))
                if self.board.is_walkable(nr, nc, actor, self.mark_object_keys, ignored):
                    dur = self.board.step_duration(actor, dr, dc, 1.0)
                    self.board.move_actor(actor, (nr, nc), self.attachments)
                    self.active_movements.pop(actor, None)
                    summary.update({"actor": actor, "from": [pos[0], pos[1]], "to": [nr, nc]})
                    if record_for_display:
                        self.pending_animations.append({
                            "actor": actor,
                            "from": [pos[0], pos[1]],
                            "to": [nr, nc],
                            "animation": "walk",
                            "duration_s": dur,
                        })
                    self._mark_state_changed()
                else:
                    summary.update({"actor": actor, "blocked": True})

        elif ev.kind == "set_state":
            obj_key = str(p.get("object") or p.get("key") or "").strip()
            if obj_key:
                obj = self.board.objects.get(obj_key)
                if not isinstance(obj, dict):
                    obj = {"state": "", "z_index": int(p.get("z_index", 1) or 1)}
                    self.board.objects[obj_key] = obj
                if "state" in p and p["state"] is not None:
                    obj["state"] = str(p["state"])
                for field_name in ("RigidBody", "Speed", "Sprite", "z_index", "in_grid", "Kind", "ControlledBy", "InventoryKey"):
                    if field_name in p and p[field_name] is not None:
                        obj[field_name] = p[field_name]
                summary["object"] = obj_key
                summary["state"] = obj.get("state", "")
                self._mark_state_changed()

        elif ev.kind == "place":
            obj_key = str(p.get("object") or p.get("key") or "").strip()
            tile = p.get("tile")
            if obj_key and isinstance(tile, (list, tuple)) and len(tile) == 2:
                try:
                    r, c = int(tile[0]), int(tile[1])
                except (TypeError, ValueError):
                    r, c = -1, -1
                if self.board.in_bounds(r, c):
                    if obj_key not in self.board.objects:
                        self.board.objects[obj_key] = {"state": str(p.get("state", "")), "z_index": int(p.get("z_index", 1) or 1)}
                    if p.get("unique", True):
                        self.board.remove(obj_key)
                    self.board.place(obj_key, r, c)
                    summary["object"] = obj_key
                    summary["tile"] = [r, c]
                    self._mark_state_changed()

        elif ev.kind == "remove":
            obj_key = str(p.get("object") or p.get("key") or "").strip()
            tile = p.get("tile")
            if obj_key:
                if isinstance(tile, (list, tuple)) and len(tile) == 2:
                    self.board.remove(obj_key, int(tile[0]), int(tile[1]))
                else:
                    self.board.remove(obj_key)
                    self.active_movements.pop(obj_key, None)
                    for child_set in self.attachments.values():
                        child_set.discard(obj_key)
                    self.attachments.pop(obj_key, None)
                summary["object"] = obj_key
                self._mark_state_changed()

        elif ev.kind == "mark":
            mark_name = str(p.get("mark") or p.get("name") or "").strip()
            spec = self.mark_specs.get(mark_name)
            if spec is not None:
                mark_id = str(p.get("id") or p.get("anchor") or mark_name)
                shape = str(p.get("shape") or spec.default_shape).strip().lower()
                anchor = str(p.get("anchor") or "").strip() or None
                origin_raw = p.get("origin")
                origin: Optional[tuple[int, int]] = None
                if isinstance(origin_raw, (list, tuple)) and len(origin_raw) == 2:
                    origin = (int(origin_raw[0]), int(origin_raw[1]))
                facing_raw = p.get("facing")
                facing = parse_direction(facing_raw) if facing_raw is not None else None
                params = dict(spec.default_params)
                if isinstance(p.get("params"), dict):
                    params.update(p["params"])
                for k in ("tiles", "radius", "length", "range"):
                    if k in p and p[k] is not None:
                        params[k] = p[k]
                self.active_marks[mark_id] = ActiveMark(
                    mark_id=mark_id,
                    mark_name=spec.name,
                    object_key=spec.object_key,
                    shape=shape,
                    origin=origin,
                    anchor=anchor,
                    facing=facing,
                    params=params,
                )
                sync_marks_to_board(self.board, self.active_marks, self.mark_specs)
                summary["mark"] = mark_name
                summary["id"] = mark_id
                if anchor:
                    summary["anchor"] = anchor
                self._mark_state_changed()

        elif ev.kind == "clear_mark":
            mark_id = str(p.get("id") or p.get("anchor") or p.get("mark") or "").strip()
            if not mark_id or mark_id == "all":
                self.active_marks.clear()
            else:
                to_drop = [
                    mid for mid, m in self.active_marks.items()
                    if mid == mark_id or m.mark_name == mark_id or m.anchor == mark_id
                ]
                for mid in to_drop:
                    self.active_marks.pop(mid, None)
            sync_marks_to_board(self.board, self.active_marks, self.mark_specs)
            summary["cleared"] = mark_id or "all"
            self._mark_state_changed()

        elif ev.kind == "narrate":
            text = str(p.get("text") or "").strip()
            salience = str(p.get("salience") or "normal").strip().lower()
            if salience not in ("high", "normal", "ambient"):
                salience = "normal"
            visible_to = p.get("visible_to")
            if text and record_for_display:
                if salience == "ambient":
                    self.ambient_narrative = text.replace("\n", " ").strip()
                else:
                    bodies = self.player_bodies()
                    if isinstance(visible_to, list) and visible_to:
                        targets = [b for b in bodies if b in visible_to]
                    else:
                        targets = bodies
                    for b in targets:
                        self.player_narrations[b] = format_player_narration(text, self.board.objects, b)
                        self.player_salience[b] = salience
                self.dirty = True
            summary["salience"] = salience
            summary["text"] = text[:160]

        elif ev.kind == "change_room":
            actor = str(p.get("actor") or "").strip()
            to_room = str(p.get("to_room") or p.get("room") or "").strip()
            if actor and to_room:
                if record_for_display:
                    self.pending_room_transfers.append({
                        "actor": actor,
                        "to_room": to_room,
                        "to_tile": p.get("to_tile"),
                        "note": str(p.get("note") or ""),
                        "at": round(ev.at, 2),
                    })
                summary["actor"] = actor
                summary["to_room"] = to_room

        return summary

    def advance_to(self, target_time: float, *, record_for_display: bool = True) -> list[dict[str, Any]]:
        """Deterministically advance simulation events and movements up to target_time."""
        played: list[dict[str, Any]] = []
        while True:
            next_ev_t = self.committed_events[0].at if self.committed_events else None
            next_mv_start_t = self.committed_movements[0].at if self.committed_movements else None
            next_step_t: Optional[float] = None
            for actor in sorted(self.active_movements.keys()):
                am = self.active_movements[actor]
                if next_step_t is None or am.next_step_at < next_step_t:
                    next_step_t = am.next_step_at

            candidates = [t for t in (next_ev_t, next_mv_start_t, next_step_t) if t is not None and t <= target_time + 1e-9]
            if not candidates:
                break
            t_now = min(candidates)

            while self.committed_movements and self.committed_movements[0].at <= t_now + 1e-9:
                mv = self.committed_movements.pop(0)
                if mv.entry in self.library and self.board.find_actor(mv.actor) is not None:
                    self.active_movements[mv.actor] = ActiveMovement(
                        actor=mv.actor,
                        entry_name=mv.entry,
                        target=mv.target,
                        started_at=mv.at,
                        next_step_at=mv.at,
                        command_id=mv.command_id,
                    )
                    item = {"at": round(mv.at, 2), "kind": "start_movement", "actor": mv.actor, "entry": mv.entry, "target": mv.target}
                    played.append(item)
                    if record_for_display:
                        self._record_recent(item)

            while self.committed_events and self.committed_events[0].at <= t_now + 1e-9:
                ev = self.committed_events.pop(0)
                item = self._apply_one_off(ev, record_for_display=record_for_display)
                played.append(item)
                if record_for_display and ev.kind != "narrate":
                    self._record_recent(item)

            due_actors = [
                a for a in sorted(self.active_movements.keys())
                if self.active_movements[a].next_step_at <= t_now + 1e-9
            ]
            for actor in due_actors:
                am = self.active_movements.get(actor)
                if am is None:
                    continue
                res = step_movement(
                    self.board, am, t_now, self.library, self.mark_object_keys, self.attachments, self.anchors,
                )
                if res.moved and res.src is not None and res.dst is not None:
                    anim = {
                        "actor": actor,
                        "from": [res.src[0], res.src[1]],
                        "to": [res.dst[0], res.dst[1]],
                        "animation": res.animation,
                        "duration_s": res.duration_s,
                    }
                    if record_for_display:
                        self.pending_animations.append(anim)
                    step_item = {
                        "at": round(t_now, 2),
                        "kind": "step",
                        "actor": actor,
                        "entry": am.entry_name,
                        "from": [res.src[0], res.src[1]],
                        "to": [res.dst[0], res.dst[1]],
                    }
                    played.append(step_item)
                    if record_for_display:
                        self._record_recent(step_item)
                    self._mark_state_changed()
                if res.finished:
                    self.active_movements.pop(actor, None)
                    if res.outcome:
                        out_item = {
                            "kind": "outcome",
                            "actor": actor,
                            "entry": am.entry_name,
                            "target": am.target,
                            "outcome": res.outcome,
                            "at": round(t_now, 2),
                        }
                        if record_for_display:
                            self.inbox.append(out_item)
                            self._record_recent(out_item)
                        played.append(out_item)
                elif res.next_step_at is not None:
                    am.next_step_at = res.next_step_at

            sync_marks_to_board(self.board, self.active_marks, self.mark_specs)
            notices = self.notice_tracker.evaluate(self.board, self.notice_rules, self.active_marks, t_now)
            if notices and record_for_display:
                self.inbox.extend(notices)
                for n in notices:
                    self._record_recent(n)

        sync_marks_to_board(self.board, self.active_marks, self.mark_specs)
        return played

    def project_to(
        self,
        target_time: float,
        extra_events: Optional[list[ScheduledEvent]] = None,
    ) -> tuple[Board, dict[str, dict[str, Any]], list[dict[str, Any]]]:
        """Exact deterministic projection of this room to target_time (s + c), including queued steps."""
        sim_copy = RoomSim.__new__(RoomSim)
        sim_copy.room_id = self.room_id
        sim_copy.level_data = self.level_data
        sim_copy.config = self.config
        sim_copy.clock = self.clock
        sim_copy.board = self.board.clone()
        sim_copy.library = self.library
        sim_copy.mark_specs = self.mark_specs
        sim_copy.notice_rules = self.notice_rules
        sim_copy.anchors = self.anchors
        sim_copy.standing_questions = self.standing_questions
        sim_copy.temp_questions = list(self.temp_questions)
        sim_copy.active_movements = copy.deepcopy(self.active_movements)
        sim_copy.active_marks = copy.deepcopy(self.active_marks)
        sim_copy.attachments = {k: set(v) for k, v in self.attachments.items()}
        sim_copy.notice_tracker = self.notice_tracker.clone()
        sim_copy.committed_events = copy.deepcopy(self.committed_events)
        for ev in (extra_events or []):
            sim_copy.committed_events.append(copy.deepcopy(ev))
        sim_copy.committed_events.sort(key=lambda e: (e.at, 0 if e.kind == "queued_step" else 1))
        sim_copy.committed_movements = copy.deepcopy(self.committed_movements)
        sim_copy.recent_events = []
        sim_copy.inbox = []
        sim_copy.open_commands = {}
        sim_copy.step_cooldown_until = dict(self.step_cooldown_until)
        sim_copy.queued_steps = {}
        sim_copy.state_revision = self.state_revision
        sim_copy.last_question_check_revision = self.last_question_check_revision
        sim_copy.last_question_check_time = self.last_question_check_time
        sim_copy.player_narrations = {}
        sim_copy.player_salience = {}
        sim_copy.ambient_narrative = ""
        sim_copy.initial_message = ""
        sim_copy.pending_animations = []
        sim_copy.pending_room_transfers = []
        sim_copy.has_ended = self.has_ended
        sim_copy.has_won = self.has_won
        sim_copy.has_lost = self.has_lost
        sim_copy.dirty = False

        committed_in_window = sim_copy.advance_to(target_time, record_for_display=False)
        projected_moves = {
            actor: {"entry": am.entry_name, "target": am.target}
            for actor, am in sim_copy.active_movements.items()
        }
        return sim_copy.board, projected_moves, committed_in_window

    def drain_inbox(self) -> list[dict[str, Any]]:
        items = list(self.inbox)
        self.inbox.clear()
        return items

    def requeue_inbox(self, items: list[dict[str, Any]]) -> None:
        if items:
            self.inbox = list(items) + self.inbox

    def drain_animations(self) -> list[dict[str, Any]]:
        items = list(self.pending_animations)
        self.pending_animations.clear()
        return items


class LockstepWorld:
    """Multi-room lockstep world enforcing the single-room-per-entity invariant."""

    def __init__(self, start_level: str, get_level: Callable[[str], Optional[dict[str, Any]]]) -> None:
        self.get_level = get_level
        self.start_level = start_level
        self.rooms: dict[str, RoomSim] = {}
        self.actor_room: dict[str, str] = {}
        self._load_room(start_level)

    def _load_room(self, room_id: str) -> RoomSim:
        if room_id in self.rooms:
            return self.rooms[room_id]
        data = self.get_level(room_id)
        if not isinstance(data, dict):
            raise ValueError(f"Unknown level: {room_id}")
        room = RoomSim(room_id, data)
        if room_id != self.start_level:
            for pb in list(room.player_bodies()):
                inv_k = find_inventory_key(room.board.objects, pb)
                room.board.remove(pb)
                room.board.objects.pop(pb, None)
                if inv_k:
                    room.board.objects.pop(inv_k, None)
        else:
            for pb in room.player_bodies():
                self.actor_room[pb] = room_id
        self.rooms[room_id] = room
        return room

    def room_of(self, actor: str) -> Optional[RoomSim]:
        rid = self.actor_room.get(actor)
        if rid and rid in self.rooms:
            return self.rooms[rid]
        for r_id, room in self.rooms.items():
            if room.board.find_actor(actor) is not None:
                self.actor_room[actor] = r_id
                return room
        return None

    def change_room(
        self,
        actor: str,
        dest_room_id: str,
        *,
        to_tile: Optional[list[int]] = None,
        note: str = "",
    ) -> bool:
        """Atomically move actor (and its inventory/attached objects) to dest_room_id."""
        src_room = self.room_of(actor)
        if src_room is None or src_room.room_id == dest_room_id:
            return False
        dest_room = self._load_room(dest_room_id)

        actor_obj = copy.deepcopy(src_room.board.objects.get(actor))
        if not isinstance(actor_obj, dict):
            return False
        inv_key = find_inventory_key(src_room.board.objects, actor)
        inv_obj = copy.deepcopy(src_room.board.objects.get(inv_key)) if inv_key else None
        attached_keys = sorted(src_room.attachments.pop(actor, set()))
        attached_objs = {k: copy.deepcopy(src_room.board.objects.get(k)) for k in attached_keys}

        for r in self.rooms.values():
            r.board.remove(actor)
            r.active_movements.pop(actor, None)
            r.committed_movements = [m for m in r.committed_movements if m.actor != actor]
            r.open_commands.pop(actor, None)
            r.queued_steps.pop(actor, None)
            for mid in [mid for mid, m in r.active_marks.items() if m.anchor == actor]:
                r.active_marks.pop(mid, None)
            for ak in attached_keys:
                r.board.remove(ak)
                r.active_movements.pop(ak, None)
            sync_marks_to_board(r.board, r.active_marks, r.mark_specs)

        src_room.inbox.append({
            "kind": "notice",
            "name": "actor_left_room",
            "actor": actor,
            "to_room": dest_room_id,
            "at": round(src_room.clock.world_time, 2),
        })
        src_room._mark_state_changed()

        spawn: Optional[tuple[int, int]] = None
        if isinstance(to_tile, (list, tuple)) and len(to_tile) == 2:
            tr, tc = int(to_tile[0]), int(to_tile[1])
            if dest_room.board.is_walkable(tr, tc, actor, dest_room.mark_object_keys):
                spawn = (tr, tc)
        if spawn is None:
            default_spawn = dest_room.level_data.get("Spawn")
            if isinstance(default_spawn, (list, tuple)) and len(default_spawn) == 2:
                sr, sc = int(default_spawn[0]), int(default_spawn[1])
                if dest_room.board.is_walkable(sr, sc, actor, dest_room.mark_object_keys):
                    spawn = (sr, sc)
        if spawn is None:
            cr, cc = dest_room.board.rows - 2, dest_room.board.cols // 2
            candidates = [
                (r, c)
                for r in range(dest_room.board.rows)
                for c in range(dest_room.board.cols)
                if dest_room.board.is_walkable(r, c, actor, dest_room.mark_object_keys)
            ]
            if candidates:
                candidates.sort(key=lambda p: abs(p[0] - cr) + abs(p[1] - cc))
                spawn = candidates[0]
        if spawn is None:
            return False

        dest_room.board.objects[actor] = actor_obj
        dest_room.board.place(actor, spawn[0], spawn[1])
        if inv_key and isinstance(inv_obj, dict):
            dest_room.board.objects[inv_key] = inv_obj
        for ak, aobj in attached_objs.items():
            if isinstance(aobj, dict):
                dest_room.board.objects[ak] = aobj
            dest_room.board.place(ak, spawn[0], spawn[1])
        if attached_keys:
            dest_room.attachments[actor] = set(attached_keys)

        self.actor_room[actor] = dest_room_id
        for ak in attached_keys:
            self.actor_room[ak] = dest_room_id

        if dest_room.initial_message:
            dest_room.player_narrations[actor] = format_player_narration(
                dest_room.initial_message, dest_room.board.objects, actor
            )
            dest_room.player_salience[actor] = "normal"

        dest_room.inbox.append({
            "kind": "notice",
            "name": "actor_arrived",
            "actor": actor,
            "from_room": src_room.room_id,
            "note": note,
            "at": round(dest_room.clock.world_time, 2),
        })
        sync_marks_to_board(dest_room.board, dest_room.active_marks, dest_room.mark_specs)
        dest_room._mark_state_changed()
        return True

    def process_pending_transfers(self) -> list[dict[str, Any]]:
        done: list[dict[str, Any]] = []
        for room in list(self.rooms.values()):
            while room.pending_room_transfers:
                tr = room.pending_room_transfers.pop(0)
                ok = self.change_room(
                    tr["actor"],
                    tr["to_room"],
                    to_tile=tr.get("to_tile"),
                    note=tr.get("note", ""),
                )
                if ok:
                    done.append(tr)
        return done
