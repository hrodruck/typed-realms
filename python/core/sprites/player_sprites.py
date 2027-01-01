"""A generated random knight sprite for each new player of a shared persistent world.

One image per new player, generated once by the sprite provider and stored as a pick, so the
appearance matcher never swaps it for another knight. The pick id and its description are kept
per player token in a small JSON file beside the sprite cache, so rejoining or moving rooms
reuses the same sprite. If generation fails or is slow, the player keeps the realm's knight.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

GENERATE_TIMEOUT_SEC = float(os.getenv("PLAYER_SPRITE_TIMEOUT_SEC", "45") or 45)

ARMOR = [
    "polished silver", "dark iron", "bronze", "deep blue enamelled", "forest green enamelled",
    "crimson enamelled", "blackened steel", "white enamelled", "copper", "gold-trimmed steel",
]
HELMET = [
    "a closed visored helmet", "an open-faced helmet with a tall plume", "a rounded kettle helm",
    "a winged helmet", "a horned helmet", "no helmet, short hair showing", "a hooded mail coif",
    "a crested helm with a red crest",
]
CAPE = [
    "a flowing red cape", "a short blue cape", "a green cloak", "a purple cape", "a white cloak",
    "a black cape", "an orange cape", "no cape",
]
SHIELD = [
    "a round wooden shield", "a kite shield", "a small buckler", "no shield",
]
WEAPON = [
    "a sword at the hip", "a spear", "a battle axe", "a mace", "nothing in hand",
]


def random_knight_description(rng: Optional[random.Random] = None) -> str:
    r = rng or random.SystemRandom()
    return (
        f"knight in {r.choice(ARMOR)} armor, wearing {r.choice(HELMET)}, with {r.choice(CAPE)}, "
        f"carrying {r.choice(SHIELD)} and {r.choice(WEAPON)}"
    )


def _store_path() -> Path:
    from core.sprites.sprite_manager import get_sprite_manager

    mgr = get_sprite_manager()
    base = Path(getattr(mgr, "_cache_dir", "sprites"))
    return base / "player_sprites.json"


def _load_all() -> Dict[str, Any]:
    path = _store_path()
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except Exception:
        return {}


def saved_player_sprite(player_token: str) -> Optional[Dict[str, str]]:
    if not player_token:
        return None
    rec = _load_all().get(player_token)
    return rec if isinstance(rec, dict) and rec.get("sprite_id") else None


def forget_player_sprite(player_token: str) -> None:
    """A dead player's next character gets a new generated knight."""
    if not player_token:
        return
    path = _store_path()
    data = _load_all()
    data[player_token] = {"regen": True}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        log.warning("player_sprite_forget_failed token=%s", player_token[:6])


def player_sprite_regen_pending(player_token: str) -> bool:
    if not player_token:
        return False
    rec = _load_all().get(player_token)
    return isinstance(rec, dict) and bool(rec.get("regen"))


def _save_player_sprite(player_token: str, sprite_id: str, description: str) -> None:
    path = _store_path()
    data = _load_all()
    data[player_token] = {"sprite_id": sprite_id, "description": description, "created": int(time.time())}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def apply_player_sprite(body_obj: Any, player_token: str) -> bool:
    """Put the player's saved generated sprite on their body, unless the model changed their look."""
    rec = saved_player_sprite(player_token)
    if not rec or not isinstance(body_obj, dict):
        return False
    from core.sprites import preview as sprite_preview

    if body_obj.get("sprite_id") == rec["sprite_id"]:
        return True
    current = str(body_obj.get("sprite_description") or "").strip()
    generated = str(rec.get("description") or "").strip()
    default_look = str(rec.get("default_description") or "").strip()
    if body_obj.get("sprite_id") and current and current not in (generated, default_look):
        return False  # the look changed in play; leave it to the model
    if sprite_preview.pick_paths_for({"sprite_id": rec["sprite_id"], "sprite_description": generated}) is None:
        return False
    body_obj["sprite_id"] = rec["sprite_id"]
    body_obj["sprite_description"] = generated
    return True


async def generate_player_sprite(player_token: str, default_description: str, style: str = "") -> Optional[Dict[str, Any]]:
    """Generate one random knight for this player and store it. Returns the record or None."""
    if not player_token or os.getenv("PYTEST_CURRENT_TEST"):
        return None
    existing = saved_player_sprite(player_token)
    if existing:
        return existing
    from core.sprites import preview as sprite_preview
    from core.sprites.sprite_manager import bind_sprite_style, get_sprite_manager, reset_sprite_style

    description = random_knight_description()
    mgr = get_sprite_manager()
    token = bind_sprite_style(style or "")
    started = time.monotonic()
    try:
        result = await asyncio.wait_for(mgr._call_imagine(description), timeout=GENERATE_TIMEOUT_SEC)
    except Exception as exc:
        log.warning("player_sprite_failed token=%s error=%s", player_token[:6], type(exc).__name__)
        return None
    finally:
        reset_sprite_style(token)
    image = getattr(result, "image", None)
    if image is None:
        log.warning("player_sprite_failed token=%s error=no_image", player_token[:6])
        return None
    sprite_id = sprite_preview._save_pick("player", description, image)
    _save_player_sprite(player_token, sprite_id, description)
    data = _load_all()
    data[player_token]["default_description"] = default_description or ""
    path = _store_path()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    cost = getattr(mgr, "_runware_cost", None)
    log.info(
        "player_sprite_generated token=%s sprite=%s seconds=%.1f cost_usd=%s",
        player_token[:6], sprite_id, time.monotonic() - started, cost,
    )
    return {"sprite_id": sprite_id, "description": description, "cost_usd": cost}
