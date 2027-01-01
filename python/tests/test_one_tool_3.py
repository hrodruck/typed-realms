import json
from pathlib import Path

from core.levels.dungeon import dungeon_entrypoints, level_links, reachable_from
from core.levels.repository import LevelRepository

LEVELS = Path(__file__).resolve().parents[1] / "levels"
MAP = {
    "00_one_tool": "14_one_tool_3",
    "one_tool_medusa": "one_tool_3_medusa",
    "one_tool_west": "one_tool_3_west",
    "one_tool_east": "one_tool_3_east",
    "one_tool_exit": "one_tool_3_exit",
}


def test_one_tool_3_is_a_separate_copy_of_original_one_tool():
    repo = LevelRepository(LEVELS)
    catalog = {e["name"]: e for e in repo.list_catalog()}
    links = level_links({n: repo.get_level(n) for n in repo.list_levels()})
    levels = {n: repo.get_level(n) for n in repo.list_levels()}

    for src, dst in MAP.items():
        original = json.loads((LEVELS / f"{src}.json").read_text(encoding="utf-8"))
        copy = dict(repo.get_level(dst))
        assert copy.pop("OneTool3") is True
        # Compare room by room with the destination links rewritten.
        assert links.get(dst, set()) == {MAP[n] for n in links.get(src, set())}
        for key in original:
            if key == "Behaviors":
                assert list(copy[key])[0] == "SafeTravel"
                assert copy[key]["SafeTravel"] == (
                    "When no threat is visible or noticeable to the player, a move of any distance takes one tick. "
                    "A hidden threat may act first and interrupt the move partway."
                )
                rest = {k: v for k, v in copy[key].items() if k != "SafeTravel"}
                assert rest.keys() == original[key].keys()
                for name, text in original[key].items():
                    wanted = text
                    for a, b in MAP.items():
                        wanted = wanted.replace("'" + a + "'", "'" + b + "'")
                    if name in ("OneAction", "Movement", "TypingWindow"):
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
            else:
                assert copy[key] == original[key], (dst, key)
        assert "OneTool3" not in original
        assert dungeon_entrypoints(dst, levels) == ["14_one_tool_3"]
        assert dungeon_entrypoints(src, levels) == ["00_one_tool"]
        assert catalog[dst]["entrypoint"] == (dst == "14_one_tool_3")

    assert reachable_from("14_one_tool_3", links) | {"14_one_tool_3"} == set(MAP.values())
