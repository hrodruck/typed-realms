"""Long rules (over VALUE_MAX_LEN): levels open and patch without being blocked, saving stays capped."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from core.api.behaviors_moderation import ModerationResult
from core.api.behaviors_validation import (
    VALUE_MAX_LEN,
    BehaviorsValidationError,
    long_rule_keys,
    validate_behaviors_dict,
)
from core.api.level_validation import LevelStructureError
from core.levels.patch import apply_and_check_patch, player_left_grid
from core.main import app

CHESS = json.loads((Path(__file__).resolve().parent.parent / "levels" / "03_chess.json").read_text(encoding="utf-8"))
LONG = "x" * (VALUE_MAX_LEN + 223)


def test_long_rule_keys_lists_rules_over_the_limit():
    assert long_rule_keys({"A": "short", "B": LONG, "C": "y" * VALUE_MAX_LEN}) == ["B"]
    assert long_rule_keys(CHESS["Behaviors"]) == []  # published rules now fit under VALUE_MAX_LEN


def test_validate_behaviors_dict_stays_strict_by_default():
    with pytest.raises(BehaviorsValidationError, match=f"exceeds maximum length of {VALUE_MAX_LEN} characters"):
        validate_behaviors_dict({"A": LONG})


def test_published_rules_validate_under_the_new_limit():
    published = CHESS["Behaviors"]["ActionValidity"]
    assert len(published.strip()) <= VALUE_MAX_LEN
    assert validate_behaviors_dict({"ActionValidity": published})["ActionValidity"] == published.strip()


def test_validate_behaviors_dict_opt_outs_are_narrow():
    assert validate_behaviors_dict({"A": LONG}, allow_long_rules=True) == {"A": LONG}
    assert validate_behaviors_dict({"A": LONG}, unchanged_from={"A": "  " + LONG + " "}) == {"A": LONG}
    with pytest.raises(BehaviorsValidationError, match="exceeds maximum length"):
        validate_behaviors_dict({"A": LONG + "!"}, unchanged_from={"A": LONG})
    with pytest.raises(BehaviorsValidationError, match="exceeds maximum length"):
        validate_behaviors_dict({"B": LONG}, unchanged_from={"A": LONG})
    with pytest.raises(BehaviorsValidationError, match="Too many rules"):
        validate_behaviors_dict({f"R{i}": "ok" for i in range(51)}, allow_long_rules=True)


async def test_assistant_patch_on_a_level_with_long_rules_passes_but_caps_new_text():
    level = copy.deepcopy(CHESS)
    patch = {"ops": [{"op": "set_field", "field": "InitialMessage", "value": "A new board."}]}
    out = await apply_and_check_patch(level, patch, moderate=False)
    assert out["InitialMessage"] == "A new board."
    assert out["Behaviors"]["ActionValidity"] == CHESS["Behaviors"]["ActionValidity"].strip()

    with pytest.raises(LevelStructureError, match="ActionValidity.*exceeds maximum length"):
        await apply_and_check_patch(level, {"ops": [
            {"op": "set_behavior", "key": "ActionValidity", "value": CHESS["Behaviors"]["ActionValidity"] + "x" * VALUE_MAX_LEN},
        ]}, moderate=False)
    with pytest.raises(LevelStructureError, match="NewRule.*exceeds maximum length"):
        await apply_and_check_patch(level, {"ops": [
            {"op": "set_behavior", "key": "NewRule", "value": LONG},
        ]}, moderate=False)


async def test_endpoint_opens_long_rules_but_apply_still_rejects(monkeypatch):
    monkeypatch.setattr("core.main.CHEAT_MODE_ENABLED", False)

    async def fake_moderate(behaviors):
        return ModerationResult(approved=True, reason="")

    monkeypatch.setattr("core.main.moderate_behaviors", fake_moderate)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")

        r = await client.post(f"/sessions/{sid}/level/validate", json={"behaviors": CHESS["Behaviors"]})
        assert r.status_code == 200 and r.json().get("approved") is True

        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        body = copy.deepcopy(snap)
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 200  # a published level applies unchanged
        body["Behaviors"]["Combat"] = LONG
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 400
        assert f"exceeds maximum length of {VALUE_MAX_LEN} characters" in r.json()["detail"]


def _room(player_in_grid: bool, player_cells: int) -> dict:
    cells = ["Floor;PlayerBody"] * player_cells + ["Floor"] * (3 - player_cells)
    return {
        "Objects": {
            "Floor": {"z_index": 10, "in_grid": True},
            "PlayerBody": {"z_index": 500, "in_grid": player_in_grid},
        },
        "Grid": [cells],
    }


def test_player_guard_ignores_a_player_that_is_not_on_the_grid():
    # The guard still catches an on-grid player that a patch removes or duplicates...
    assert player_left_grid(_room(True, 1), _room(True, 0))
    assert player_left_grid(_room(True, 1), _room(True, 2))
    assert not player_left_grid(_room(True, 1), _room(True, 1))
    # ...but not a PlayerBody declared with in_grid false (03_chess), even if a stray cell exists.
    assert not player_left_grid(_room(False, 1), _room(False, 0))
    assert not player_left_grid(_room(True, 1), _room(False, 0))
    assert not player_left_grid(CHESS, CHESS)


def test_player_guard_follows_the_controlled_by_body_not_its_name():
    def room(n):
        return {"Objects": {"Floor": {}, "Ana": {"state": "ControlledBy: Player"}}, "Grid": [["Floor;Ana" if n else "Floor"]]}
    assert player_left_grid(room(1), room(0))
    assert not player_left_grid(room(1), room(1))
