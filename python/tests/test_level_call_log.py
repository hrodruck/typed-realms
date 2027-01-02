"""The level-editing debug log, and the missing-Accept bug (a cut-off or patchless reply that still
said "Accept to apply it")."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.assistant.quota import DailyQuota
from core.assistant.service import (
    CLAIMED_NO_PATCH_ERROR,
    INCOMPLETE_ERROR,
    INCOMPLETE_REPLY,
    MAX_TOKENS,
    parse_model_reply,
)
from core.logging import call_log
from tests.test_level_assistant import LANTERN_PATCH, FakeClient, _level, _run, quota, moderation  # noqa: F401

MEADOW_REPLY_START = '{"reply": "This patch turns the whole dungeon into a meadow: grass floor, the hero freed, animals and flowers. Accept to apply it.", "patch": {"ops": [{"op": "set_object", "name": "Floor", "value": {"z_index": 10, "in_grid": true, "state": "grass", "sprite_description": "meadow gr'


def _records() -> list[dict]:
    path = call_log.log_path()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


# ---------------- the missing-Accept bug ----------------


async def test_cut_off_patch_says_so_instead_of_accept(quota, moderation):
    # Both the answer and the format repair hit the token cap mid-JSON (what happened on level_test).
    client = FakeClient(MEADOW_REPLY_START, MEADOW_REPLY_START)
    out = await _run(client, quota, message="Turn the stone into grass, free the hero, add animals and flowers")
    assert out.patch is None and out.level is None
    assert out.reply == INCOMPLETE_REPLY and "Accept to apply" not in out.reply
    assert out.patch_error == INCOMPLETE_ERROR and out.retry_suggested
    assert out.format_error and len(out.raw_replies) == 2 and out.cost_usd > 0


async def test_reply_claiming_a_patch_without_one_is_flagged(quota, moderation):
    client = FakeClient({"reply": "This patch turns the room into a meadow. Accept to apply it.", "patch": None})
    out = await _run(client, quota, message="Make it a meadow")
    assert out.patch is None and out.patch_error == CLAIMED_NO_PATCH_ERROR and out.retry_suggested
    assert "Press Retry" in out.reply


async def test_ideas_reply_is_not_flagged(quota, moderation):
    client = FakeClient({"reply": "1. Bats. 2. A riddle door. Want me to add one?", "patch": None})
    out = await _run(client, quota)
    assert out.patch_error == "" and not out.retry_suggested


async def test_valid_patch_still_comes_through(quota, moderation):
    client = FakeClient({"reply": "Lantern added. Accept to apply it.", "patch": LANTERN_PATCH})
    out = await _run(client, quota)
    assert out.patch == LANTERN_PATCH and out.level is not None and not out.retry_suggested


def test_patch_shape_variants_are_accepted():
    assert parse_model_reply(json.dumps({"reply": "x", "ops": LANTERN_PATCH["ops"]}))[1] == LANTERN_PATCH
    assert parse_model_reply(json.dumps({"reply": "x", "patch": {"operations": LANTERN_PATCH["ops"]}}))[1] == LANTERN_PATCH


def test_token_cap_leaves_room_for_whole_room_patches():
    assert MAX_TOKENS >= 6000


# ---------------- the call log ----------------


@pytest.fixture
def api(monkeypatch, tmp_path, moderation):  # noqa: F811
    holder = {"client": FakeClient(), "quota": DailyQuota(limit_usd=2.5, path=tmp_path / "api_quota.json")}
    monkeypatch.setattr(main_module, "_assistant_client", lambda model: holder["client"])
    monkeypatch.setattr(main_module, "_assistant_quota", lambda: holder["quota"])
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    return holder


async def test_assistant_calls_are_logged_without_identifying_data(api):
    api["client"] = FakeClient({"reply": "Added a lantern.", "patch": LANTERN_PATCH}, MEADOW_REPLY_START, MEADOW_REPLY_START)
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        sid = (await c.post("/sessions")).json()["session_id"]
        ok = await c.post(f"/sessions/{sid}/assistant", json={"message": "Add a lantern", "level": _level()})
        cut = await c.post(f"/sessions/{sid}/assistant", json={"message": "Meadow please", "level": _level()})
    assert ok.status_code == 200 and cut.status_code == 200
    assert cut.json()["retry_suggested"] is True and cut.json()["patch"] is None
    recs = [r for r in _records() if r["endpoint"] == "/sessions/{id}/assistant"]
    assert len(recs) == 2
    first, second = recs
    assert first["status"] == 200 and first["level_name"] == "test_room" and first["message"] == "Add a lantern"
    assert first["patch"] == LANTERN_PATCH and first["patch_ops"] == 3 and first["cost_usd"] > 0
    assert first["raw_replies"] and "latency_ms" in first and first["ts"].endswith("+00:00")
    assert second["patch_error"] == INCOMPLETE_ERROR and second["format_error"] and len(second["raw_replies"]) == 2
    text = call_log.log_path().read_text(encoding="utf-8")
    assert sid not in text and "127.0.0.1" not in text and "testclient" not in text.lower()


async def test_assistant_failures_are_logged(api, tmp_path):
    api["client"] = FakeClient(RuntimeError("down"))
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        sid = (await c.post("/sessions")).json()["session_id"]
        r = await c.post(f"/sessions/{sid}/assistant", json={"message": "Hi", "level": _level()})
        api["quota"] = DailyQuota(limit_usd=0, path=tmp_path / "empty.json")
        q = await c.post(f"/sessions/{sid}/assistant", json={"message": "Hi", "level": _level()})
    assert r.status_code == 503 and q.status_code == 429
    statuses = [(x["status"], x.get("error", "")) for x in _records()]
    assert statuses[0][0] == 503 and "unavailable" in statuses[0][1]
    assert statuses[1] == (429, "quota_exhausted")


async def test_sprite_preview_calls_are_logged(monkeypatch, tmp_path):
    from core.sprites import preview as sp
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    monkeypatch.setattr(sp, "_shared_quota", DailyQuota(limit_usd=0, path=tmp_path / "sq.json"))
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        r = await c.post("/levels/sprite-preview", json={"object_name": "Floor", "sprite_description": "grass", "regenerate": True})
    assert r.status_code == 429
    rec = [x for x in _records() if x["endpoint"] == "/levels/sprite-preview"][-1]
    assert rec["status"] == 429 and rec["object_name"] == "Floor" and rec["sprite_description"] == "grass"
    assert rec["cost_usd"] == 0 and "latency_ms" in rec


def test_log_rotates_by_size(monkeypatch, tmp_path):
    path = tmp_path / "calls.jsonl"
    monkeypatch.setenv("LEVEL_CALL_LOG_FILE", str(path))
    monkeypatch.setenv("LEVEL_CALL_LOG_MAX_BYTES", "2000")
    monkeypatch.setenv("LEVEL_CALL_LOG_BACKUPS", "2")
    for i in range(60):
        call_log.log_call("/x", n=i, message="m" * 100)
    files = sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("persistent_worlds.db"))
    assert files == ["calls.jsonl", "calls.jsonl.1", "calls.jsonl.2"]
    assert all(os.path.getsize(tmp_path / f) <= 2000 for f in files)
    last = json.loads(path.read_text().splitlines()[-1])
    assert last["n"] == 59


def test_long_fields_are_clipped_and_logging_never_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("LEVEL_CALL_LOG_FILE", str(tmp_path / "c.jsonl"))
    call_log.log_call("/x", raw_replies=["a" * 50_000])
    rec = json.loads((tmp_path / "c.jsonl").read_text())
    assert len(rec["raw_replies"][0]) < 21_000
    monkeypatch.setenv("LEVEL_CALL_LOG_FILE", str(tmp_path / "c.jsonl" / "nested" / "x.jsonl"))
    call_log.log_call("/x", n=1)  # parent is a file: logged to stderr, no exception
