"""Unit tests for LevelRepository (v2-only loading, validation, normalization)."""

import json
import tempfile
from pathlib import Path

import pytest

from core.levels import LevelRepository


@pytest.fixture
def temp_levels_dir():
    """Create a temporary directory with a mix of valid v2 and invalid level files."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)

        # Valid v2 level
        valid = {
            "Objects": {"PlayerBody": {"z_index": 500, "in_grid": True}},
            "Grid": [["Floor"] * 10 for _ in range(10)],
            "Behaviors": {"Test": "Do the thing"},
            "InitialMessage": "Welcome to the test level.",
        }
        (d / "level_test_valid_v2.json").write_text(json.dumps(valid), encoding="utf-8")

        # Another valid (no .json in stem for normalization tests)
        (d / "level_another.json").write_text(json.dumps(valid), encoding="utf-8")

        # Invalid (missing required keys)
        invalid = {"Objects": {}, "Grid": []}  # missing Behaviors + InitialMessage
        (d / "level_bad_v1.json").write_text(json.dumps(invalid), encoding="utf-8")

        # Corrupt JSON
        (d / "level_corrupt.json").write_text("{ not valid json", encoding="utf-8")

        yield d


def test_loads_only_valid_v2_levels(temp_levels_dir):
    repo = LevelRepository(str(temp_levels_dir))
    names = repo.list_levels()

    assert "level_test_valid_v2" in names
    assert "level_another" in names
    assert "level_bad_v1" not in names  # rejected
    # corrupt file should not crash the loader
    assert all("corrupt" not in n for n in names)


def test_get_level_normalizes_stem_and_extension(temp_levels_dir):
    repo = LevelRepository(str(temp_levels_dir))

    # bare stem
    data = repo.get_level("level_test_valid_v2")
    assert data is not None
    assert "Objects" in data

    # with .json suffix (common from LLM or user input)
    data2 = repo.get_level("level_test_valid_v2.json")
    assert data2 is not None

    # Case-sensitive stem after suffix stripping (current normalization behavior)
    # Real levels use lowercase stems; LLM output that varies case is handled at call sites or via .lower() if needed later
    data3 = repo.get_level("level_another.json")
    assert data3 is not None


def test_get_level_returns_none_for_missing(temp_levels_dir):
    repo = LevelRepository(str(temp_levels_dir))
    assert repo.get_level("does_not_exist") is None
    assert repo.get_level("") is None
    assert repo.get_level(None) is None  # type: ignore[arg-type]


def test_reload_refreshes_from_disk(temp_levels_dir):
    repo = LevelRepository(str(temp_levels_dir))
    initial_count = len(repo.list_levels())

    # Add a new valid level on disk
    new_level = {
        "Objects": {"Extra": {}},
        "Grid": [["Floor"] * 10 for _ in range(10)],
        "Behaviors": {},
        "InitialMessage": "Dynamic",
    }
    (temp_levels_dir / "level_dynamic.json").write_text(json.dumps(new_level), encoding="utf-8")

    repo.reload()
    assert len(repo.list_levels()) == initial_count + 1
    assert "level_dynamic" in repo.list_levels()


def test_get_level_data_for_prompt_shape(temp_levels_dir):
    repo = LevelRepository(str(temp_levels_dir))
    shaped = repo.get_level_data_for_prompt("level_test_valid_v2")

    assert shaped is not None
    assert "objects" in shaped
    assert "grid" in shaped
    assert "behaviors" in shaped
    assert "initial_message" in shaped
    assert shaped["carried_message_to_new_level"] == ""