import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.main import app

PROTOTYPES = [
    "02_dont_wake_the_dragon",
    "05_poem",
    "07_hall_of_inspiration",
    "08_bramble_hollow",
    "98_magic_template",
]
SUBROOMS = [
    "09_glowcap_grove",
    "magic_drowning_gears",
    "magic_echo_knight",
    "magic_lightless_gallery",
]
HIDDEN = PROTOTYPES + SUBROOMS


@pytest.fixture(autouse=True)
def _no_client_token(monkeypatch):
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    monkeypatch.delenv("HIDDEN_ENTRYPOINTS", raising=False)


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _catalog(client):
    r = await client.get("/levels/catalog")
    assert r.status_code == 200
    return {item["name"]: item for item in r.json()["levels"]}


async def _session(client, body=None):
    r = await client.post("/sessions", json=body) if body else await client.post("/sessions")
    assert r.status_code == 200
    return r.json()["session_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "", " , "])
async def test_nothing_is_hidden_by_default(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("HIDDEN_ENTRYPOINTS", value)
    monkeypatch.setattr(main_module, "DEFAULT_STARTING_LEVEL", "05_poem")
    async with _client() as client:
        catalog = await _catalog(client)
        # The prototype realms are archived now, so none of them is listed.
        assert not set(HIDDEN) & set(catalog)
        sid = await _session(client)
        r = await client.post(f"/sessions/{sid}/start?use_mock=true")
        assert r.status_code == 200
        assert r.json()["level_name"] == "05_poem"


@pytest.mark.asyncio
async def test_hidden_realms_are_not_listed_or_started(monkeypatch):
    async with _client() as client:
        existing = await _session(client)
        r = await client.post(f"/sessions/{existing}/start?use_mock=true&starting_level=05_poem")
        assert r.status_code == 200

        monkeypatch.setenv("HIDDEN_ENTRYPOINTS", ", ".join(HIDDEN))
        catalog = await _catalog(client)
        assert not set(HIDDEN) & set(catalog)
        assert catalog["10_oakhaven_square"]["entrypoint"]
        assert {name for name, item in catalog.items() if item["entrypoint"]} == {
            "00_prompt_warrior", "03_chess", "10_oakhaven_square", "99_level_template"
        }

        sid = await _session(client, {"world": "oakhaven", "resume_code": "OAK-AAAA"})
        library = {
            "05_poem": json.loads(Path("levels/05_poem.json").read_text(encoding="utf-8"))
        }
        await client.post(f"/sessions/{sid}/levels/sync", json={"levels": library})
        for name in HIDDEN + ["05_poem.json", " 08_bramble_hollow "]:
            r = await client.post(
                f"/sessions/{sid}/start",
                params={"use_mock": "true", "starting_level": name},
            )
            assert r.status_code == 403, (name, r.text)

        r = await client.post(
            f"/sessions/{sid}/level/apply",
            json={"level_name": "05_poem"},
        )
        assert r.status_code == 403

        r = await client.post(f"/sessions/{existing}/join", json={"name": "Guest"})
        assert r.status_code == 403
        # Saved data is kept.
        r = await client.get(f"/sessions/{existing}/state")
        assert r.status_code == 200
        assert r.json()["level_name"] == "05_poem"

        monkeypatch.setattr(main_module, "DEFAULT_STARTING_LEVEL", "05_poem")
        r = await client.post(f"/sessions/{sid}/start?use_mock=true")
        assert r.status_code == 403

        for name in ("00_one_tool", "10_oakhaven_square"):
            allowed = await _session(client)
            r = await client.post(
                f"/sessions/{allowed}/start",
                params={"use_mock": "true", "starting_level": name},
            )
            assert r.status_code == 200, (name, r.text)


@pytest.mark.asyncio
async def test_hiding_a_persistent_entrypoint_blocks_its_world(monkeypatch):
    async with _client() as client:
        sid = await _session(client)
        r = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square"
        )
        assert r.status_code == 200, r.text
        state = r.json()

        monkeypatch.setenv("HIDDEN_ENTRYPOINTS", "10_oakhaven_square")
        catalog = await _catalog(client)
        assert "10_oakhaven_square" not in catalog
        assert "oakhaven_market" not in catalog

        for name in ("10_oakhaven_square", "oakhaven_market"):
            other = await _session(client)
            r = await client.post(
                f"/sessions/{other}/start",
                params={"use_mock": "true", "starting_level": name},
                json={
                    "world": "oakhaven",
                    "resume_code": state.get("resume_code") or None,
                },
            )
            assert r.status_code == 403, (name, r.text)

        monkeypatch.delenv("HIDDEN_ENTRYPOINTS")
        other = await _session(client)
        r = await client.post(
            f"/sessions/{other}/start?use_mock=true&starting_level=10_oakhaven_square"
        )
        assert r.status_code == 200, r.text
