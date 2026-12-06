"""Patch notes for the start screen. The source of truth is python/data/patch_notes.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

PATCH_NOTES_PATH = Path(__file__).resolve().parents[2] / "data" / "patch_notes.json"


def load_patch_notes(path: Path = PATCH_NOTES_PATH) -> Dict[str, Any]:
    """{"client_version": str, "entries": [{version, date, items}]}, read fresh from disk.

    A missing or unreadable file gives empty notes; the client then shows a short fallback.
    """
    empty: Dict[str, Any] = {"client_version": "", "entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    entries = data.get("entries")
    return {
        "client_version": str(data.get("client_version", "")),
        "entries": entries if isinstance(entries, list) else [],
    }
