"""One-time crop-to-fill of cached sprite PNGs (crop-fill v1).

Sprites cached before this pass sit inset on a transparent backdrop, so the
nearly-black grid cell shows through as a gutter. This pass crops each PNG to
its opaque bounding box and scales it to fill the cell: no padding for full-frame
art, 6% padding (aspect preserved) otherwise. Objects with fill_cell are stretched
to the whole cell by the client, so the cache never depends on that flag. It never calls Imagine
and never applies the global magenta hard key. A marker file makes it
idempotent. File names, and therefore the description-hash keys, never change.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

from PIL import Image

from core.sprites.sprite_manager import SpriteManager, _log_event

MARKER_NAME = ".sprite_crop_fill_v1"
_LOW = 64
_HIGH = 256


def _atomic_save(img: Image.Image, dest: Path) -> None:
    # Not named *.tmp* or *.png, so the init sweep and the PNG globs never touch it.
    part = dest.with_name(f".crop_{dest.name}.part")
    try:
        img.save(part, format="PNG")
        os.replace(part, dest)
    finally:
        try:
            if part.exists():
                part.unlink()
        except Exception:
            pass


def _load_catalog_meta(cache_dir: Path) -> dict[str, tuple[str, str, str]]:
    """Map cache key -> (object_name, description, status). Missing or bad files are empty."""
    path = Path(cache_dir) / "sprite_catalog.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries") or {}
    if not isinstance(entries, dict):
        return {}
    meta: dict[str, tuple[str, str, str]] = {}
    for key, row in entries.items():
        if not isinstance(row, dict):
            continue
        name = row.get("object_name") if isinstance(row.get("object_name"), str) else ""
        desc = row.get("description") if isinstance(row.get("description"), str) else ""
        status = row.get("status") if isinstance(row.get("status"), str) else ""
        meta[str(key)] = (name, desc, status)
    return meta


def _key_from_filename(name: str) -> str:
    if name.endswith("_highres.png"):
        return name[: -len("_highres.png")]
    if name.endswith(".png"):
        return name[: -len(".png")]
    return name


def _refit_one(img: Image.Image, object_name: str = "", description: str = "") -> Image.Image:
    """Crop and scale an already-keyed cached sprite. Does not re-apply the hard key."""
    img = img.convert("RGBA")
    # Corners on a already-keyed sprite are usually transparent; this is a no-op then.
    img = SpriteManager._key_uniform_corner(img)
    img = SpriteManager._crop_to_fill(img, SpriteManager._is_full_frame(img))
    return SpriteManager._clean_edges(img)


def crop_fill_cache(cache_dir: Path, pause: float = 0.0) -> dict[str, int]:
    """Crop-to-fill every cached PNG in cache_dir. Returns counts; never raises.

    A generated pair (64 and 256) is refit at 256 and the 64 file is derived from it
    with the same nearest-neighbour resize as generation, when the old 64 file was such
    a derivative. Any other 64 file (for example a designer pick) is refit on its own.
    Fallback and rejected tiles are left unchanged.
    """
    counts = {"processed": 0, "changed": 0, "bad": 0, "skipped": 0}
    try:
        files = sorted(Path(cache_dir).glob("*.png"))
    except Exception:
        return counts

    meta = _load_catalog_meta(cache_dir)
    names = {f.name for f in files}
    done: set[str] = set()

    def load(path: Path) -> Optional[Image.Image]:
        try:
            with Image.open(path) as im:
                im.load()
                return im.convert("RGBA")
        except Exception:
            counts["bad"] += 1
            return None

    def skip_key(key: str) -> bool:
        status = meta.get(key, ("", "", ""))[2]
        return status in ("fallback", "rejected")

    def refit(img: Image.Image, key: str) -> Image.Image:
        name, desc, _status = meta.get(key, ("", "", ""))
        return _refit_one(img, object_name=name, description=desc)

    def finish(path: Path, old: Image.Image, new: Image.Image) -> None:
        counts["processed"] += 1
        if new.tobytes() == old.tobytes():
            return
        try:
            _atomic_save(new, path)
            counts["changed"] += 1
        except Exception:
            counts["bad"] += 1

    for high in files:
        if not high.name.endswith("_highres.png"):
            continue
        key = _key_from_filename(high.name)
        low_name = key + ".png"
        done.add(high.name)
        if skip_key(key):
            counts["skipped"] += 1
            if low_name in names:
                done.add(low_name)
            continue
        old_high = load(high)
        if old_high is None:
            continue
        new_high = refit(old_high, key)
        finish(high, old_high, new_high)
        if low_name in names:
            done.add(low_name)
            low = high.with_name(low_name)
            old_low = load(low)
            if old_low is not None:
                derived = (
                    old_high.size == (_HIGH, _HIGH)
                    and old_low.size == (_LOW, _LOW)
                    and SpriteManager._force_resize(old_high.copy(), _LOW).tobytes() == old_low.tobytes()
                )
                if derived:
                    new_low = SpriteManager._force_resize(new_high.copy(), _LOW)
                else:
                    new_low = refit(old_low, key)
                finish(low, old_low, new_low)
        if pause:
            time.sleep(pause)

    for f in files:  # lone files (orphans, odd names)
        if f.name in done:
            continue
        key = _key_from_filename(f.name)
        if skip_key(key):
            counts["skipped"] += 1
            continue
        old = load(f)
        if old is not None:
            finish(f, old, refit(old, key))
        if pause:
            time.sleep(pause)
    return counts


def run_crop_fill_once(cache_dir: Path, pause: float = 0.01) -> Optional[dict[str, int]]:
    """Run crop-to-fill once per cache dir. Returns None when the marker says it is done."""
    try:
        cache_dir = Path(cache_dir)
        marker = cache_dir / MARKER_NAME
        if marker.exists():
            return None
        cache_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        counts = crop_fill_cache(cache_dir, pause=pause)
        marker.write_text(
            f"processed={counts['processed']} changed={counts['changed']} "
            f"bad={counts['bad']} skipped={counts['skipped']}\n",
            encoding="utf-8",
        )
        print(
            f"[SpriteManager] sprite crop-fill v1: processed={counts['processed']} "
            f"changed={counts['changed']} bad={counts['bad']} skipped={counts['skipped']} "
            f"in {time.time() - started:.1f}s"
        )
        _log_event("sprite_crop_fill_v1", **counts)
        return counts
    except Exception as exc:  # never take the server down
        print(f"[SpriteManager] sprite crop-fill v1 failed: {exc!r}")
        return None


def start_crop_fill_in_background(cache_dir: Path) -> Optional[threading.Thread]:
    """Start the one-time pass on a daemon thread so startup and health checks never wait."""
    if os.getenv("SPRITE_REKEY_ON_STARTUP", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if (Path(cache_dir) / MARKER_NAME).exists():
        return None
    thread = threading.Thread(
        target=run_crop_fill_once, args=(Path(cache_dir),), name="sprite-crop-fill", daemon=True
    )
    thread.start()
    return thread
