"""Sprite previews for the level editor: generate on a click, let the designer keep one.

- Nothing here runs on its own. The editor asks for a preview only when the designer
  presses a button; reading sprites that already exist is free.
- New images are charged to their own daily budget (SPRITE_PREVIEW_DAILY_USD, default
  US$2.50), separate from the level assistant's. It resets at midnight Brasilia time and
  keeps a history of finished days, exactly like the assistant quota
  (/data/sprite_preview_quota.json and sprite_preview_quota_history.jsonl).
- A generated image is stored as a "pick" under <sprite cache>/picks/<sprite_id>.png
  (64 px), <sprite_id>_highres.png (256 px) and <sprite_id>.json (the description it was
  drawn for). The designer's choice is saved in the level as the object's "sprite_id".
  While the object's sprite_description still matches, players see that pick; once the
  narrator changes the description (e.g. the goblin dies) the usual sprite pipeline takes over.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from core.assistant.quota import DailyQuota, QuotaStatus, daily_limit_from_env, default_quota_path
from core.headless.paths import SPRITE_CACHE_DIR
from core.sprites.appearance_catalog import normalize_description

PREVIEW_DAILY_USD = 2.50
PREVIEW_QUOTA_FILE_NAME = "sprite_preview_quota.json"
# Charged per generated image. Grok Imagine and FLUX.2 bill per image; this default is on the
# high side so the cap holds. Override with SPRITE_PREVIEW_COST_USD.
DEFAULT_IMAGE_COST_USD = 0.07
PREVIEW_EXHAUSTED_MESSAGE = (
    "Sprite previews have used today's shared budget. It resets at midnight (Brasília time). "
    "Existing sprites still show, and the game draws new ones as usual."
)
MAX_DESCRIPTION_CHARS = 1024
MAX_CACHED_LOOKUPS = 200
_SPRITE_ID = re.compile(r"^pick_[0-9a-f]{16}$")
_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")


class PreviewBudgetExhausted(Exception):
    def __init__(self, status: QuotaStatus):
        super().__init__(PREVIEW_EXHAUSTED_MESSAGE)
        self.status = status


class PreviewNotFound(LookupError):
    """existing_only and no pick or cached sprite exists for this wording (HTTP 404)."""


class PreviewError(ValueError):
    """Bad input (HTTP 400)."""


class PreviewUnavailable(Exception):
    """The image provider failed or refused the wording (HTTP 502)."""


def image_cost_from_env() -> float:
    return daily_limit_from_env("SPRITE_PREVIEW_COST_USD", DEFAULT_IMAGE_COST_USD)


def make_preview_quota(path: str | Path | None = None, limit_usd: float | None = None, clock=None) -> DailyQuota:
    return DailyQuota(
        limit_usd=daily_limit_from_env("SPRITE_PREVIEW_DAILY_USD", PREVIEW_DAILY_USD) if limit_usd is None else limit_usd,
        path=path if path is not None else default_quota_path(PREVIEW_QUOTA_FILE_NAME, "SPRITE_PREVIEW_QUOTA_FILE"),
        prices={},
        clock=clock,
    )


_shared_quota: DailyQuota | None = None


def get_preview_quota() -> DailyQuota:
    global _shared_quota
    if _shared_quota is None:
        _shared_quota = make_preview_quota()
    return _shared_quota


# --- Picks ------------------------------------------------------------------------

def picks_dir() -> Path:
    return Path(os.getenv("SPRITE_PICKS_DIR", "").strip() or (SPRITE_CACHE_DIR / "picks"))


def is_sprite_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_SPRITE_ID.match(value))


def _pick_paths(sprite_id: str) -> tuple[Path, Path, Path]:
    d = picks_dir()
    return d / f"{sprite_id}.png", d / f"{sprite_id}_highres.png", d / f"{sprite_id}.json"


def pick_paths_for(obj: Any) -> Optional[tuple[Path, Path]]:
    """(64 px, 256 px) paths of the object's picked sprite, or None when it has no pick, the
    files are gone, or its sprite_description no longer matches what the pick was drawn for."""
    if not isinstance(obj, Mapping):
        return None
    sprite_id = obj.get("sprite_id")
    if not is_sprite_id(sprite_id):
        return None
    low, high, meta = _pick_paths(sprite_id)
    if not (low.is_file() and high.is_file() and meta.is_file()):
        return None
    try:
        drawn_for = json.loads(meta.read_text(encoding="utf-8")).get("description", "")
    except (OSError, ValueError):
        return None
    if normalize_description(str(drawn_for)) != normalize_description(str(obj.get("sprite_description", ""))):
        return None
    return low, high


def pinned_names(objects: Mapping[str, Any]) -> set[str]:
    return {name for name, obj in (objects or {}).items() if pick_paths_for(obj) is not None}


def _save_pick(object_name: str, description: str, img, fill_cell: bool = False) -> str:
    from core.sprites.sprite_manager import SpriteManager  # Pillow helpers live there

    sprite_id = "pick_" + secrets.token_hex(8)
    low, high, meta = _pick_paths(sprite_id)
    low.parent.mkdir(parents=True, exist_ok=True)
    processed = SpriteManager._process_image(img, fill_cell=fill_cell)
    for path, size in ((low, 64), (high, 256)):
        tmp = path.with_suffix(".tmp.png")
        SpriteManager._force_resize(processed.copy(), size).save(tmp, "PNG")
        os.replace(tmp, path)
    meta.write_text(
        json.dumps({"object_name": object_name, "description": description, "created": int(time.time())}),
        encoding="utf-8",
    )
    return sprite_id


# --- Lookups and generation ---------------------------------------------------------

def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _cached_paths(
    mgr, object_name: str, description: str, fill_cell: bool = False
) -> Optional[tuple[Path, Path]]:
    """Existing sprite for this exact wording (no judge call, no generation), or None."""
    if mgr is None or not description.strip():
        return None
    key = mgr._get_cache_key(object_name, description.strip(), fill_cell=fill_cell)
    hit = mgr._catalog.lookup(key, description.strip(), mgr._real_files)
    if hit is None or hit.future is not None:
        return None
    low, high = mgr._paths_for_key(hit.key)
    if low.is_file() and high.is_file():
        return low, high
    return None


def _check_input(object_name: str, description: str) -> str:
    if not _NAME.match(object_name or ""):
        raise PreviewError("Object names are letters, numbers and _ (max 64).")
    desc = (description or "").strip()
    if not desc:
        raise PreviewError("Write what the object looks like first (sprite_description).")
    if len(desc) > MAX_DESCRIPTION_CHARS:
        raise PreviewError(f"sprite_description is too long (max {MAX_DESCRIPTION_CHARS} characters).")
    return desc


@dataclass
class PreviewResult:
    sprite_id: str  # "" when the image is the shared cached sprite (no pick needed)
    image_b64: str  # 256 px PNG
    thumb_b64: str  # 64 px PNG
    source: str  # "pick", "cache" or "generated"
    budget: QuotaStatus

    def as_dict(self) -> dict[str, Any]:
        return {
            "sprite_id": self.sprite_id,
            "image_png_b64": self.image_b64,
            "thumb_png_b64": self.thumb_b64,
            "source": self.source,
            "budget": self.budget.as_dict(),
        }


async def preview_sprite(
    *,
    mgr,
    object_name: str,
    description: str,
    regenerate: bool,
    current_sprite_id: str = "",
    quota: DailyQuota,
    cost_usd: float | None = None,
    existing_only: bool = False,
    fill_cell: bool = False,
) -> PreviewResult:
    """Show the sprite for this description. Without `regenerate`, an existing pick or cached
    sprite is returned for free and a new image is drawn only when none exists. With
    `regenerate`, a new image is always drawn. New images are charged to `quota`."""
    desc = _check_input(object_name, description)
    # On purpose this never asks the appearance matcher: a builder fetching a sprite may want a
    # different picture for an object that merely sounds like one already drawn. Only the
    # object's own pick or the exact same wording is reused here.
    if not regenerate:
        pick = pick_paths_for({"sprite_id": current_sprite_id, "sprite_description": desc})
        if pick is not None:
            return PreviewResult(current_sprite_id, _b64(pick[1]), _b64(pick[0]), "pick", quota.status())
        cached = _cached_paths(mgr, object_name, desc, fill_cell=fill_cell)
        if cached is not None:
            return PreviewResult("", _b64(cached[1]), _b64(cached[0]), "cache", quota.status())
    if existing_only:
        # The editor's large view asks for the 256 px version of a sprite it already shows: never draw.
        raise PreviewNotFound("No full-size sprite exists for this look yet.")
    status = quota.status()
    if status.exhausted:
        raise PreviewBudgetExhausted(status)
    if mgr is None:
        raise PreviewUnavailable("Sprite generation is not configured on the server.")
    result = await mgr._call_imagine(desc, fill_cell=fill_cell)
    img = getattr(result, "image", result)
    if img is None:
        if getattr(result, "rejected", False):
            raise PreviewUnavailable("The image service refused this wording. Try describing it differently.")
        raise PreviewUnavailable("The image service did not return a picture. Try again in a moment.")
    status = quota.record_cost(image_cost_from_env() if cost_usd is None else cost_usd)
    sprite_id = _save_pick(object_name, desc, img, fill_cell=fill_cell)
    low, high, _ = _pick_paths(sprite_id)
    try:
        await mgr.register_sprite(object_name, desc, low, high, fill_cell=fill_cell)
    except Exception as e:  # sharing is a bonus; the designer still gets the pick
        print(f"[SpritePreview] could not share {object_name}'s pick: {e}")
    return PreviewResult(sprite_id, _b64(high), _b64(low), "generated", status)


def cached_thumbnails(mgr, objects: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Free lookup for the editor's grid and palette: name -> {"thumb_png_b64", "source"} for
    objects whose pick or exact cached sprite already exists. Never generates anything."""
    out: dict[str, dict[str, str]] = {}
    for name, obj in list((objects or {}).items())[:MAX_CACHED_LOOKUPS]:
        if not isinstance(obj, Mapping) or not _NAME.match(str(name)):
            continue
        pick = pick_paths_for(obj)
        if pick is not None:
            out[name] = {"thumb_png_b64": _b64(pick[0]), "source": "pick"}
            continue
        desc = str(obj.get("sprite_description", "") or "")
        if len(desc) > MAX_DESCRIPTION_CHARS:
            continue
        from core.sprites.sprite_manager import read_fill_cell
        cached = _cached_paths(mgr, str(name), desc, fill_cell=read_fill_cell(obj))
        if cached is not None:
            out[name] = {"thumb_png_b64": _b64(cached[0]), "source": "cache"}
    return out
