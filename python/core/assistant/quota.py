"""Shared daily cost quota for the level assistant.

One global budget for everyone (no IPs, no user data), reset at midnight
Brasilia time. Only calls made for the level assistant (its own replies and the
content-safety checks on its patches) are recorded here; game turns are not.

The running total lives in memory and in a small JSON file so a restart does not
reset it. The file holds only the day, the dollars spent, and a call count.
When a day ends, those totals are appended to a history file next to it
(level_assistant_quota_history.jsonl), one JSON line per finished day.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable, Mapping

from core.llm.usage import LLMUsage

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        QUOTA_TZ = ZoneInfo("America/Sao_Paulo")
    except ZoneInfoNotFoundError:  # Windows without the tzdata package
        QUOTA_TZ = timezone(timedelta(hours=-3), "BRT")
except ImportError:  # pragma: no cover
    QUOTA_TZ = timezone(timedelta(hours=-3), "BRT")

QUOTA_EXHAUSTED_MESSAGE = (
    "The level assistant has used today's shared quota. It resets at midnight (Brasília time). "
    "You can keep editing by hand, or use your own AI assistant through MCP. "
    "Need more? Contact the maintainer at [rodmel.me](https://www.rodmel.me)."
)

DEFAULT_DAILY_USD = 2.50
QUOTA_FILE_NAME = "level_assistant_quota.json"
HISTORY_FILE_SUFFIX = "_history.jsonl"
_PYTHON_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ModelPrice:
    """US dollars per million tokens. Reasoning tokens are billed as output."""

    input_per_million: float
    output_per_million: float

    def cost(self, usage: LLMUsage) -> float:
        return (
            usage.input_tokens * self.input_per_million
            + usage.output_tokens * self.output_per_million
        ) / 1_000_000


DEFAULT_PRICES: dict[str, ModelPrice] = {
    "celeris-1": ModelPrice(0.20, 0.70),
    "celeris-1-magnus": ModelPrice(0.20, 0.70),
}


@dataclass(frozen=True)
class QuotaStatus:
    day: str
    spent_usd: float
    limit_usd: float
    remaining_usd: float
    resets_at: str
    exhausted: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "day": self.day,
            "spent_usd": round(self.spent_usd, 6),
            "limit_usd": self.limit_usd,
            "remaining_usd": round(self.remaining_usd, 6),
            "resets_at": self.resets_at,
            "exhausted": self.exhausted,
        }


class QuotaExhaustedError(Exception):
    """Raised by DailyQuota.check() when today's budget is used up. Map it to HTTP 429."""

    def __init__(self, status: QuotaStatus):
        super().__init__(QUOTA_EXHAUSTED_MESSAGE)
        self.status = status
        self.message = QUOTA_EXHAUSTED_MESSAGE

    def to_http_detail(self) -> dict[str, object]:
        return {
            "error": "quota_exhausted",
            "message": QUOTA_EXHAUSTED_MESSAGE,
        }


def _warn(text: str) -> None:
    print(f"[LevelAssistantQuota] {text}")


def daily_limit_from_env(
    env_var: str = "LEVEL_ASSISTANT_DAILY_USD", default: float = DEFAULT_DAILY_USD
) -> float:
    raw = os.getenv(env_var, "").strip()
    if not raw:
        return default
    try:
        # A decimal comma ("0,003", common in pt-BR) means the same as "0.003".
        value = float(raw.replace(",", ".") if raw.count(",") == 1 and "." not in raw else raw)
    except ValueError:
        _warn(f"{env_var}={raw!r} is not a number; using {default}.")
        return default
    if value < 0 or value != value or value == float("inf"):
        _warn(f"{env_var}={raw!r} is out of range; using {default}.")
        return default
    return value


def prices_from_env(base: Mapping[str, ModelPrice] | None = None) -> dict[str, ModelPrice]:
    """DEFAULT_PRICES overlaid with LEVEL_ASSISTANT_PRICES, a JSON object like
    {"celeris-1": {"input": 0.20, "output": 0.70}} (US$ per million tokens)."""
    prices = dict(DEFAULT_PRICES if base is None else base)
    raw = os.getenv("LEVEL_ASSISTANT_PRICES", "").strip()
    if not raw:
        return prices
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        for model, entry in data.items():
            price = ModelPrice(float(entry["input"]), float(entry["output"]))
            if price.input_per_million < 0 or price.output_per_million < 0:
                raise ValueError(f"negative price for {model}")
            prices[str(model)] = price
    except (ValueError, TypeError, KeyError) as e:
        _warn(f"Ignoring LEVEL_ASSISTANT_PRICES ({e}); using default prices.")
        return dict(DEFAULT_PRICES if base is None else base)
    return prices


def default_quota_path(
    file_name: str = QUOTA_FILE_NAME, env_var: str = "LEVEL_ASSISTANT_QUOTA_FILE"
) -> Path:
    """`env_var` (LEVEL_ASSISTANT_QUOTA_FILE), else the persistent disk (PERSISTENT_DATA_DIR
    or /data), else python/obs/ for local runs. Other budgets pass their own file and variable."""
    explicit = os.getenv(env_var, "").strip()
    if explicit:
        return Path(explicit)
    persistent = (
        os.getenv("PERSISTENT_DATA_DIR")
        or os.getenv("RENDER_DISK_PATH")
        or os.getenv("DISK_MOUNT_PATH")
        or ""
    ).strip()
    from core.headless.paths import writable_dir

    if persistent and writable_dir(Path(persistent)):
        return Path(persistent) / file_name
    if Path("/data").is_dir() and writable_dir(Path("/data"), create=False):
        return Path("/data") / file_name
    return _PYTHON_ROOT / "obs" / file_name


def _now() -> datetime:
    return datetime.now(timezone.utc)


def history_path_for(quota_path: Path) -> Path:
    """Same directory as the live quota file: <stem>_history.jsonl."""
    return quota_path.with_name(quota_path.stem + HISTORY_FILE_SUFFIX)


def _last_history_day(path: Path) -> str | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        _warn(f"Could not read quota history {path}: {e}")
        return None
    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        data = json.loads(lines[-1])
        return str(data["day"])
    except (ValueError, TypeError, KeyError):
        return None


class DailyQuota:
    """Global daily spending cap. Thread-safe; safe to share across requests."""

    def __init__(
        self,
        limit_usd: float | None = None,
        path: str | Path | None = None,
        prices: Mapping[str, ModelPrice] | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.limit_usd = daily_limit_from_env() if limit_usd is None else float(limit_usd)
        self.path = Path(path) if path is not None else default_quota_path()
        self.prices = dict(prices) if prices is not None else prices_from_env()
        self._clock = clock or _now
        self._lock = threading.Lock()
        self._day: date = self._today()
        self._spent: float = 0.0
        self._calls: int = 0
        self._load()

    # ----- time -----
    def _today(self) -> date:
        return self._clock().astimezone(QUOTA_TZ).date()

    def _resets_at(self, day: date) -> datetime:
        return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=QUOTA_TZ)

    def _roll_over_locked(self) -> None:
        today = self._today()
        if today != self._day:
            self._append_finished_day(self._day, self._spent, self._calls)
            self._day = today
            self._spent = 0.0
            self._calls = 0

    # ----- persistence -----
    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as e:
            _warn(f"Could not read {self.path}: {e}; starting today's count at zero.")
            return
        try:
            data = json.loads(raw)
            day = date.fromisoformat(str(data["day"]))
            spent = float(data["spent_usd"])
            calls = int(data.get("calls", 0))
            if spent < 0:
                raise ValueError("negative spend")
        except (ValueError, TypeError, KeyError) as e:
            _warn(f"Ignoring unreadable quota file {self.path}: {e}")
            return
        if day == self._day:
            self._spent = spent
            self._calls = calls
        elif day < self._day:
            self._append_finished_day(day, spent, calls)

    def _append_finished_day(self, day: date, spent: float, calls: int) -> None:
        """Append one history line for a finished day. Failures are logged only."""
        history = history_path_for(self.path)
        payload = {
            "day": day.isoformat(),
            "spent_usd": round(spent, 9),
            "calls": calls,
        }
        try:
            if _last_history_day(history) == payload["day"]:
                return
            history.parent.mkdir(parents=True, exist_ok=True)
            with history.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload) + "\n")
        except Exception as e:
            _warn(f"Could not append quota history {history}: {e}")

    def _save_locked(self) -> None:
        payload = {
            "day": self._day.isoformat(),
            "spent_usd": round(self._spent, 9),
            "calls": self._calls,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:
            _warn(f"Could not write {self.path}: {e}; keeping the count in memory.")

    # ----- pricing -----
    def price_for(self, model: str) -> ModelPrice:
        price = self.prices.get(model)
        if price is not None:
            return price
        if not self.prices:
            return ModelPrice(0.0, 0.0)
        # Unknown model: charge the most expensive known price so the cap still holds.
        return max(self.prices.values(), key=lambda p: (p.output_per_million, p.input_per_million))

    def cost(self, usage: LLMUsage) -> float:
        return self.price_for(usage.model).cost(usage)

    # ----- public API -----
    def _status_locked(self) -> QuotaStatus:
        remaining = max(0.0, self.limit_usd - self._spent)
        return QuotaStatus(
            day=self._day.isoformat(),
            spent_usd=self._spent,
            limit_usd=self.limit_usd,
            remaining_usd=remaining,
            resets_at=self._resets_at(self._day).isoformat(),
            exhausted=self._spent >= self.limit_usd,
        )

    def status(self) -> QuotaStatus:
        with self._lock:
            self._roll_over_locked()
            return self._status_locked()

    def check(self) -> QuotaStatus:
        """Return today's status, or raise QuotaExhaustedError when the budget is used up."""
        status = self.status()
        if status.exhausted:
            raise QuotaExhaustedError(status)
        return status

    def record(self, usage: LLMUsage) -> QuotaStatus:
        """Add the cost of one finished call to today's total and persist it."""
        return self.record_cost(self.cost(usage))

    def record_cost(self, usd: float) -> QuotaStatus:
        if usd < 0 or usd != usd:
            raise ValueError("cost must be a non-negative number")
        with self._lock:
            self._roll_over_locked()
            self._spent += usd
            self._calls += 1
            self._save_locked()
            return self._status_locked()


_shared: DailyQuota | None = None
_shared_lock = threading.Lock()


def get_daily_quota() -> DailyQuota:
    """Process-wide quota built from the environment on first use."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = DailyQuota()
        return _shared