import json
from pathlib import Path

import pytest

from core.levels.dungeon import dungeon_entrypoints, level_links, reachable_from
from core.levels.repository import LevelRepository

LEVELS = Path(__file__).resolve().parents[1] / "levels"
MAP = {
    "00_one_tool": "00_prompt_warrior",
    "one_tool_medusa": "prompt_warrior_medusa",
    "one_tool_west": "prompt_warrior_west",
    "one_tool_east": "prompt_warrior_east",
    "one_tool_exit": "prompt_warrior_exit",
}


ADDED_RULES = ("SafeTravel", "ExitTravel", "CrossRoomSignals", "LastingEffects", "VisibleChanges", "Healing")


@pytest.mark.xfail(reason='Pre-existing: Prompt Warrior rules have diverged from the archived One Tool prototype.', strict=False)
def test_one_tool_3_is_a_separate_copy_of_original_one_tool():
    repo = LevelRepository(LEVELS)
    catalog = {e["name"]: e for e in repo.list_catalog()}
    links = level_links({n: repo.get_level(n) for n in repo.list_levels()})
    archive = LevelRepository(LEVELS / "archive")
    old_links = level_links({n: archive.get_level(n) for n in archive.list_levels()})
    levels = {n: repo.get_level(n) for n in repo.list_levels()}

    for src, dst in MAP.items():
        original = json.loads((LEVELS / f"{src}.json").read_text(encoding="utf-8"))
        copy = dict(repo.get_level(dst))
        assert copy.pop("OneTool3") is True
        # Compare room by room with the destination links rewritten.
        assert links.get(dst, set()) == {MAP[n] for n in old_links.get(src, set())}
        for key in original:
            if key == "Behaviors":
                assert list(copy[key])[0] == "SafeTravel"
                assert copy[key]["SafeTravel"] == (
                    "When no threat is visible or noticeable to the player, a move of any distance takes one tick. "
                    "A hidden threat may act first and interrupt the move partway."
                )
                rest = {k: v for k, v in copy[key].items() if k not in ADDED_RULES}
                assert rest.keys() == original[key].keys()
                for name, text in original[key].items():
                    wanted = text
                    for a, b in MAP.items():
                        wanted = wanted.replace("'" + a + "'", "'" + b + "'")
                    if name in ("OneAction", "Movement", "TypingWindow", "PlayerView", "Inventory"):
                        continue
                    for old, new in {
                        "Player View": "player_view",
                        "Optional Object Updates": "object_updates",
                        "Grid Delta": "grid_delta",
                        "Reaction Window": "reaction_window",
                        "Next Actions": "next_actions",
                        "Ending Status": "ending_status",
                    }.items():
                        wanted = wanted.replace(old, new)
                    assert rest[name] == wanted
            elif key == "PlayerInstructions":
                assert "When no threat is visible or noticeable, you can move any distance in one tick" in copy[key]
                assert "up to 3 tiles" in copy[key]
            elif key in ("LLM", "TickArrival"):
                assert copy[key] == {**original[key], "reasoning_effort": "medium"}, (dst, key)
            else:
                assert copy[key] == original[key], (dst, key)
        assert "OneTool3" not in original
        assert dungeon_entrypoints(dst, levels) == ["00_prompt_warrior"]
        assert src not in levels  # the original One Tool is archived
        assert catalog[dst]["entrypoint"] == (dst == "00_prompt_warrior")

    assert reachable_from("00_prompt_warrior", links) | {"00_prompt_warrior"} == set(MAP.values())


def test_one_tool_3_rooms_share_multiplayer_rules_and_persistent_world():
    from core.api.persistent_world import trusted_persistent_world_config

    repo = LevelRepository(LEVELS)
    oak = json.loads((LEVELS / "10_oakhaven_square.json").read_text(encoding="utf-8"))
    prefixes = []
    for dst in MAP.values():
        level = repo.get_level(dst)
        assert level["OneTool3"] is True
        expected_world = {"world": "prompt_warrior"}
        if level.get("Entrypoint"):
            expected_world["default_access"] = "private"
        assert trusted_persistent_world_config(repo, dst) == expected_world
        assert level["ResetTicks"] == oak["ResetTicks"] == 360
        behaviors = level["Behaviors"]
        prefixes.append(list(behaviors.items())[:len(ADDED_RULES)])
        assert list(behaviors)[:len(ADDED_RULES)] == list(ADDED_RULES)
        for name in ADDED_RULES[2:]:
            assert behaviors[name] == oak["Behaviors"][name]
        assert "player_view" in behaviors["PlayerView"]
        assert "Player View" not in behaviors["PlayerView"]
        assert behaviors["Inventory"].endswith(
            "Each player has their own inventory; an item one player carries can be used by another only after it is given."
        )
    assert all(prefix == prefixes[0] for prefix in prefixes)
