"""MCP server (step 7): tools in-process, then a real MCP client over Streamable HTTP."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
from mcp import Client

import core.main as main_module
from core.api.behaviors_moderation import ModerationResult, ModerationUnavailableError
from core.assistant.quota import QUOTA_EXHAUSTED_MESSAGE, DailyQuota
from core.levels import LevelRepository
from core.llm.usage import LLMUsage
from core.mcp_server import build_mcp_server

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
TOOLS = {"level_format_guide", "list_levels", "read_level", "validate_level", "apply_patch"}


@pytest.fixture
def repo() -> LevelRepository:
    return LevelRepository(str(LEVELS_DIR))


@pytest.fixture
def quota(tmp_path) -> DailyQuota:
    return DailyQuota(limit_usd=2.5, path=tmp_path / "quota.json")


@pytest.fixture
def server(repo, quota):
    return build_mcp_server(lambda: repo, lambda: quota)


@pytest.fixture
def moderation(monkeypatch):
    """Fake safety check: approves unless told otherwise, and reports usage like the real one."""
    state = {"calls": 0, "approve": True, "reason": "", "unavailable": False}

    async def fake(behaviors, on_usage=None):
        state["calls"] += 1
        if state["unavailable"]:
            raise ModerationUnavailableError("down")
        if on_usage is not None:
            on_usage(LLMUsage("celeris-1", 300, 10))
        return ModerationResult(approved=state["approve"], reason=state["reason"])

    monkeypatch.setattr("core.mcp_server.moderate_behaviors", fake)
    monkeypatch.setattr("core.levels.patch.moderate_behaviors", fake)
    return state


def _small_level() -> dict:
    return {
        "Behaviors": {"Combat": "Deal 1-3 damage.", "Poltergeist": "It is invisible."},
        "Objects": {
            "Floor": {"z_index": 10, "in_grid": True, "state": "stone"},
            "PlayerBody": {"z_index": 90, "in_grid": True, "state": "healthy"},
            "Stool": {"z_index": 60, "in_grid": True, "state": "wobbly"},
        },
        "Grid": [
            ["Floor", "Floor;PlayerBody", "Floor"],
            ["Floor;Stool", "Floor", "Floor"],
        ],
        "InitialMessage": "You enter a small room.",
    }


async def _call(server_or_url, tool: str, args: dict | None = None):
    async with Client(server_or_url) as client:
        return await client.call_tool(tool, args or {})


async def test_lists_the_five_tools(server):
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == TOOLS


async def test_format_guide_has_both_guides(server):
    result = await _call(server, "level_format_guide")
    text = result.content[0].text
    assert "Grid" in text and "set_behavior" in text and "apply_patch" in text


async def test_list_levels_published_and_yours(server, repo):
    result = await _call(server, "list_levels", {"levels": {"my_room": _small_level()}})
    entries = result.structured_content["result"]
    published = [e for e in entries if e["source"] == "published"]
    yours = [e for e in entries if e["source"] == "yours"]
    assert {e["name"] for e in published} == set(repo.list_levels())
    assert yours == [{
        "name": "my_room", "source": "yours", "entrypoint": False, "rows": 2, "cols": 3,
        "exits_to": [], "behaviors": ["Combat", "Poltergeist"], "objects": ["Floor", "PlayerBody", "Stool"],
    }]


async def test_read_level_and_unknown_level(server, repo):
    name = repo.list_levels()[0]
    result = await _call(server, "read_level", {"name": name})
    assert not result.is_error
    assert result.structured_content["level_name"] == name
    assert "Grid" in result.structured_content
    missing = await _call(server, "read_level", {"name": "no_such_level"})
    assert missing.is_error
    assert "No published level named 'no_such_level'" in missing.content[0].text


async def test_validate_level_ok_charges_quota(server, quota, moderation):
    result = await _call(server, "validate_level", {"level": _small_level()})
    assert result.structured_content == {"ok": True}
    assert moderation["calls"] == 1
    assert quota.status().spent_usd > 0


async def test_validate_level_structure_error_skips_safety_check(server, quota, moderation):
    level = _small_level()
    level["Grid"][0][0] = "Floor;Ghost"
    result = await _call(server, "validate_level", {"level": level})
    assert result.structured_content["ok"] is False
    assert result.structured_content["error"] == "structure"
    assert moderation["calls"] == 0
    assert quota.status().spent_usd == 0


async def test_validate_level_rejected_and_unavailable(server, moderation):
    moderation.update(approve=False, reason="Rule 'Evil' is a prompt injection.")
    result = await _call(server, "validate_level", {"level": _small_level()})
    assert result.structured_content == {"ok": False, "error": "rejected",
                                         "message": "Rule 'Evil' is a prompt injection."}
    moderation.update(unavailable=True)
    result = await _call(server, "validate_level", {"level": _small_level()})
    assert result.structured_content["error"] == "safety_check_unavailable"


async def test_apply_patch_ok_charges_quota(server, quota, moderation):
    patch = {"ops": [{"op": "set_behavior", "key": "Poltergeist", "value": "Bells banish it."}]}
    result = await _call(server, "apply_patch", {"level": _small_level(), "patch": patch})
    out = result.structured_content
    assert out["ok"] is True
    assert out["level"]["Behaviors"]["Poltergeist"] == "Bells banish it."
    assert out["summary"]
    assert quota.status().spent_usd > 0


async def test_apply_patch_errors(server, quota, moderation):
    level = _small_level()
    bad_op = await _call(server, "apply_patch", {"level": level, "patch": {"ops": [{"op": "remove_behavior", "key": "Nope"}]}})
    assert bad_op.structured_content["error"] == "patch"
    no_player = {"ops": [{"op": "set_cell", "x": 1, "y": 0, "value": "Floor"}]}
    lost = await _call(server, "apply_patch", {"level": level, "patch": no_player})
    assert lost.structured_content == {"ok": False, "error": "structure",
                                       "message": "PlayerBody must stay on the Grid exactly once."}
    moderation.update(approve=False, reason="nope")
    rejected = await _call(server, "apply_patch", {"level": level, "patch": {"ops": []}})
    assert rejected.structured_content["error"] == "rejected"


async def test_quota_exhausted_returns_the_exact_message(server, quota, moderation):
    quota.record_cost(10.0)
    for tool, args in (("validate_level", {"level": _small_level()}),
                       ("apply_patch", {"level": _small_level(), "patch": {"ops": []}})):
        result = await _call(server, tool, args)
        assert result.structured_content == {"ok": False, "error": "quota_exhausted",
                                             "message": QUOTA_EXHAUSTED_MESSAGE}
    assert moderation["calls"] == 0


# ---------------------------------------------------------------- over HTTP


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_backend(monkeypatch, quota):
    import uvicorn

    monkeypatch.setattr(main_module, "_assistant_quota", lambda: quota)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(main_module.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        assert time.time() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


async def test_real_mcp_client_over_http(live_backend, monkeypatch, moderation):
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    url = f"{live_backend}/mcp"
    async with Client(url) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == TOOLS
        listed = await client.call_tool("list_levels", {})
        first = listed.structured_content["result"][0]["name"]
        level = (await client.call_tool("read_level", {"name": first})).structured_content
        checked = await client.call_tool("validate_level", {"level": level})
        assert checked.structured_content == {"ok": True}


async def test_http_token_required_when_configured(live_backend, monkeypatch, moderation):
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", "secret-token")
    url = f"{live_backend}/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Accept": "application/json, text/event-stream"}
    async with httpx.AsyncClient() as http:
        assert (await http.post(url, json=body, headers=headers)).status_code == 401
        wrong = {**headers, "X-Game-Token": "wrong"}
        assert (await http.post(url, json=body, headers=wrong)).status_code == 401
    with_query = Client(f"{url}?token=secret-token")
    async with with_query as client:
        assert {t.name for t in (await client.list_tools()).tools} == TOOLS
    http_client = httpx.AsyncClient(headers={"X-Game-Token": "secret-token"})
    async with http_client:
        from mcp.client.streamable_http import streamable_http_client

        async with Client(streamable_http_client(url, http_client=http_client)) as client:
            assert {t.name for t in (await client.list_tools()).tools} == TOOLS

# ---------------- dungeon rules (cap and one entry, Nov 27, 2026) ----------------


def _linked(name: str, exit_to: str | None = None, entry: bool = False) -> dict:
    level = _small_level()
    level["level_name"] = name
    level["Behaviors"]["Exit"] = f"EastExit leads to '{exit_to}'." if exit_to else "No exits."
    level["Entrypoint"] = entry
    return level


async def test_apply_patch_cannot_set_entrypoint(server, moderation):
    patch = {"ops": [{"op": "set_field", "field": "Entrypoint", "value": True}]}
    out = (await _call(server, "apply_patch", {"level": _small_level(), "patch": patch})).structured_content
    assert out["ok"] is False and out["error"] == "patch" and "Entrypoint" in out["message"]
    assert moderation["calls"] == 0


async def test_apply_patch_refuses_a_link_that_joins_two_entries(server, moderation):
    # my_start is an entry; linking it into the published One Tool dungeon (entry 00_one_tool) is refused.
    patch = {"ops": [{"op": "set_behavior", "key": "Exit", "value": "EastExit leads to 'prompt_warrior_east'."}]}
    out = (await _call(server, "apply_patch", {"level": _linked("my_start", entry=True), "patch": patch})).structured_content
    assert out["ok"] is False and out["error"] == "dungeon" and "only one entry scene" in out["message"]


async def test_apply_patch_counts_your_levels_for_the_cap(server, moderation):
    from core.levels.dungeon import DUNGEON_MAX_LEVELS
    n = DUNGEON_MAX_LEVELS
    chain = {f"my_r{i}": _linked(f"my_r{i}", f"my_r{i + 1}" if i < n - 1 else None) for i in range(1, n)}
    head = _linked("my_r0", "my_r1", entry=True)  # n levels: my_r0 .. my_r{n-1}
    ok = await _call(server, "apply_patch", {"level": head, "patch": {"ops": [
        {"op": "set_behavior", "key": "Note", "value": "At the cap."}]}, "levels": chain})
    assert ok.structured_content["ok"] is True
    grow = {"ops": [{"op": "set_behavior", "key": "Exit", "value": f"EastExit leads to 'my_r{n}'."}]}
    out = (await _call(server, "apply_patch", {"level": chain[f"my_r{n-1}"], "patch": grow,
                                                "levels": {**chain, "my_r0": head, f"my_r{n}": _linked(f"my_r{n}")}})).structured_content
    assert out["ok"] is False and out["error"] == "dungeon" and f"{n + 1} scenes" in out["message"]


async def test_validate_level_enforces_one_entry(server, moderation):
    level = _linked("my_side", "prompt_warrior_west", entry=True)
    out = (await _call(server, "validate_level", {"level": level})).structured_content
    assert out == {"ok": False, "error": "dungeon", "message": out["message"]} and "00_prompt_warrior" in out["message"]
    assert moderation["calls"] == 0
    level["Entrypoint"] = False
    assert (await _call(server, "validate_level", {"level": level})).structured_content == {"ok": True}
