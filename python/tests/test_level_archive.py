"""Retired levels live in python/levels/archive/ and are never published."""

import json
import re
from pathlib import Path

from core.levels import LevelRepository
from core.levels.repository import ARCHIVE_DIRNAME

LEVELS = Path("levels")
ARCHIVE = LEVELS / ARCHIVE_DIRNAME


def test_archive_levels_are_not_loaded(level_repo: LevelRepository):
    archived = sorted(p.stem for p in ARCHIVE.glob("*.json"))
    assert archived, "archive folder should hold the retired levels"
    published = set(level_repo.list_levels())
    assert not published & set(archived)
    catalog = {e["name"] for e in level_repo.list_catalog()}
    assert not catalog & set(archived)
    assert "99_level_template" in published


def test_loader_ignores_any_subfolder(tmp_path):
    src = json.loads((LEVELS / "99_level_template.json").read_text(encoding="utf-8"))
    (tmp_path / "top.json").write_text(json.dumps(src), encoding="utf-8")
    (tmp_path / ARCHIVE_DIRNAME).mkdir()
    (tmp_path / ARCHIVE_DIRNAME / "old.json").write_text(json.dumps(src), encoding="utf-8")
    assert LevelRepository(str(tmp_path)).list_levels() == ["top"]


def test_published_levels_do_not_link_into_the_archive(level_repo: LevelRepository):
    archived = [p.stem for p in ARCHIVE.glob("*.json")]
    for name in level_repo.list_levels():
        text = " ".join(level_repo.get_level(name)["Behaviors"].values())
        for old in archived:
            assert not re.search(r"(?<![\w])" + re.escape(old) + r"(?![\w])", text), (name, old)
