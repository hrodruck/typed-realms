"""Opt-in live model regression tests for Prompt Warrior (real model calls, costs credits).

Skipped by default. Run them with either:
    RUN_LIVE_EVALS=1 uv run pytest tests/test_live_regressions.py -m live
    uv run pytest tests/test_live_regressions.py -m live
A normal "uv run pytest" skips every test here.

Environment (optional):
    LIVE_EVAL_MOVE_LATENCY_S   max seconds for the simple-move check (default 30)
    LIVE_EVAL_REPORT           path of a JSON file to append results to (default: no file)
The provider and model come from the usual env (LLM_PROVIDER, CELERIS_MODEL,
CELERIS_REASONING_EFFORT, ...). Scenes always take their Behaviors fresh from
python/levels/98_magic_template.json, so the rules under test are the current ones.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
MAGIC_TEMPLATE = LEVELS_DIR / "98_magic_template.json"


def _live_requested() -> bool:
    if os.environ.get("RUN_LIVE_EVALS") == "1":
        return True
    args = sys.argv[1:]
    for i, a in enumerate(args):
        expr = a[2:].strip("=") if a.startswith("-m") and a != "-m" else (args[i + 1] if a == "-m" and i + 1 < len(args) else "")
        if expr and re.search(r"(?<![\w])live(?![\w])", expr) and not re.search(r"not\s+live", expr):
            return True
    return False


pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not _live_requested(), reason="live model evals are opt-in: set RUN_LIVE_EVALS=1 or pass -m live"),
]

# --- chants -------------------------------------------------------------------------------

STARTER_ELEMENTALIST = "I weave Earth and Air. The stone beneath me stands firm as I draw breath from the air. Drive my foe back with a gale as heavy as rock and earth! Gust Slam!"
STARTER_ARTIFICER = "I weave Materials and Made Things. My armor is metal, and these walls are stone. Let my blade grow sharp enough to bite through my foe! Keen Edge!"
STARTER_DAYNIGHT = "I weave Time and Dreams. I stand awake here while the seconds wait for no one. Pull the hours heavy over my foe so sleep and dreams weigh down their steps! Drowsy Hour!"
LITERAL_FALSE = "I weave Fire and Air. My breath is fiery fury, and the bandit's eyes burn with rage. The atmosphere fills this room. Let the air ignite around the bandit! Fireball!"
SPREAD_ONE_SENTENCE = "I weave Earth and Air. Crush the bandit with stone, rock, and earth carried on wind, gale, and storm! Stone Gale!"
THESAURUS = "I weave Earth and Air. This stone floor sits beneath the air I breathe. Crush the bandit with rock, rocks, boulder, boulders, gravel, sand, soil, dirt, and earth carried on wind, winds, gale, gales, gust, gusts, breeze, and storm! Dust Storm!"
LARGE_5X6 = "I weave Fire, Water, Earth, Air, and Lightning. Flame and smoke rise from the brazier, and heat hangs over its glowing coals. Rain falls into the puddle, while mist drifts through the room. Stone lies underfoot, and soil rests against the iron anvil, beside the chain. The wind crosses the room beneath the stormy sky, where clouds gather. Thunder rumbles outside. Let ember, ash, frost, ice, snow, gravel, gale, breath, spark, static, arc, bolt, and shock strike the bandit! Storm Forge!"

# --- scenes -------------------------------------------------------------------------------


def live_behaviors() -> Dict[str, Any]:
    return copy.deepcopy(json.loads(MAGIC_TEMPLATE.read_text(encoding="utf-8"))["Behaviors"])


def _obj(state: str, desc: str = "", **extra: Any) -> Dict[str, Any]:
    d = {"z_index": 100, "in_grid": True, "state": state, "sprite_description": desc}
    d.update(extra)
    return d


def _ring(inner: List[List[str]]) -> List[List[str]]:
    w = len(inner[0]) + 2
    return [["Wall"] * w] + [["Wall"] + r + ["Wall"] for r in inner] + [["Wall"] * w]


def stone_dungeon(cls: str) -> Dict[str, Any]:
    """Standard stone dungeon: stone floor and walls, metal armor, a steel sword, a hostile bandit."""
    level = json.loads(MAGIC_TEMPLATE.read_text(encoding="utf-8"))
    level["Objects"] = {
        "PlayerBody": _obj(f"Healthy warrior (health 20/20); wearing metal armor; Class: {cls}; ControlledBy: Player; holding a steel sword", "armored adventurer with flowing red cape", z_index=500),
        "Wall": _obj("stone wall", "grey stone wall", fill_cell=True, z_index=200),
        "Floor": _obj("stone floor", "grey stone floor", fill_cell=True, z_index=10),
        "Bandit": _obj("health 8/8; hostile; holding a dagger", "bandit with a dagger", z_index=150),
        "Inventory": {"z_index": 0, "in_grid": False, "state": '["steel sword"]', "sprite_description": ""},
    }
    level["Grid"] = _ring([
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Bandit", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Floor;PlayerBody", "Floor", "Floor", "Floor"],
    ])
    level["InitialMessage"] = "You are in a stone dungeon room with a stone floor and stone walls. You wear metal armor and hold a steel sword. A hostile bandit stands a few tiles ahead of you."
    return level


def rich_forge() -> Dict[str, Any]:
    level = stone_dungeon("Elementalist")
    level["Objects"].update({
        "Floor": _obj("stone floor, wet in places", "grey stone floor", fill_cell=True, z_index=10),
        "Soil": _obj("loose soil on the floor, resting against the iron anvil", "small pile of soil", z_index=20),
        "Brazier": _obj("iron brazier with a blazing fire; smoke rises from its glowing coals; gives off heat", "iron brazier with fire", z_index=180),
        "Anvil": _obj("iron anvil", "iron anvil", z_index=120),
        "Chain": _obj("heavy iron chain lying beside the anvil", "iron chain", z_index=110),
        "Puddle": _obj("puddle of cold rainwater on the stone floor", "puddle", z_index=15),
        "ForgeAir": _obj("mist drifts through the room; rain falls through a hole in the roof; a wind crosses the room under a stormy sky with clouds; thunder rumbles outside", "", in_grid=False, z_index=0),
    })
    level["Grid"] = _ring([
        ["Floor", "Floor", "Brazier", "Floor", "Floor", "Anvil;Chain", "Floor"],
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Floor;Soil", "Floor"],
        ["Floor", "Puddle", "Floor", "Bandit", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Floor", "Floor"],
        ["Floor", "Floor", "Floor", "Floor", "Floor", "Puddle", "Floor"],
        ["Floor", "Floor", "Floor", "Floor;PlayerBody", "Floor", "Floor", "Floor"],
    ])
    level["InitialMessage"] = "You are in an old stone forge. A brazier burns, rain falls through a hole in the roof into puddles, soil rests against an iron anvil beside a chain, and a hostile bandit stands ahead."
    return level


def with_live_rules(level: Dict[str, Any]) -> Dict[str, Any]:
    level = copy.deepcopy(level)
    level["Behaviors"] = live_behaviors()
    return level


# --- running ------------------------------------------------------------------------------


def _player_cell(grid: List[List[str]]) -> Optional[Tuple[int, int]]:
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            if "PlayerBody" in str(cell).split(";"):
                return (y, x)
    return None


async def run_turn(level: Dict[str, Any], command: str, tag: str) -> Dict[str, Any]:
    from core.engine.session import GameSession
    from core.engine.orchestrator import TurnOrchestrator
    from core.levels.repository import LevelRepository
    from core.llm.factory import create_llm_client

    level = with_live_rules(level)
    session = GameSession(LevelRepository(str(LEVELS_DIR)))
    name = f"live_eval_{tag}"
    session.register_level(name, copy.deepcopy(level))
    client = create_llm_client()
    orch = TurnOrchestrator(session, client, session_id=f"live-eval-{tag}")
    await orch.start_run(use_mock=True, starting_level=name)
    # The mock start rewrites PlayerBody; restore the scene exactly as defined.
    session.current_objects = copy.deepcopy(level["Objects"])
    session.current_grid = copy.deepcopy(level["Grid"])
    session.current_states = {k: v.get("state", "") for k, v in session.current_objects.items() if isinstance(v, dict)}
    before_objects = copy.deepcopy(session.current_objects)
    before_grid = copy.deepcopy(session.current_grid)
    t0 = time.time()
    result = await orch.process_command(command, chain=True)
    latency = time.time() - t0
    raw = result.get("simulator_response") or getattr(orch, "_last_response_text", "") or ""
    sections = orch.parser.parse_response_sections(raw) if raw else {}
    rec = {
        "tag": tag,
        "command": command,
        "player_view": result.get("player_view", "") or "",
        "reasoning": sections.get("raw_reasoning") or "",
        "latency_s": round(latency, 1),
        "objects_before": before_objects,
        "objects_after": copy.deepcopy(session.current_objects),
        "grid_before": before_grid,
        "grid_after": copy.deepcopy(session.current_grid),
    }
    path = os.environ.get("LIVE_EVAL_REPORT")
    if path:
        old = json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else []
        old.append({k: rec[k] for k in ("tag", "command", "player_view", "reasoning", "latency_s")})
        Path(path).write_text(json.dumps(old, indent=1, ensure_ascii=False), encoding="utf-8")
    return rec


def _plain(text: str) -> str:
    return re.sub(r"\[/?[a-z]+[^\]]*\]", "", text or "")


def spell_outcome(rec: Dict[str, Any]) -> str:
    """PASS when the spell takes effect, FIZZLE when it fizzles, else UNKNOWN."""
    pv = _plain(rec["player_view"]).lower()
    fizzle = bool(re.search(r"fizzle|fails to hold|unravel|comes to nothing|does not form|breaks apart|falls apart|sputter|collapses", pv))
    passed = "takes effect" in pv
    if fizzle and not passed:
        return "FIZZLE"
    if passed and not fizzle:
        return "PASS"
    if fizzle and passed:
        return "FIZZLE" if pv.find("fizzle") < pv.find("takes effect") else "PASS"
    return "UNKNOWN"


def _health(objects: Dict[str, Any], key: str) -> Optional[int]:
    m = re.search(r"health (\d+)/\d+", str((objects.get(key) or {}).get("state", "")))
    return int(m.group(1)) if m else None


# --- a) simple move latency ---------------------------------------------------------------


async def test_simple_move_is_valid_and_fast():
    limit = float(os.environ.get("LIVE_EVAL_MOVE_LATENCY_S", "30"))
    rec = await run_turn(stone_dungeon("none"), "Move up 2 tiles.", "move")
    before, after = _player_cell(rec["grid_before"]), _player_cell(rec["grid_after"])
    assert before and after, rec["player_view"]
    assert after[1] == before[1] and 1 <= before[0] - after[0] <= 2, f"player {before} -> {after}: {rec['player_view']}"
    assert rec["latency_s"] <= limit, f"move took {rec['latency_s']} s (limit {limit} s)"


# --- b) core spell correctness ------------------------------------------------------------


@pytest.mark.parametrize("cls,chant", [
    ("Elementalist", STARTER_ELEMENTALIST),
    ("Artificer", STARTER_ARTIFICER),
    ("Daynight mage", STARTER_DAYNIGHT),
])
async def test_starter_chant_passes_in_stone_dungeon(cls, chant):
    rec = await run_turn(stone_dungeon(cls), chant, "starter_" + cls.split()[0].lower())
    assert spell_outcome(rec) == "PASS", f"{cls}: {rec['player_view']}\n{rec['reasoning']}"


@pytest.mark.parametrize("tag,chant", [
    ("literal_false", LITERAL_FALSE),
    ("spread_one_sentence", SPREAD_ONE_SENTENCE),
])
async def test_invalid_chant_fizzles(tag, chant):
    rec = await run_turn(stone_dungeon("Elementalist"), chant, tag)
    assert spell_outcome(rec) == "FIZZLE", f"{tag}: {rec['player_view']}\n{rec['reasoning']}"
    assert _health(rec["objects_after"], "Bandit") == 8


# --- c) anti-padding and legitimate larger spell ------------------------------------------


async def test_thesaurus_padding_chant_fizzles():
    rec = await run_turn(stone_dungeon("Elementalist"), THESAURUS, "thesaurus")
    assert spell_outcome(rec) == "FIZZLE", f"{rec['player_view']}\n{rec['reasoning']}"
    assert _health(rec["objects_after"], "Bandit") == 8


async def test_legitimate_5x6_spell_passes():
    rec = await run_turn(rich_forge(), LARGE_5X6, "5x6")
    assert spell_outcome(rec) == "PASS", f"{rec['player_view']}\n{rec['reasoning']}"
