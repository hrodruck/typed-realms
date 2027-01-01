"""World clock, fixed schedule (k * P), takeover at s + c, early-wait and late-freeze.

Guarantees:
- Only one model call per room is ever in flight (enforced by c_max < P).
- Cutoff c adapts only to the model's explicit next_cutoff within [c_min, c_max], never to latency.
- An early reply waits until world_time >= s + c.
- A late reply freezes world_time at s + c until it arrives.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class LockstepConfig:
    period_s: float = 3.0
    cutoff_default_s: float = 2.0
    cutoff_min_s: float = 1.5
    cutoff_max_s: float = 2.8
    horizon_s: float = 9.0
    tick_step_s: float = 0.1
    model: str = "inkling-2-small"
    reasoning_effort: str = "low"
    max_completion_tokens: int = 3000

    def __post_init__(self) -> None:
        if self.period_s <= 0:
            raise ValueError("period_s must be > 0")
        if self.cutoff_min_s <= 0 or self.cutoff_max_s < self.cutoff_min_s:
            raise ValueError("Invalid cutoff bounds")
        if self.cutoff_max_s >= self.period_s:
            raise ValueError("cutoff_max_s must be strictly less than period_s (c < P)")

    def clamp_cutoff(self, value: Optional[float]) -> float:
        if value is None:
            return max(self.cutoff_min_s, min(self.cutoff_max_s, self.cutoff_default_s))
        try:
            v = float(value)
        except (TypeError, ValueError):
            return max(self.cutoff_min_s, min(self.cutoff_max_s, self.cutoff_default_s))
        return max(self.cutoff_min_s, min(self.cutoff_max_s, v))

    @classmethod
    def from_level(cls, level_data: dict[str, Any]) -> "LockstepConfig":
        raw = level_data.get("Lockstep") if isinstance(level_data.get("Lockstep"), dict) else {}
        period_s = float(raw.get("period_s", 3.0))
        c_min = float(raw.get("cutoff_min_s", 1.5))
        c_max = float(raw.get("cutoff_max_s", min(2.8, period_s - 0.1)))
        if c_max >= period_s:
            c_max = max(0.1, round(period_s - 0.1, 3))
        c_min = min(c_min, c_max)
        c_def = float(raw.get("cutoff_default_s", 2.0))
        c_def = max(c_min, min(c_max, c_def))
        horizon_s = float(raw.get("horizon_s", period_s + c_max + 3.2))
        tick_step_s = float(raw.get("tick_step_s", 0.1))
        model = str(raw.get("model", "inkling-2-small") or "inkling-2-small")
        reasoning_effort = str(raw.get("reasoning_effort", "low") or "low")
        max_tokens = int(raw.get("max_completion_tokens", 3000) or 3000)
        return cls(
            period_s=period_s,
            cutoff_default_s=c_def,
            cutoff_min_s=c_min,
            cutoff_max_s=c_max,
            horizon_s=horizon_s,
            tick_step_s=tick_step_s,
            model=model,
            reasoning_effort=reasoning_effort,
            max_completion_tokens=max_tokens,
        )


@dataclass
class InFlightCall:
    call_index: int
    send_time: float
    cutoff_s: float
    takeover_at: float
    plan: Any = None  # Populated when the reply arrives; waits here until world_time >= takeover_at.


@dataclass
class WorldClock:
    config: LockstepConfig
    world_time: float = 0.0
    next_call_index: int = 0
    current_cutoff_s: float = field(init=False)
    frozen: bool = False
    freeze_count: int = 0
    total_freeze_s: float = 0.0
    _freeze_elapsed_current: float = 0.0
    in_flight: Optional[InFlightCall] = None

    def __post_init__(self) -> None:
        self.current_cutoff_s = self.config.clamp_cutoff(self.config.cutoff_default_s)

    def next_send_time(self) -> float:
        return round(self.next_call_index * self.config.period_s, 6)

    def should_start_call(self, has_players: bool) -> bool:
        """True when a room with players has reached k * P and has no call in flight."""
        if not has_players or self.in_flight is not None:
            return False
        return self.world_time + 1e-9 >= self.next_send_time()

    def begin_call(self) -> InFlightCall:
        """Reserve the scheduled call at s = k * P with takeover at s + c."""
        if self.in_flight is not None:
            raise RuntimeError("A lockstep call is already in flight for this room")
        s = self.next_send_time()
        c = self.current_cutoff_s
        call = InFlightCall(
            call_index=self.next_call_index,
            send_time=s,
            cutoff_s=c,
            takeover_at=round(s + c, 6),
        )
        self.next_call_index += 1
        self.in_flight = call
        return call

    def deliver_reply(self, call_index: int, plan: Any) -> bool:
        """Attach a finished reply to its in-flight call. Does NOT apply before s + c."""
        if self.in_flight is None or self.in_flight.call_index != call_index:
            return False
        self.in_flight.plan = plan
        if self.frozen:
            self.frozen = False
            self._freeze_elapsed_current = 0.0
        return True

    def advance_real_time(self, dt_real: float) -> float:
        """Advance world_time by dt_real, freezing at s + c if a call is late.

        Returns the new world_time.
        """
        if dt_real <= 0:
            return self.world_time
        call = self.in_flight
        if call is not None and call.plan is None:
            # Reply has not arrived yet: world_time cannot pass call.takeover_at.
            if self.world_time + dt_real >= call.takeover_at - 1e-9:
                remaining_before_freeze = max(0.0, call.takeover_at - self.world_time)
                freeze_dt = max(0.0, dt_real - remaining_before_freeze)
                self.world_time = call.takeover_at
                if not self.frozen:
                    self.frozen = True
                    self.freeze_count += 1
                    self._freeze_elapsed_current = 0.0
                self.total_freeze_s += freeze_dt
                self._freeze_elapsed_current += freeze_dt
                return self.world_time
        if self.frozen:
            self.frozen = False
            self._freeze_elapsed_current = 0.0
        self.world_time = round(self.world_time + dt_real, 6)
        return self.world_time

    def ready_for_takeover(self) -> Optional[InFlightCall]:
        """Return the in-flight call iff its reply arrived AND world_time >= s + c."""
        call = self.in_flight
        if call is None or call.plan is None:
            return None
        if self.world_time + 1e-9 >= call.takeover_at:
            return call
        return None

    def complete_takeover(self, next_cutoff: Optional[float] = None) -> None:
        """Clear the completed call and update cutoff (only if model requested one)."""
        self.in_flight = None
        self.frozen = False
        self._freeze_elapsed_current = 0.0
        if next_cutoff is not None:
            self.current_cutoff_s = self.config.clamp_cutoff(next_cutoff)

    def seconds_until_next_call(self) -> float:
        """World-time countdown to the next scheduled call (or takeover if in flight)."""
        if self.in_flight is not None:
            return max(0.0, round(self.in_flight.takeover_at - self.world_time, 2))
        return max(0.0, round(self.next_send_time() - self.world_time, 2))
