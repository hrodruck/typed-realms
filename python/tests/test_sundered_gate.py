"""The Sundered Gate: one vault, three seals, for the Artificer, the Daynight mage and the Elementalist."""

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from core.api.behaviors_validation import MAX_RULE_COUNT
from core.levels import LevelRepository
from core.levels.patch import validate_level_dict
from core.main import app

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
LEVEL = "97_sundered_gate"
HEADLESS = Path(__file__).resolve().parents[1] / "core" / "headless"
CHANT_RULES = [
    "ClassPick",
    "ElementalistDomain",
    "DaynightDomain",
    "ArtificerDomain",
    "Chant",
    "ChantEcho",
    "Braids",
    "Noise",
    "Fizzle",
    "SpellPower",
    "RangedActions",
    "DangerMarkers",
]
TAUGHT = ("Elementalist", "Daynight mage", "Artificer")


def _load(name):
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _commands(path: Path) -> list[str]:
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def test_sundered_gate_loads_and_keeps_the_chant_rules():
    repo = LevelRepository(str(LEVELS_DIR))
    level = _load(LEVEL)
    template = _load("98_magic_template")
    assert repo.get_level(LEVEL) is not None
    validate_level_dict(level)
    assert len(level["Behaviors"]) <= MAX_RULE_COUNT
    for rule in CHANT_RULES:
        assert rule in level["Behaviors"]
    for rule, text in template["Behaviors"].items():
        assert level["Behaviors"][rule] == text
    assert level["Entrypoint"] is True and level["LiveClock"] is True and level["MaxTicks"] == 30
    assert {e["name"]: e for e in repo.list_catalog()}[LEVEL]["entrypoint"] is True
    assert level["Objects"]["PlayerBody"]["state"] == template["Objects"]["PlayerBody"]["state"]
    assert level["Objects"]["Inventory"]["state"] == '["sword"]'
    assert sorted(level["StarterChants"]) == sorted(TAUGHT)


def test_only_the_three_classes_can_be_picked():
    pick = _load(LEVEL)["Behaviors"]["ClassPick"]
    for name in TAUGHT:
        assert name in pick
    assert "Kin mage" not in pick and "Beastspeaker" not in pick and "Wordwright" not in pick
    assert "A player without a class cannot cast." in pick


def test_each_seal_tests_one_class_and_names_its_limit():
    level = _load(LEVEL)
    rules = level["Behaviors"]
    mechanism, threshold, element, win = (
        rules["MechanismSeal"],
        rules["ThresholdSeal"],
        rules["ElementSeal"],
        rules["WinCondition"],
    )
    assert "mainspring is wound" in mechanism and "mechanism seal loose" in mechanism
    assert "pause between its beats" in mechanism and "does not loose the seal" in mechanism
    assert "The room is not dusk" in threshold
    assert "carved day and that carved night" in threshold
    assert "element seal loose" in element and "cold dry stone bowl" in element
    assert "cannot reach the Sentinel's furnace" in element
    assert "Hands cannot move the Sluice" in element
    assert "any one loose seal opens it" in win
    assert "HasWon true" in win and "does not loose a seal" in win
    placed = [
        p.strip() for row in level["Grid"] for cell in row for p in cell.split(";") if p.strip()
    ]
    for name in (
        "Sentinel",
        "NorthExit",
        "Hourglass",
        "Cistern",
        "Sluice",
        "Brazier",
        "WardGlyph",
        "HighWindow",
    ):
        assert name in level["Objects"] and placed.count(name) == 1
    assert placed.count("PlayerBody") == 1
    assert all(len(row) == len(level["Grid"][0]) for row in level["Grid"])


def test_bench_scripts_cover_each_class():
    files = {
        "Artificer": HEADLESS / "bench_commands_sundered_gate_artificer.txt",
        "Daynight mage": HEADLESS / "bench_commands_sundered_gate_daynight.txt",
        "Elementalist": HEADLESS / "bench_commands_sundered_gate_elementalist.txt",
    }
    opened = []
    for label, path in files.items():
        lines = _commands(path)
        assert lines, path.name
        assert label in lines[0]
        assert any("!" in line for line in lines)
        opened.append(lines[0])
    assert len(set(opened)) == 3


@pytest.mark.asyncio
async def test_sundered_gate_starts_as_a_live_clock_entrypoint(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        started = (
            await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={LEVEL}")
        ).json()
        assert started["level_name"] == LEVEL
        assert started["live_clock"] is True
        assert "sealed vault" in started["narrative"]
        assert any("NorthExit" in cell for row in started["grid"] for cell in row)
        assert any("PlayerBody" in cell for row in started["grid"] for cell in row)
