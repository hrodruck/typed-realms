"""Hall of Inspiration: the entrypoint where the player picks a heroic inspiration (class).

The choice lives in the off-grid HeroicInspiration object and the CharacterSentences rule, which
carry into later levels through PersistencyKeys like any other object or rule. The Spellbook object
and rule carry only for a Mage.
"""

import json
from pathlib import Path

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository
from core.levels.dungeon import level_links

LEVEL = "07_hall_of_inspiration"
NEXT = "01_treasure_dungeon"
TEMPLATE = Path(__file__).resolve().parents[1] / "levels" / "99_level_template.json"

SENTENCES = {
    "Warrior": ("I never back down from a challenge.", "Anything I hold becomes a weapon in the Heavy damage bracket."),
    "Mage": ("I can only cast spells written in my spellbook, which begins empty. Each spell fades from the page once cast.",
             "I instantly copy into my spellbook any spell or magical effect I witness. I may destroy the spellbook to unleash a burst of Founder's light."),
    "Druid": ("I am never cruel to any living being.", "I can take the shape and properties of any modern-day animal."),
    "Sneak": ("I never leave treasure behind.", "I always find the hidden thing in a room."),
}


def _names(cell: str) -> list[str]:
    return [p.strip() for p in cell.split(";") if p.strip()]


def test_loads_validates_and_is_an_entrypoint(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    assert data is not None
    validate_behaviors_dict(data["Behaviors"])
    validate_level_structure(LevelApplyRequest(level_name=LEVEL, **data), require_name=True)
    catalog = {e["name"]: e for e in level_repo.list_catalog()}
    assert catalog[LEVEL]["entrypoint"] is True


def test_statues_hold_the_exact_sentences_and_grid_is_consistent(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    objects, grid = data["Objects"], data["Grid"]
    for cls, (binding, power) in SENTENCES.items():
        state = objects[f"{cls}Statue"]["state"]
        assert f'Binding: "{binding}"' in state and f'Power: "{power}"' in state
    placed = [t for row in grid for cell in row for t in _names(cell)]
    assert all(t in objects for t in placed)
    for cls in SENTENCES:
        assert placed.count(f"{cls}Statue") == 1
    assert placed.count("PlayerBody") == 1
    assert "InspirationHole" not in placed  # only opens after a choice
    assert _names(grid[4][5]) == ["Floor"]  # where ChooseInspiration opens it
    # Statues sit one tile in from the corners, so the player can walk around each of them.
    for cls, (r, c) in {"Warrior": (3, 3), "Mage": (3, 6), "Druid": (6, 3), "Sneak": (6, 6)}.items():
        assert _names(grid[r][c]) == ["Floor", f"{cls}Statue"]
    assert _names(grid[8][4]) == ["Floor", "PlayerBody"]
    # The hole cell can be reached from the start without crossing walls or statues.
    blocked = {(r, c) for r, row in enumerate(grid) for c, cell in enumerate(row) if _names(cell) != ["Floor"]}
    blocked.discard((8, 4))
    seen, todo = {(8, 4)}, [(8, 4)]
    while todo:
        r, c = todo.pop()
        for nr, nc in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
            if (nr, nc) not in seen and (nr, nc) not in blocked and 0 <= nr < 10 and 0 <= nc < 10:
                seen.add((nr, nc))
                todo.append((nr, nc))
    assert (4, 5) in seen
    hero = objects["HeroicInspiration"]
    assert hero["in_grid"] is False and hero["state"] == "none chosen"


def test_behaviors_link_to_next_level_and_keep_template_rules(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    behaviors = data["Behaviors"]
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))["Behaviors"]
    assert all(behaviors[k] == v for k, v in template.items() if k not in ("Routing", "TypingWindow"))  # Routing is per room; TypingWindow is new in the template
    assert behaviors["CharacterSentences"].startswith(
        "The player character's identity comes from the HeroicInspiration object.")
    assert "4,5" in behaviors["ChooseInspiration"]
    links = level_links({LEVEL: data, NEXT: level_repo.get_level(NEXT)})
    assert links[LEVEL] == {NEXT}


CHARACTER_SENTENCES = (
    "The player character's identity comes from the HeroicInspiration object. Until a class is chosen, "
    "this rule does nothing. Once chosen, its two Sentences are absolute facts about the character for the "
    "whole game. The Binding is a hard constraint: if a command would break it, the character refuses or "
    "cannot do it, the Player View says why in one line, and no action is spent. Never resolve an action "
    "that breaks it, even partially. If circumstances push against it, narrate the strain; the character "
    "still keeps it. The Power reliably works: an action squarely within its wording succeeds without a "
    "check, and the world honors it. Interpret it generously but literally: it grants nothing beyond its "
    "wording, and ActionValidity governs everything else, including how far a creative use can go. "
    "Check every command against the Binding; it outranks level rules."
)


def test_character_sentences_is_exactly_rodrigos_text(level_repo: LevelRepository):
    assert level_repo.get_level(LEVEL)["Behaviors"]["CharacterSentences"] == CHARACTER_SENTENCES


def test_spellbook_is_off_grid_and_only_for_a_mage(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    book, behaviors = data["Objects"]["Spellbook"], data["Behaviors"]
    assert book["in_grid"] is False and book["state"] == "empty"
    assert "Spellbook" not in json.loads(data["Objects"]["Inventory"]["state"])
    assert all("Spellbook" not in cell for row in data["Grid"] for cell in row)
    assert behaviors["Spellbook"] == (
        "Spellbook.state lists spells the Mage has witnessed. Each listed spell can be cast once, "
        "then is erased; witnessing it again re-adds it. The Mage can cast only listed spells. "
        "A listed spell's own behavior, if any, is carried to the next level with the Spellbook and dropped "
        "once the spell is erased. The Mage may destroy the Spellbook (one Interact) to unleash a burst of "
        "Founder's light: the Hush is driven from the room, or the Warden kneels, whichever is here. "
        "The book is gone; no spell can be copied or cast after. In Player View, name only "
        '"a burst of Founder\'s light"; do not say what it does.')
    assert 'Mage wooden staff plus "Spellbook"' in behaviors["ChooseInspiration"]
    assert "Spellbook" not in behaviors["ChooseInspiration"].split("HeroicInspiration.state to", 1)[1].split(";", 1)[0]
    assert "only if the class is Mage" in behaviors["InspirationHole"]
    assert "its listed spells' behaviors" in behaviors["InspirationHole"]
    assert "'Remembers:' note" in behaviors["OtherCharacters"]
    assert "Spellbook" not in behaviors["CharacterSentences"]


def test_choice_updates_the_player_look(level_repo: LevelRepository):
    rule = level_repo.get_level(LEVEL)["Behaviors"]["ChooseInspiration"]
    assert "PlayerBody.sprite_description" in rule and "PlayerBody.state" in rule
    for look in (
        "adventurer in dented plate armor with a broad shield and a broadsword",
        "robed adventurer in a starry blue hood holding a wooden staff and an empty book",
        "adventurer in a leaf-green cloak with a wooden club and antler circlet",
        "adventurer in a dark hooded leather coat with a knife and a coin pouch, light on their feet",
    ):
        assert look in rule
    assert "Healthy sneak (health 20/20); agile" in rule
    assert "Mage and Druid stay unarmored" in rule


def test_choice_adds_a_flavor_weapon(level_repo: LevelRepository):
    rule = level_repo.get_level(LEVEL)["Behaviors"]["ChooseInspiration"]
    assert "add the class weapon to Inventory.state" in rule and "all deal normal damage" in rule
    for weapon in ("Warrior broadsword", "Mage wooden staff", "Druid wooden club", "Sneak knife"):
        assert weapon in rule
    assert "witness" in level_repo.get_level(LEVEL)["Objects"]["MageStatue"]["state"]
