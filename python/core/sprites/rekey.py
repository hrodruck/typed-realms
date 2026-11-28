"""One-time re-clean of cached sprite PNGs with the edge despill (magenta re-key v1).

Sprites cached before the edge cleanup keep a faint magenta fringe. This pass runs
only the edge/despill stage (never the global hard key again, which would eat purple
and pink) over every cached PNG, once per cache directory. A marker file makes it
idempotent. File names, and therefore the description-hash keys, never change.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

from PIL import Image

from core.sprites.sprite_manager import SpriteManager, _log_event

MARKER_NAME = ".magenta_rekey_v1"
_LOW = 64
_HIGH = 256


def _atomic_save(img: Image.Image, dest: Path) -> None:
    # Not named *.tmp* or *.png, so the init sweep and the PNG globs never touch it.
    part = dest.with_name(f".rekey_{dest.name}.part")
    try:
        img.save(part, format="PNG")
        os.replace(part, dest)
    finally:
        try:
            if part.exists():
                part.unlink()
        except Exception:
            pass


def _clean_one(img: Image.Image) -> Image.Image:
    return SpriteManager._clean_edges(img.convert("RGBA"))


def rekey_cache(cache_dir: Path, pause: float = 0.0) -> dict[str, int]:
    """Re-clean every cached PNG in cache_dir. Returns counts; never raises.

    A generated pair (64 and 256) is cleaned at 256 and the 64 file is derived from it
    with the same nearest-neighbour resize as generation, when the old 64 file was such
    a derivative. Any other 64 file (for example a designer pick) is cleaned on its own.
    """
    counts = {"processed": 0, "changed": 0, "bad": 0}
    try:
        files = sorted(Path(cache_dir).glob("*.png"))
    except Exception:
        return counts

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
        low_name = high.name[: -len("_highres.png")] + ".png"
        done.add(high.name)
        old_high = load(high)
        if old_high is None:
            continue
        new_high = _clean_one(old_high)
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
                    new_low = _clean_one(old_low)
                finish(low, old_low, new_low)
        if pause:
            time.sleep(pause)

    for f in files:  # lone files (orphans, odd names)
        if f.name in done:
            continue
        old = load(f)
        if old is not None:
            finish(f, old, _clean_one(old))
        if pause:
            time.sleep(pause)
    return counts


def run_magenta_rekey_once(cache_dir: Path, pause: float = 0.01) -> Optional[dict[str, int]]:
    """Run the re-key once per cache dir. Returns None when the marker says it is done."""
    try:
        cache_dir = Path(cache_dir)
        marker = cache_dir / MARKER_NAME
        if marker.exists():
            return None
        cache_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        counts = rekey_cache(cache_dir, pause=pause)
        marker.write_text(
            f"processed={counts['processed']} changed={counts['changed']} bad={counts['bad']}\n",
            encoding="utf-8",
        )
        print(
            f"[SpriteManager] magenta re-key v1: processed={counts['processed']} "
            f"changed={counts['changed']} bad={counts['bad']} in {time.time() - started:.1f}s"
        )
        _log_event("magenta_rekey_v1", **counts)
        return counts
    except Exception as exc:  # never take the server down
        print(f"[SpriteManager] magenta re-key v1 failed: {exc!r}")
        return None


def start_magenta_rekey_in_background(cache_dir: Path) -> Optional[threading.Thread]:
    """Start the one-time pass on a daemon thread so startup and health checks never wait."""
    if os.getenv("SPRITE_REKEY_ON_STARTUP", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if (Path(cache_dir) / MARKER_NAME).exists():
        return None
    thread = threading.Thread(
        target=run_magenta_rekey_once, args=(Path(cache_dir),), name="magenta-rekey", daemon=True
    )
    thread.start()
    return thread


def run_sprite_cache_jobs_once(cache_dir: Path) -> None:
    """Run pending one-time cache migrations in order (magenta re-key, then crop-to-fill)."""
    from core.sprites.crop_fill import run_crop_fill_once

    run_magenta_rekey_once(cache_dir)
    run_crop_fill_once(cache_dir)


def start_sprite_cache_jobs_in_background(cache_dir: Path) -> Optional[threading.Thread]:
    """Start pending cache migrations on one daemon thread so the two passes never overlap."""
    if os.getenv("SPRITE_REKEY_ON_STARTUP", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    from core.sprites.crop_fill import MARKER_NAME as CROP_MARKER

    cache_dir = Path(cache_dir)
    if (cache_dir / MARKER_NAME).exists() and (cache_dir / CROP_MARKER).exists():
        return None
    thread = threading.Thread(
        target=run_sprite_cache_jobs_once, args=(cache_dir,), name="sprite-cache-jobs", daemon=True
    )
    thread.start()
    return thread
