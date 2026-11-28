"""Tests for the level assistant's shared daily quota."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from core.assistant import quota as quota_mod
from core.assistant.quota import (
    DEFAULT_PRICES,
    QUOTA_EXHAUSTED_MESSAGE,
    DailyQuota,
    ModelPrice,
    QuotaExhaustedError,
    daily_limit_from_env,
    default_quota_path,
    history_path_for,
    prices_from_env,
)
from core.llm.usage import LLMUsage

BRT = timezone(timedelta(hours=-3))


class _Clock:
    def __init__(self, when: datetime):
        self.when = when

    def __call__(self) -> datetime:
        return self.when


def _usage(model: str = "celeris-1", inp: int = 1_000_000, out: int = 0) -> LLMUsage:
    return LLMUsage(model=model, input_tokens=inp, output_tokens=out)


@pytest.fixture
def clock() -> _Clock:
    return _Clock(datetime(2026, 11, 13, 15, 0, tzinfo=BRT))


@pytest.fixture
def make_quota(tmp_path, clock):
    def _make(limit: float = 2.5, path=None, prices=None):
        return DailyQuota(limit_usd=limit, path=path or tmp_path / "quota.json", prices=prices, clock=clock)

    return _make


def test_message_matches_design_note():
    assert QUOTA_EXHAUSTED_MESSAGE == (
        "The level assistant has used today's shared quota. It resets at midnight (Bras\u00edlia time). "
        "You can keep editing by hand, or use your own AI assistant through MCP. "
        "Need more? Contact the maintainer at [rodmel.me](https://www.rodmel.me)."
    )


def test_default_prices_and_cost(make_quota):
    q = make_quota(prices=DEFAULT_PRICES)
    assert q.cost(_usage(inp=1_000_000, out=0)) == pytest.approx(0.20)
    assert q.cost(_usage(inp=0, out=1_000_000)) == pytest.approx(0.70)
    assert q.cost(_usage("celeris-1-magnus", 500_000, 200_000)) == pytest.approx(0.10 + 0.14)


def test_unknown_model_is_charged_the_most_expensive_price(make_quota):
    q = make_quota(prices={"cheap": ModelPrice(0.1, 0.1), "dear": ModelPrice(1.0, 5.0)})
    assert q.cost(_usage("mystery", 0, 1_000_000)) == pytest.approx(5.0)


def test_check_passes_then_raises_when_spent(make_quota):
    q = make_quota(limit=0.5)
    assert q.check().remaining_usd == pytest.approx(0.5)
    q.record(_usage(inp=1_000_000))  # 0.20
    assert q.check().spent_usd == pytest.approx(0.20)
    q.record_cost(0.30)
    with pytest.raises(QuotaExhaustedError) as info:
        q.check()
    err = info.value
    assert str(err) == QUOTA_EXHAUSTED_MESSAGE
    detail = err.to_http_detail()
    assert detail["error"] == "quota_exhausted"
    assert detail["message"] == QUOTA_EXHAUSTED_MESSAGE
    assert "resets_at" not in detail
    assert err.status.resets_at == "2026-11-14T00:00:00-03:00"
    assert err.status.exhausted is True
    assert err.status.remaining_usd == 0.0


def test_zero_limit_disables_the_assistant(make_quota):
    with pytest.raises(QuotaExhaustedError):
        make_quota(limit=0).check()


def test_record_rejects_negative_cost(make_quota):
    with pytest.raises(ValueError):
        make_quota().record_cost(-0.01)


def test_resets_at_midnight_sao_paulo(make_quota, clock):
    q = make_quota(limit=1.0)
    q.record_cost(1.0)
    with pytest.raises(QuotaExhaustedError):
        q.check()

    clock.when = datetime(2026, 11, 13, 23, 59, 59, tzinfo=BRT)
    with pytest.raises(QuotaExhaustedError):
        q.check()

    clock.when = datetime(2026, 11, 14, 0, 0, 0, tzinfo=BRT)
    status = q.check()
    assert status.day == "2026-11-14"
    assert status.spent_usd == 0.0
    assert status.resets_at == "2026-11-15T00:00:00-03:00"


def test_day_follows_brasilia_not_utc(make_quota, clock):
    # 01:30 UTC on Nov 14 is still 22:30 on Nov 13 in Brasilia.
    clock.when = datetime(2026, 11, 14, 1, 30, tzinfo=timezone.utc)
    q = make_quota()
    assert q.status().day == "2026-11-13"
    clock.when = datetime(2026, 11, 14, 3, 0, tzinfo=timezone.utc)
    assert q.status().day == "2026-11-14"


def test_persistence_reload_same_day(make_quota, tmp_path):
    path = tmp_path / "quota.json"
    q1 = make_quota(path=path)
    q1.record_cost(0.75)
    q1.record_cost(0.25)

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"day": "2026-11-13", "spent_usd": 1.0, "calls": 2}

    q2 = make_quota(path=path)
    assert q2.status().spent_usd == pytest.approx(1.0)
    q2.record_cost(1.5)
    with pytest.raises(QuotaExhaustedError):
        make_quota(path=path).check()


def test_persisted_spend_from_an_earlier_day_is_ignored(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    make_quota(path=path).record_cost(2.5)
    clock.when = clock.when + timedelta(days=1)
    q = make_quota(path=path)
    assert q.check().spent_usd == 0.0
    q.record_cost(0.1)
    assert json.loads(path.read_text(encoding="utf-8"))["day"] == "2026-11-14"


def test_restart_after_midnight_keeps_new_day(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    q = make_quota(path=path)
    q.record_cost(2.0)
    clock.when = datetime(2026, 11, 14, 0, 5, tzinfo=BRT)
    q.record_cost(0.5)
    assert make_quota(path=path).status().spent_usd == pytest.approx(0.5)


def test_corrupt_file_starts_at_zero(make_quota, tmp_path):
    path = tmp_path / "quota.json"
    path.write_text("{not json", encoding="utf-8")
    q = make_quota(path=path)
    assert q.status().spent_usd == 0.0
    q.record_cost(0.2)
    assert json.loads(path.read_text(encoding="utf-8"))["spent_usd"] == pytest.approx(0.2)


def test_unwritable_path_keeps_counting_in_memory(make_quota, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    q = make_quota(path=blocker / "quota.json")  # parent is a file, so writes fail
    q.record_cost(1.0)
    q.record_cost(1.5)
    with pytest.raises(QuotaExhaustedError):
        q.check()


def test_file_stores_no_request_data(make_quota, tmp_path):
    path = tmp_path / "quota.json"
    make_quota(path=path).record(_usage(inp=1234, out=567))
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"day", "spent_usd", "calls"}


def test_concurrent_records_are_not_lost(make_quota, tmp_path):
    path = tmp_path / "quota.json"
    q = make_quota(limit=1000.0, path=path)
    threads_n, per_thread, cost = 16, 50, 0.01
    barrier = threading.Barrier(threads_n)

    def worker():
        barrier.wait()
        for _ in range(per_thread):
            q.record_cost(cost)
            q.check()

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    expected = threads_n * per_thread * cost
    assert q.status().spent_usd == pytest.approx(expected)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["calls"] == threads_n * per_thread
    assert saved["spent_usd"] == pytest.approx(expected)


def test_limit_from_env(monkeypatch):
    monkeypatch.delenv("LEVEL_ASSISTANT_DAILY_USD", raising=False)
    assert daily_limit_from_env() == 2.5
    monkeypatch.setenv("LEVEL_ASSISTANT_DAILY_USD", "4.75")
    assert daily_limit_from_env() == 4.75
    for bad in ("abc", "-1", "inf", "nan"):
        monkeypatch.setenv("LEVEL_ASSISTANT_DAILY_USD", bad)
        assert daily_limit_from_env() == 2.5


def test_prices_from_env(monkeypatch):
    monkeypatch.setenv("LEVEL_ASSISTANT_PRICES", '{"celeris-2": {"input": 1.0, "output": 2.0}}')
    prices = prices_from_env()
    assert prices["celeris-2"] == ModelPrice(1.0, 2.0)
    assert prices["celeris-1"] == ModelPrice(0.20, 0.70)
    monkeypatch.setenv("LEVEL_ASSISTANT_PRICES", '{"celeris-2": {"input": -1, "output": 2}}')
    assert prices_from_env() == DEFAULT_PRICES
    monkeypatch.setenv("LEVEL_ASSISTANT_PRICES", "not json")
    assert prices_from_env() == DEFAULT_PRICES


def test_default_path_order(monkeypatch, tmp_path):
    for key in ("LEVEL_ASSISTANT_QUOTA_FILE", "PERSISTENT_DATA_DIR", "RENDER_DISK_PATH", "DISK_MOUNT_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LEVEL_ASSISTANT_QUOTA_FILE", str(tmp_path / "x.json"))
    assert default_quota_path() == tmp_path / "x.json"
    monkeypatch.delenv("LEVEL_ASSISTANT_QUOTA_FILE")
    monkeypatch.setenv("PERSISTENT_DATA_DIR", str(tmp_path))
    assert default_quota_path() == tmp_path / "level_assistant_quota.json"
    monkeypatch.delenv("PERSISTENT_DATA_DIR")
    monkeypatch.setattr(quota_mod.Path, "is_dir", lambda self: False)
    assert default_quota_path() == quota_mod._PYTHON_ROOT / "obs" / "level_assistant_quota.json"


def test_quota_built_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("LEVEL_ASSISTANT_DAILY_USD", "1.25")
    monkeypatch.setenv("LEVEL_ASSISTANT_QUOTA_FILE", str(tmp_path / "q.json"))
    monkeypatch.delenv("LEVEL_ASSISTANT_PRICES", raising=False)
    q = DailyQuota()
    assert q.limit_usd == 1.25
    assert q.path == tmp_path / "q.json"
    assert q.prices == DEFAULT_PRICES

def _history_lines(quota_path):
    history = history_path_for(quota_path)
    if not history.exists():
        return []
    return [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_rollover_appends_finished_day_to_history(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    q = make_quota(path=path)
    q.record_cost(1.25)
    q.record_cost(0.25)
    clock.when = clock.when + timedelta(days=1)
    status = q.check()
    assert status.day == "2026-11-14"
    assert status.spent_usd == 0.0
    # The live file is only rewritten on record, so it still holds yesterday until then.
    live = json.loads(path.read_text(encoding="utf-8"))
    assert live == {"day": "2026-11-13", "spent_usd": 1.5, "calls": 2}
    assert _history_lines(path) == [{"day": "2026-11-13", "spent_usd": 1.5, "calls": 2}]
    q.record_cost(0.1)
    assert json.loads(path.read_text(encoding="utf-8"))["day"] == "2026-11-14"
    assert _history_lines(path) == [{"day": "2026-11-13", "spent_usd": 1.5, "calls": 2}]


def test_load_of_earlier_day_appends_history_once(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    make_quota(path=path).record_cost(2.5)
    clock.when = clock.when + timedelta(days=1)
    q = make_quota(path=path)
    assert q.check().spent_usd == 0.0
    assert _history_lines(path) == [{"day": "2026-11-13", "spent_usd": 2.5, "calls": 1}]
    # A second start on the same new day must not duplicate the line.
    q2 = make_quota(path=path)
    assert q2.check().spent_usd == 0.0
    assert _history_lines(path) == [{"day": "2026-11-13", "spent_usd": 2.5, "calls": 1}]


def test_in_process_rollover_then_reload_does_not_duplicate(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    q = make_quota(path=path)
    q.record_cost(0.4)
    clock.when = clock.when + timedelta(days=1)
    q.check()
    make_quota(path=path)
    assert _history_lines(path) == [{"day": "2026-11-13", "spent_usd": 0.4, "calls": 1}]


def test_history_write_failure_does_not_break_quota(make_quota, tmp_path, clock):
    path = tmp_path / "quota.json"
    q = make_quota(path=path)
    q.record_cost(1.0)
    clock.when = clock.when + timedelta(days=1)
    hist = history_path_for(path)
    hist.mkdir()
    status = q.check()
    assert status.day == "2026-11-14"
    assert status.spent_usd == 0.0
    q.record_cost(0.2)
    assert q.status().spent_usd == pytest.approx(0.2)
    assert json.loads(path.read_text(encoding="utf-8"))["spent_usd"] == pytest.approx(0.2)
