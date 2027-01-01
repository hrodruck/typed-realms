"""
SpriteManager — Python core ownership of all sprite/image asset generation.

Exact behavioral port of the legacy Godot SpriteProvider + GridTextureGenerator
requirements (description-hashed permanent cache, two sizes, magenta chroma key,
in-mem invalidation only, never delete old versions).

Image generation uses FLUX.2 dev on fal when FAL_API_KEY is set.
Otherwise Grok Imagine is used, and IMG_API_KEY plus IMG_API_URL are required.

Resilience (final phase):
- Retries with exponential backoff + jitter on transient/429/5xx.
- Simple rate limiter (min interval between paid Imagine calls, env-configurable).
- Cache hygiene: atomic tmp+replace writes, PNG header+size validation on read,
  orphan sweep (lone low/high) + .tmp cleanup on init, corrupt files treated as miss.
- Structured metrics + events via core.logging.metrics (imagine calls, fallbacks,
  rate limits, hygiene actions).
- Still produces a fallback tile on ultimate failure; never takes down a turn.
- HTTP 422 (provider guardrail) is remembered for that description and is not retried
  until the wording changes; other failures remain retryable on the next turn.
"""

from __future__ import annotations

import os
import uuid
import re
import shutil
import asyncio
import base64
import contextvars
import random
import time
from collections import deque
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

import colorsys
from PIL import Image, ImageDraw, ImageFilter

import httpx

from core.headless.paths import SPRITE_CACHE_DIR, ensure_sprite_cache_dir
from core.sprites.appearance_catalog import AppearanceCatalog, normalize_description
from core.sprites.appearance_match import AppearanceJudge, decide_match, judge_from_env

FAL_DEV_URL = "https://fal.run/fal-ai/flux-2"
FAL_MODEL = "fal-ai/flux-2"
RUNWARE_URL = "https://api.runware.ai/v1"
RUNWARE_DEFAULT_MODEL = "runware:400@2"  # FLUX.2 klein 9B
RUNWARE_STEPS = 4
GROK_IMAGE_MODEL = "grok-imagine-image-2.0"
_sprite_session: contextvars.ContextVar[str] = contextvars.ContextVar("sprite_log_session", default="")
# Scene art direction (level JSON "SpriteStyle"). Appended to the image prompt only.
# Never part of the cache key: a new style applies when the sprite is generated again.
_sprite_style: contextvars.ContextVar[str] = contextvars.ContextVar("sprite_scene_style", default="")


def bind_sprite_session(session_id: str) -> contextvars.Token:
    """Attribute sprite charges started on this call stack to one play session."""
    return _sprite_session.set(session_id or "")


def reset_sprite_session(token: contextvars.Token) -> None:
    _sprite_session.reset(token)


def bind_sprite_style(style: str) -> contextvars.Token:
    """Style characteristics for sprites generated on this call stack. Empty adds nothing."""
    return _sprite_style.set(str(style or "").strip())


def reset_sprite_style(token: contextvars.Token) -> None:
    _sprite_style.reset(token)


def sprite_style_from_level(level: Any) -> str:
    """Top-level SpriteStyle string from a level dict, or empty."""
    if not isinstance(level, dict):
        return ""
    value = level.get("SpriteStyle")
    return value.strip() if isinstance(value, str) else ""


def _bill_from_error(exc: httpx.HTTPStatusError) -> tuple[int, bool]:
    """Billable image count from a failed FAL response, when FAL reports one."""
    response = exc.response
    if response is None:
        return 0, False
    body = None
    try:
        body = response.json()
    except Exception:
        body = None
    from core.llm.usage import fal_image_count

    return fal_image_count(response.headers, body)


@dataclass(frozen=True)
class _Decision:
    key: str
    description: str
    future: Optional[asyncio.Future]


@dataclass(frozen=True)
class _ImagineResult:
    """Outcome of a single Imagine attempt (after in-call retries)."""
    image: Optional[Image.Image] = None
    rejected: bool = False  # HTTP 422 / provider guardrail: do not retry this wording

# Lazy import to avoid circulars / import cost at module load
try:
    from core.logging.metrics import get_metrics, log_structured, log_error
except Exception:  # pragma: no cover
    get_metrics = None  # type: ignore
    log_structured = None  # type: ignore
    log_error = None  # type: ignore

# Load .env so IMG_* keys are visible even under uv run / worktree launches
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass


class _RateLimiter:
    """Simple async rate limiter for the paid Imagine API.

    Enforces a minimum wall-time interval between acquisition (calls).
    Uses a per-limiter lock so concurrent callers serialize nicely.
    """

    def __init__(self, min_interval: float = 0.4):
        self.min_interval = max(0.0, float(min_interval))
        self._last: float = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._last + self.min_interval - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


def _inc_metric(name: str, value: int = 1) -> None:
    """Best-effort metric inc (safe if metrics module unavailable)."""
    try:
        if get_metrics is not None:
            get_metrics().inc(name, value)
    except Exception:
        pass


def _log_event(event: str, **fields: Any) -> None:
    """Best-effort structured event."""
    try:
        if log_structured is not None:
            log_structured(event, **fields)
        else:
            # Fallback to print so we still see something during early bootstrap
            print(f"[Sprite] {event} {fields}")
    except Exception:
        pass


def _read_description(obj: Any) -> str:
    if isinstance(obj, dict):
        return str(obj.get("sprite_description") or "")
    return str(getattr(obj, "sprite_description", "") or "")


def read_fill_cell(obj: Any) -> bool:
    """True when the object asks for a full-bleed tile (fill_cell)."""
    if isinstance(obj, dict):
        value = obj.get("fill_cell", False)
    else:
        value = getattr(obj, "fill_cell", False)
    return value is True or str(value).strip().lower() == "true"


def cache_key_is_fill(key: str) -> bool:
    """Fill-cell cache keys end with `_fill`; other keys stay unchanged."""
    return str(key).endswith("_fill")


def _write_description(obj: Any, description: str) -> None:
    if isinstance(obj, dict):
        obj["sprite_description"] = description
    else:
        setattr(obj, "sprite_description", description)


def _log_err(event: str, err: BaseException | str, **fields: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **fields)
        else:
            print(f"[Sprite][error] {event}: {err} {fields}")
    except Exception:
        pass


class SpriteManager:
    """
    Thread/async safe manager for sprite generation and serving.

    Public surface (used by render_adapter + API routes):
      - ensure(object_name, description, fill_cell=False)
      - get_bytes(object_name, description, size=64, fill_cell=False) -> PNG bytes or None
    """

    def __init__(self):
        # Accept both our preferred names and the legacy Godot names for convenience
        self.img_api_url = os.getenv("IMG_API_URL") or os.getenv("IMG_URL", "")
        self.img_api_key = os.getenv("IMG_API_KEY") or os.getenv("IMG_API_KEY", "")
        self._runware_cost: Optional[float] = None
        self.fal_api_key = os.getenv("FAL_API_KEY", "").strip()
        self.runware_api_key = os.getenv("RUNWARE_API_KEY", "").strip()
        self.runware_model = os.getenv("RUNWARE_MODEL", "").strip() or RUNWARE_DEFAULT_MODEL

        if not self.runware_api_key and not self.fal_api_key and not self.img_api_key:
            raise ValueError(
                "IMG_API_KEY is required for sprite generation unless FAL_API_KEY is set.\n"
                "FAL_API_KEY uses FLUX.2 dev. Otherwise Grok Imagine uses IMG_API_KEY and IMG_API_URL.\n"
                "Set the key in your python/.env (see .env.example)."
            )

        ensure_sprite_cache_dir()
        self._cache_dir: Path = SPRITE_CACHE_DIR

        # ------------------------------------------------------------------
        # Resilience config (final phase) — conservative defaults for paid API
        # ------------------------------------------------------------------
        self.max_retries: int = int(os.getenv("IMG_MAX_RETRIES", "3"))
        self.retry_base: float = float(os.getenv("IMG_RETRY_BASE", "0.75"))
        self.rate_min_interval: float = float(os.getenv("IMG_RATE_LIMIT_INTERVAL", "0.4"))

        self._rate_limiter = _RateLimiter(self.rate_min_interval)

        model, url = self._active_image_backend()
        print(
            f"[SpriteManager] {model} enabled | URL: {url} | "
            f"retries={self.max_retries} rate_interval={self.rate_min_interval}s"
        )

        # Per-key locks so concurrent requests for the same (new) sprite don't thundering-herd
        self._locks: dict[str, asyncio.Lock] = {}

        # Light in-process cache of the *current* description for an object name (for fast-path short-circuit)
        self._current_desc: dict[str, str] = {}

        # Shared async client for real generations (created lazily)
        self._http: Optional[httpx.AsyncClient] = None

        # Run cache hygiene sweep (orphans, tmps) once at construction
        self._sweep_partial_artifacts()

        self._catalog = AppearanceCatalog(self._cache_dir)
        self._refresh_fallback_art()
        self._judge: Optional[AppearanceJudge] = judge_from_env()
        self._match_min = float(os.getenv("SPRITE_MATCH_MIN_NOUL", "0.85"))
        self._match_margin = float(os.getenv("SPRITE_MATCH_MARGIN", "0.15"))
        if self._judge is not None:
            print(
                f"[SpriteManager] appearance matching: on | min={self._match_min} "
                f"margin={self._match_margin}"
            )
        else:
            print("[SpriteManager] appearance matching: off (TYPESAFE_API_KEY missing)")

    def _active_image_backend(self) -> tuple[str, str]:
        """Model id and endpoint actually used for sprite generation."""
        if self.runware_api_key:
            return self.runware_model, RUNWARE_URL
        if self.fal_api_key:
            return "fal-ai/flux-2", FAL_DEV_URL
        return "grok-imagine-image-2.0", self.img_api_url or "(default)"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def ensure(self, object_name: str, description: str, fill_cell: bool = False) -> None:
        """Fire-and-forget ensure. Safe to call from sync context (e.g. background task)."""
        if not description or not description.strip():
            return
        key = self._get_cache_key(object_name, description, fill_cell=fill_cell)
        entry = self._catalog.entries.get(key)
        if self._real_files(key) and (entry is None or entry.status in ("ready", "rejected")):
            self._current_desc[object_name] = description
            _inc_metric("sprite_cache_hits_total", 1)
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.create_task(self._ensure_async(object_name, description, fill_cell=fill_cell))

    async def _ensure_async(self, object_name: str, description: str, fill_cell: bool = False) -> None:
        try:
            await self.get_bytes(object_name, description, size=64, fill_cell=fill_cell)
        except Exception as e:
            _log_err("sprite_ensure_failed", e, object=object_name)

    async def adopt_cached_descriptions(self, objects: dict) -> None:
        """Point each object at the description of the sprite it will actually show.

        Awaits Jev when the exact cache misses, and starts Imagine only after
        that answer. Does not wait for Imagine: the sentence is known first,
        and the PNG arrives on the later byte request.
        """

        async def one(name: str, obj: Any) -> None:
            desc = _read_description(obj)
            if not desc.strip():
                return
            fill_cell = read_fill_cell(obj)
            try:
                decision = await self._decide(name, desc, fill_cell=fill_cell)
            except Exception as e:
                _log_err("sprite_adopt_failed", e, object=name)
                return
            if decision.description != desc:
                _write_description(obj, decision.description)

        await asyncio.gather(*(one(name, obj) for name, obj in objects.items()))

    async def get_bytes(
        self,
        object_name: str,
        description: str,
        size: int = 64,
        fill_cell: bool = False,
    ) -> Optional[bytes]:
        """Return the PNG bytes for the given size (64 or 256). Triggers generation if missing."""
        if not description or not description.strip():
            return None

        try:
            decision = await self._decide(object_name, description, fill_cell=fill_cell)
        except Exception as e:
            _log_err("sprite_resolve_failed", e, object=object_name)
            return None

        if decision.future is not None:
            await decision.future
        # A match against a generation that then failed must not serve the placeholder.
        exact_key = self._get_cache_key(object_name, description, fill_cell=fill_cell)
        if decision.key != exact_key:
            matched = self._catalog.entries.get(decision.key)
            if matched is None or matched.status not in ("ready", "rejected"):
                decision = await self._decide(object_name, description, fill_cell=fill_cell)
                if decision.future is not None:
                    await decision.future

        _low, _high = self._paths_for_key(decision.key)
        target_path = _low if size <= 64 else _high
        if target_path.exists() and self._is_valid_png(target_path):
            self._current_desc[object_name] = decision.description
            return target_path.read_bytes()
        return None

    async def register_sprite(
        self,
        object_name: str,
        description: str,
        low: Path,
        high: Path,
        fill_cell: bool = False,
    ) -> bool:
        """Add an image drawn elsewhere (an editor pick) to the shared cache, so other objects
        reuse it by exact wording or appearance matching. The pick's own object keeps showing
        its pick (picks are checked first). An existing sprite for this wording is kept."""
        description = description.strip()
        key = self._get_cache_key(object_name, description, fill_cell=fill_cell)
        async with self._catalog._lock:
            entry = self._catalog.entries.get(key)
            if entry is not None and entry.status in ("ready", "pending"):
                return False
            if entry is None and self._real_files(key):  # drawn before the catalog existed
                return False
            dest_low, dest_high = self._paths_for_key(key)
            for src, dest in ((low, dest_low), (high, dest_high)):
                tmp = dest.with_suffix(".tmp.png")
                shutil.copyfile(src, tmp)
                os.replace(tmp, dest)
            self._catalog.add_ready(key, description, object_name)
            return True

    async def _decide(self, object_name: str, description: str, fill_cell: bool = False) -> _Decision:
        """Pick the cache key to show. Jev runs before any new Imagine call."""
        description = description.strip()
        exact_key = self._get_cache_key(object_name, description, fill_cell=fill_cell)
        judged_keys: set[str] = set()
        scores: dict[str, float] = {}
        judge_failed = False
        want_fill = bool(fill_cell)

        while True:
            async with self._catalog._lock:
                found = self._hit(exact_key, description)
                if found is not None:
                    return found

                candidates = {
                    key: text
                    for key, text in self._catalog.candidates(self._real_files).items()
                    if cache_key_is_fill(key) == want_fill
                }
                candidates.pop(exact_key, None)
                unseen = [k for k in candidates if k not in judged_keys]
                if unseen and self._judge is not None and not judge_failed:
                    to_judge = candidates
                    start = None
                else:
                    to_judge = None
                    found, start = self._claim(exact_key, description, object_name, fill_cell=fill_cell)
                    if found is not None:
                        return found

            if start is not None:
                return self._begin_generation(*start)

            assert to_judge is not None
            try:
                scores = await self._judge.same_appearance(description, to_judge)  # type: ignore[union-attr]
            except Exception as e:
                _log_err("sprite_semantic_error", e, object=object_name)
                _inc_metric("sprite_semantic_errors_total", 1)
                scores = {}
                judge_failed = True
            judged_keys.update(to_judge)

            async with self._catalog._lock:
                found = self._hit(exact_key, description)
                if found is not None:
                    return found

                fresh = {
                    key: text
                    for key, text in self._catalog.candidates(self._real_files).items()
                    if cache_key_is_fill(key) == want_fill
                }
                fresh.pop(exact_key, None)
                if any(k not in judged_keys for k in fresh) and not judge_failed:
                    continue

                winner, outcome = decide_match(scores, self._match_min, self._match_margin)
                entry = self._catalog.entries.get(winner) if winner else None
                if winner and entry is not None and entry.status != "fallback":
                    self._catalog.add_alias(exact_key, winner)
                    ranked = sorted(scores.values(), reverse=True)
                    second = ranked[1] if len(ranked) > 1 else 0.0
                    _log_event(
                        "sprite_semantic_hit",
                        key=winner,
                        noul=scores.get(winner),
                        runner_up=second,
                        object=object_name,
                    )
                    _inc_metric("sprite_semantic_hits_total", 1)
                    _inc_metric("sprite_cache_hits_total", 1)
                    fut = self._catalog.futures.get(winner) if entry.status == "pending" else None
                    return _Decision(winner, entry.description, fut)

                if outcome == "ambiguous":
                    _log_event("sprite_semantic_ambiguous", object=object_name)
                    _inc_metric("sprite_semantic_ambiguous_total", 1)
                elif to_judge:
                    _log_event("sprite_semantic_miss", object=object_name)
                    _inc_metric("sprite_semantic_misses_total", 1)

                found, start = self._claim(exact_key, description, object_name, fill_cell=fill_cell)
                if found is not None:
                    return found

            if start is not None:
                return self._begin_generation(*start)

    def _hit(self, exact_key: str, description: str) -> Optional[_Decision]:
        """Catalog lock must be held."""
        hit = self._catalog.lookup(exact_key, description, self._real_files)
        if hit is None:
            return None
        if hit.future is None:
            _inc_metric("sprite_cache_hits_total", 1)
        return _Decision(hit.key, hit.description, hit.future)

    def _claim(
        self,
        exact_key: str,
        description: str,
        object_name: str,
        fill_cell: bool = False,
    ) -> tuple[Optional[_Decision], Optional[tuple]]:
        """Take an in-flight row, or reserve a new Imagine call. Lock must be held."""
        entry = self._catalog.entries.get(exact_key)
        if entry is not None and entry.status == "pending":
            fut = self._catalog.futures.get(exact_key)
            if fut is not None:
                return _Decision(exact_key, entry.description, fut), None
        if entry is not None and entry.status in ("ready", "rejected") and self._real_files(exact_key):
            _inc_metric("sprite_cache_hits_total", 1)
            return _Decision(exact_key, entry.description, None), None
        fut = self._catalog.reserve(exact_key, description, object_name)
        _inc_metric("sprite_cache_misses_total", 1)
        return None, (exact_key, description, object_name, fut, bool(fill_cell))

    def _begin_generation(
        self,
        key: str,
        description: str,
        object_name: str,
        fut: asyncio.Future,
        fill_cell: bool = False,
    ) -> _Decision:
        # Capture style now. The image is drawn later, and the cache key stays the description.
        asyncio.create_task(
            self._finish_generation(
                object_name, description, key, _sprite_style.get(), fill_cell=fill_cell
            )
        )
        return _Decision(key, description, fut)

    def _real_files(self, key: str) -> bool:
        low, high = self._paths_for_key(key)
        return self._is_valid_png(low) and self._is_valid_png(high)

    # ------------------------------------------------------------------
    # Cache key logic — exact port of legacy _normalize_for_hash + _get_cache_key
    # (Godot hash() is not stable across runs; we use a deterministic 32-bit value)
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_for_hash(s: str) -> str:
        return normalize_description(s)

    def _get_cache_key(self, object_name: str, description: str, fill_cell: bool = False) -> str:
        norm = self._normalize_for_hash(description)
        # Stable deterministic "hash" (same input always same key within this manager)
        import hashlib
        digest = hashlib.md5(norm.encode("utf-8")).digest()[:4]
        desc_hash = int.from_bytes(digest, "little")
        key = f"{object_name}_{desc_hash}"
        # fill_cell tiles use a distinct suffix so they regenerate without colliding
        # with previously cached isolated sprites. fill_cell=False keys stay unchanged.
        if fill_cell:
            key = f"{key}_fill"
        return key

    def _paths_for_key(self, key: str) -> tuple[Path, Path]:
        low = self._cache_dir / f"{key}.png"
        high = self._cache_dir / f"{key}_highres.png"
        return low, high

    def _files_exist(self, key: str) -> bool:
        low, high = self._paths_for_key(key)
        return low.exists() and high.exists()

    # ------------------------------------------------------------------
    # Cache hygiene (final phase) — atomicity, integrity, orphan cleanup
    # ------------------------------------------------------------------

    def _sweep_partial_artifacts(self) -> None:
        """Best-effort cleanup of .tmp files and orphan (low-only or high-only) pairs.

        Called on init. Never raises.
        """
        try:
            removed_tmp = 0
            for p in list(self._cache_dir.glob("*.tmp*")):
                try:
                    p.unlink()
                    removed_tmp += 1
                except Exception:
                    pass

            # Find keys that have only low or only high (based on actual files)
            low_keys: set[str] = set()
            high_keys: set[str] = set()
            for f in self._cache_dir.glob("*.png"):
                name = f.name
                if name.endswith("_highres.png"):
                    k = name[: -len("_highres.png")]
                    high_keys.add(k)
                elif name.endswith(".png"):
                    k = name[: -len(".png")]
                    low_keys.add(k)

            orphan_keys = (low_keys ^ high_keys)  # symmetric difference
            removed_orphans = 0
            for k in orphan_keys:
                for cand in (self._cache_dir / f"{k}.png", self._cache_dir / f"{k}_highres.png"):
                    try:
                        if cand.exists():
                            cand.unlink()
                            removed_orphans += 1
                    except Exception:
                        pass

            if removed_tmp or removed_orphans:
                _log_event("cache_hygiene_sweep", tmps_removed=removed_tmp, orphans_removed=removed_orphans)
                _inc_metric("sprite_cache_hygiene_cleanups", 1)
        except Exception:
            pass

    @staticmethod
    def _is_valid_png(path: Path) -> bool:
        """Cheap header + size check. Treat anything suspicious as invalid (will regen)."""
        try:
            if not path.exists():
                return False
            sz = path.stat().st_size
            if sz < 80:  # tiny files are never valid sprites
                return False
            with open(path, "rb") as f:
                sig = f.read(8)
            return sig == b"\x89PNG\r\n\x1a\n"
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------------

    async def _finish_generation(
        self,
        object_name: str,
        description: str,
        key: str,
        style: str = "",
        fill_cell: bool = False,
    ) -> None:
        token = _sprite_style.set(style or "")
        try:
            try:
                status = await self._generate(object_name, description, key, fill_cell=fill_cell)
            except Exception as e:
                _log_err("sprite_generate_exception", e, object=object_name, key=key)
                status = "failed"
            async with self._catalog._lock:
                self._catalog.complete(key, status)  # type: ignore[arg-type]
        finally:
            _sprite_style.reset(token)

    async def _generate(
        self, object_name: str, description: str, key: str, fill_cell: bool = False
    ) -> str:
        low_path, high_path = self._paths_for_key(key)
        low_tmp = low_path.with_suffix(".tmp.png")
        high_tmp = high_path.with_suffix(".tmp.png")

        try:
            rejected = False
            if self._catalog.is_rejected(description, fill_cell=fill_cell):
                # Wording already refused by a provider guardrail. Do not call Imagine.
                img = None
                rejected = True
                _log_event("sprite_guardrail_cached", object=object_name, key=key)
            else:
                result = await self._call_imagine(description, fill_cell=fill_cell)
                # Tests may stub this with a raw Image or None.
                if isinstance(result, Image.Image):
                    img, rejected = result, False
                elif result is None:
                    img, rejected = None, False
                else:
                    img, rejected = result.image, result.rejected

            used_fallback = img is None

            if img is None:
                # Real generation failed. A colorful '?' keeps the turn unblocked.
                img = self._make_minimal_fallback_tile(description)
                _inc_metric("sprite_fallbacks_total", 1)
                _log_event(
                    "sprite_fallback_used",
                    object=object_name,
                    key=key,
                    rejected=rejected,
                )

            if used_fallback:
                # Already transparent; skip magenta chroma-key (it can punch holes
                # in colorful pixels) and use Lanczos so the mark stays readable at 64.
                low_img = img.resize((64, 64), Image.Resampling.LANCZOS).convert("RGBA")
                if img.size != (256, 256):
                    high_img = img.resize((256, 256), Image.Resampling.LANCZOS).convert("RGBA")
                else:
                    high_img = img.convert("RGBA")
            else:
                img = self._process_image(
                    img,
                    object_name=object_name,
                    description=description,
                    fill_cell=fill_cell,
                )
                low_img = self._force_resize(img.copy(), 64)
                high_img = self._force_resize(img.copy(), 256)

            # Atomic writes: write to .tmp then replace. Prevents partial PNGs on crash / OOM.
            low_img.save(low_tmp, "PNG")
            high_img.save(high_tmp, "PNG")
            os.replace(low_tmp, low_path)
            os.replace(high_tmp, high_path)

            # Post-write hygiene verification
            if not (self._is_valid_png(low_path) and self._is_valid_png(high_path)):
                # Extremely rare — clean up so next caller will retry
                for p in (low_path, high_path, low_tmp, high_tmp):
                    try:
                        p.unlink()
                    except Exception:
                        pass
                _inc_metric("sprite_write_verification_failed", 1)
                return "failed"

            _inc_metric("sprite_cache_writes_total", 1)
            if used_fallback and rejected:
                return "rejected"
            return "fallback" if used_fallback else "ready"
        except Exception as e:
            # Cleanup any leftover tmps; never let a sprite failure take down a turn
            for t in (low_tmp, high_tmp):
                try:
                    t.unlink(missing_ok=True)  # type: ignore[attr-defined]
                except Exception:
                    try:
                        if t.exists():
                            t.unlink()
                    except Exception:
                        pass
            _log_err("sprite_generate_exception", e, object=object_name, key=key)
            return "failed"

    def _make_minimal_fallback_tile(self, description: str) -> Image.Image:
        """Colorful question mark on a transparent background.

        Used only when real generation fails at runtime. The description is
        accepted for call-site compatibility; the mark itself is shared.
        """
        return _colorful_question_mark(256)

    def _refresh_fallback_art(self) -> None:
        """Rewrite cached fallback/rejected tiles so art tweaks show up without a new Imagine call."""
        try:
            keys = [
                key
                for key, entry in self._catalog.entries.items()
                if entry.status in ("fallback", "rejected")
            ]
            if not keys:
                return
            img = _colorful_question_mark(256)
            low_img = img.resize((64, 64), Image.Resampling.LANCZOS).convert("RGBA")
            high_img = img.convert("RGBA")
            for key in keys:
                low_path, high_path = self._paths_for_key(key)
                low_tmp = low_path.with_suffix(".tmp.png")
                high_tmp = high_path.with_suffix(".tmp.png")
                try:
                    low_img.save(low_tmp, "PNG")
                    high_img.save(high_tmp, "PNG")
                    os.replace(low_tmp, low_path)
                    os.replace(high_tmp, high_path)
                except Exception:
                    for tmp in (low_tmp, high_tmp):
                        try:
                            tmp.unlink(missing_ok=True)
                        except Exception:
                            pass
        except Exception:
            pass

    async def _call_imagine(self, description: str, fill_cell: bool = False) -> _ImagineResult:
        """Real Grok Imagine call with rate limiting + retries (final phase).

        Returns an _ImagineResult. Retries of transient errors are transparent
        to callers; ultimate failure still produces a fallback tile in _generate.
        A 422 (provider guardrail) sets rejected=True so the wording is not retried.
        """
        if not self.runware_api_key and not self.fal_api_key and (not self.img_api_key or not self.img_api_url):
            return _ImagineResult()

        clean = description.strip()
        style = _sprite_style.get().strip()
        # Style is prompt-only. _get_cache_key hashes the description, never this clause.
        style_clause = f" Scene style: {style}." if style else ""
        if fill_cell:
            prompt = (
                "Seamless top-down 2D game background texture tile filling 100% of the square frame uniformly from edge to edge, "
                "with no centered object or patch, no border, no margin, no visible sides, and no perspective. "
                "Show only the single described material in its true color with broad, understated, low-contrast surface texture "
                "and uniform, even, shadowless lighting across the entire frame so adjacent tiles blend invisibly and foreground characters and items stand out clearly on top. "
                "Avoid tiny high-contrast repeating clutter, harsh dark lines, or unrequested elements. "
                "Soft painterly fantasy game art, clean and calm when tiled and downscaled to 64x64. "
                "Mild, family-friendly depiction. "
                f'Core concept is: "{clean}"'
                f"{style_clause}"
            )
        else:
            prompt = (
                "Generate a single isolated game sprite of the concept, perfectly centered. "
                "The main object must be LARGE, BOLD, and fill the entire frame, perfectly centered, "
                "with no outer borders, no empty padding, and no background elements outside the object. "
                "Crisp fantasy illustration style, sharp lines. "
                "**Use a perfectly uniform solid background in color #FF00FF, with ZERO variation, noise, gradients or anti-aliasing on the background.** "
                "Solid magenta background only. No shadows, no gradients, no checkered background. "
                "A single object is seen from a three-quarter top-down view. "
                "If the concept is terrain (a floor, wall, water, grass and the like), instead draw it as a flat, straight-overhead square texture that covers every pixel edge to edge, with no perspective, no visible sides, no border and no magenta at all, so it tiles seamlessly. "
                "Any other object is drawn alone, with no floor, ground, base, walls or scenery around or under it. "
                "Few details, straightforward depiction of the concept. "
                "Mild, family-friendly depiction. "
                "Explicitly designed to look clean and readable when downscaled to 64×64. "
                "The portrayed object should be very visible, taking up the entire frame. "
                "There should be NO TEXT in the generated image. "
                f'Core concept is: "{clean}"'
                f"{style_clause}"
            )

        async def _do_post() -> tuple[Image.Image, int, bool]:
            await self._rate_limiter.acquire()
            _inc_metric("sprite_imagine_api_calls_total", 1)

            if self._http is None:
                # More granular timeouts: connect quick, overall generous for image gen
                self._http = httpx.AsyncClient(
                    timeout=httpx.Timeout(60.0, connect=10.0, read=50.0, write=30.0)
                )

            if self.runware_api_key:
                _log_event("sprite_api_call", model=self.runware_model, prompt_len=len(prompt))
                return await self._post_runware(prompt)
            if self.fal_api_key:
                _log_event("sprite_api_call", model=FAL_MODEL, prompt_len=len(prompt))
                return await self._post_fal(prompt)
            _log_event("sprite_api_call", model=GROK_IMAGE_MODEL, prompt_len=len(prompt))
            return await self._post_grok(prompt), 0, False

        # Retry loop with backoff + 429 special handling. Only retry transients.
        def _ledger(
            error: str | None = None,
            *,
            images: int = 0,
            reported: bool = False,
        ) -> None:
            try:
                from core.logging.llm_interactions import record_paid_call

                if self.runware_api_key:
                    record_paid_call(
                        source="sprite_runware",
                        model=self.runware_model,
                        provider="runware",
                        session_id=_sprite_session.get() or None,
                        error=error,
                        cost_usd=self._runware_cost if images else (0.0 if not error else None),
                        cost_status="priced" if images and self._runware_cost is not None else ("not_billed" if not images and not error else "unpriced"),
                        images=images,
                    )
                    return
                if self.fal_api_key:
                    from core.llm.usage import image_charge

                    amount, status, note = image_charge(FAL_MODEL, images, reported=reported)
                    record_paid_call(
                        source="sprite_fal",
                        model=FAL_MODEL,
                        provider="fal",
                        session_id=_sprite_session.get() or None,
                        error=error,
                        cost_usd=amount,
                        cost_status=status,
                        images=images,
                        note=note,
                    )
                    return
                record_paid_call(
                    source="sprite_imagine",
                    model=GROK_IMAGE_MODEL,
                    error=error,
                    note="Grok Imagine is unpriced; it is not in use",
                )
            except Exception:
                return

        last_err: Exception | None = None
        for attempt in range(1, max(1, self.max_retries) + 1):
            try:
                img, images, reported = await _do_post()
                if attempt > 1:
                    _inc_metric("sprite_retries_succeeded_total", 1)
                _ledger(images=images, reported=reported)
                return _ImagineResult(image=img)
            except httpx.HTTPStatusError as e:
                last_err = e
                status = e.response.status_code if e.response is not None else 0
                _inc_metric(f"sprite_imagine_status_{status}", 1)

                if status == 429:
                    _inc_metric("sprite_rate_limited_total", 1)
                    _log_event("sprite_rate_limited", attempt=attempt, status=429)

                retryable = status == 429 or status >= 500
                images, reported = _bill_from_error(e)
                _ledger(error=f"HTTP {status}", images=images, reported=reported)
                if retryable and attempt < self.max_retries:
                    delay = self.retry_base * (2 ** (attempt - 1))
                    # Honor Retry-After when present (common on 429)
                    if status == 429 and e.response is not None:
                        ra = e.response.headers.get("Retry-After") or e.response.headers.get("retry-after")
                        if ra:
                            try:
                                delay = max(delay, float(ra))
                            except Exception:
                                pass
                    await asyncio.sleep(delay + random.uniform(0.0, 0.25))
                    _inc_metric("sprite_retries_total", 1)
                    _log_event("sprite_retry", attempt=attempt, status=status, delay=delay)
                    continue
                # Non-retryable (e.g. 400 bad prompt, 401 auth, 422 guardrail) or last attempt
                _log_err(
                    "sprite_imagine_http_error", e, attempt=attempt, status=status,
                    body=(e.response.text[:300] if e.response is not None else ""),
                )
                return _ImagineResult(rejected=(status == 422))

            except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.WriteError) as e:
                last_err = e
                _ledger(error=type(e).__name__)
                if attempt < self.max_retries:
                    delay = self.retry_base * (2 ** (attempt - 1))
                    await asyncio.sleep(delay + random.uniform(0.0, 0.25))
                    _inc_metric("sprite_retries_total", 1)
                    _log_event("sprite_retry", attempt=attempt, error_type=type(e).__name__)
                    continue
                _log_err("sprite_imagine_transient_final", e, attempt=attempt)
                return _ImagineResult()

            except Exception as e:
                last_err = e
                _ledger(error=type(e).__name__)
                _log_err("sprite_imagine_unexpected", e, attempt=attempt)
                return _ImagineResult()

        # Exhausted retries
        if last_err:
            _log_err("sprite_imagine_exhausted", last_err, attempts=self.max_retries)
        return _ImagineResult()

    async def _post_grok(self, prompt: str) -> Image.Image:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.img_api_key}",
        }
        body = {
            "model": "grok-imagine-image-2.0",
            "prompt": prompt,
            "response_format": "b64_json",
            "n": 1,
        }
        resp = await self._http.post(self.img_api_url, json=body, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        raw = BytesIO(base64.b64decode(data["data"][0]["b64_json"]))
        return Image.open(raw).convert("RGBA")

    async def _post_runware(self, prompt: str) -> tuple[Image.Image, int, bool]:
        """One image from Runware (FLUX.2 klein 9B by default), content filter off."""
        self._runware_cost = None
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.runware_api_key}",
        }
        task = {
            "taskType": "imageInference",
            "taskUUID": str(uuid.uuid4()),
            "model": self.runware_model,
            "positivePrompt": prompt,
            "width": 512,
            "height": 512,
            "steps": RUNWARE_STEPS,
            "numberResults": 1,
            "outputType": "base64Data",
            "outputFormat": "PNG",
            "includeCost": True,
            "safety": {"checkContent": False},
        }
        resp = await self._http.post(RUNWARE_URL, json=[task], headers=headers)
        resp.raise_for_status()
        payload = resp.json() or {}
        data = payload.get("data") or []
        if not data or not isinstance(data[0], dict):
            errors = payload.get("errors") or payload
            raise RuntimeError(f"runware response missing image: {str(errors)[:200]}")
        item = data[0]
        cost = item.get("cost")
        self._runware_cost = float(cost) if isinstance(cost, (int, float)) else None
        b64 = item.get("imageBase64Data")
        if b64:
            return Image.open(BytesIO(base64.b64decode(b64))).convert("RGBA"), 1, self._runware_cost is not None
        url = str(item.get("imageURL") or "")
        if url.startswith("http"):
            img_resp = await self._http.get(url)
            img_resp.raise_for_status()
            return Image.open(BytesIO(img_resp.content)).convert("RGBA"), 1, self._runware_cost is not None
        raise RuntimeError("runware response has no image")

    async def _post_fal(self, prompt: str) -> tuple[Image.Image, int, bool]:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Key {self.fal_api_key}",
        }
        body = {
            "prompt": prompt,
            "image_size": {"width": 512, "height": 512},
            "num_inference_steps": 28,
            "guidance_scale": 2.5,
            "num_images": 1,
            "output_format": "png",
            "sync_mode": True,
        }
        resp = await self._http.post(FAL_DEV_URL, json=body, headers=headers)
        resp.raise_for_status()
        payload = resp.json() or {}
        from core.llm.usage import fal_image_count

        images_n, reported = fal_image_count(resp.headers, payload)
        images = payload.get("images") or []
        if not images or not isinstance(images[0], dict):
            raise RuntimeError("fal response missing images")
        url = str(images[0].get("url") or "")
        if url.startswith("data:"):
            raw = BytesIO(base64.b64decode(url.split(",", 1)[1]))
            return Image.open(raw).convert("RGBA"), images_n, reported
        if url.startswith("http"):
            img_resp = await self._http.get(url)
            img_resp.raise_for_status()
            return Image.open(BytesIO(img_resp.content)).convert("RGBA"), images_n, reported
        raise RuntimeError("fal response has no image")

    # ------------------------------------------------------------------
    # Post-processing (identical intent to legacy _make_background_transparent + _force_resize)
    # ------------------------------------------------------------------

    @staticmethod
    def _smooth_resize(img: Image.Image, size: tuple[int, int]) -> Image.Image:
        """Lanczos resize with premultiplied alpha, so hidden colors don't bleed into edges."""
        img = img.convert("RGBA")
        if img.size == size:
            return img.copy()
        return img.convert("RGBa").resize(size, Image.Resampling.LANCZOS).convert("RGBA")

    @staticmethod
    def _force_resize(img: Image.Image, target: int) -> Image.Image:
        if img.width != target or img.height != target:
            return SpriteManager._smooth_resize(img, (target, target))
        if img.mode != "RGBA":
            img = img.convert("RGBA")
        return img

    # After chroma-key, scale opaque content to fill the cell. 6% is in the 4-8% range.
    # Objects marked fill_cell in the level are stretched to the whole cell by the client
    # (crop to the opaque area, ignore aspect), so the cached PNG does not depend on it.
    PROP_FILL_PAD = 0.06

    @staticmethod
    def _is_full_frame(img: Optional[Image.Image]) -> bool:
        """True when the opaque art already spans at least 90% of the frame both ways.

        Such art (a floor or wall drawn edge to edge) is scaled to the full cell with no
        padding; anything smaller keeps 6% padding and its aspect ratio.
        """
        if img is None:
            return False
        bbox = SpriteManager._opaque_bbox(img)
        if bbox is None:
            return False
        left, top, right, bottom = bbox
        width, height = img.size
        return (right - left) >= 0.90 * width and (bottom - top) >= 0.90 * height

    @staticmethod
    def _opaque_bbox(img: Image.Image, min_alpha: int = 16) -> Optional[tuple[int, int, int, int]]:
        """Bounding box of pixels with alpha at or above min_alpha (right/bottom exclusive)."""
        alpha = img.getchannel("A")
        if min_alpha <= 1:
            return alpha.getbbox()
        mask = alpha.point(lambda p, m=min_alpha: 255 if p >= m else 0)
        return mask.getbbox()

    @staticmethod
    def _key_uniform_corner(img: Image.Image) -> Image.Image:
        """Key a solid backdrop when the corners agree on a non-transparent color.

        Some Imagine results use black or off-magenta instead of exact #FF00FF.
        Flood-fill from matching border pixels so interior colors stay intact.
        A nearly uniform image (a solid floor tile) is left alone.
        """
        img = img.convert("RGBA")
        width, height = img.size
        if width < 8 or height < 8:
            return img
        pixels = img.load()

        def corner_samples(x0: int, y0: int) -> list[tuple[int, int, int, int]]:
            colors = []
            for y in range(y0, y0 + 2):
                for x in range(x0, x0 + 2):
                    if 0 <= x < width and 0 <= y < height:
                        colors.append(pixels[x, y])
            return colors

        samples = (
            corner_samples(0, 0)
            + corner_samples(width - 2, 0)
            + corner_samples(0, height - 2)
            + corner_samples(width - 2, height - 2)
        )
        opaque = [c for c in samples if c[3] > 0]
        if len(opaque) < 3:
            return img

        ref = opaque[len(opaque) // 2]
        tol = 16

        def matches(c: tuple[int, int, int, int]) -> bool:
            return c[3] > 0 and all(abs(c[i] - ref[i]) <= tol for i in range(3))

        if not all(matches(c) for c in opaque):
            return img

        total = width * height
        match_count = 0
        for y in range(height):
            for x in range(width):
                if matches(pixels[x, y]):
                    match_count += 1
        # Uniform (or nearly uniform) content is a tile, not a backdrop.
        if match_count * 20 >= total * 19:  # >= 95%
            return img

        seeds: list[tuple[int, int]] = []
        for x in range(width):
            if matches(pixels[x, 0]):
                seeds.append((x, 0))
            if matches(pixels[x, height - 1]):
                seeds.append((x, height - 1))
        for y in range(height):
            if matches(pixels[0, y]):
                seeds.append((0, y))
            if matches(pixels[width - 1, y]):
                seeds.append((width - 1, y))
        if not seeds:
            return img

        seen = bytearray(total)
        queue = deque()
        filled: list[tuple[int, int]] = []
        for x, y in seeds:
            i = y * width + x
            if seen[i]:
                continue
            seen[i] = 1
            queue.append((x, y))
        while queue:
            x, y = queue.popleft()
            filled.append((x, y))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height:
                    i = ny * width + nx
                    if not seen[i] and matches(pixels[nx, ny]):
                        seen[i] = 1
                        queue.append((nx, ny))

        for x, y in filled:
            r, g, b, _a = pixels[x, y]
            pixels[x, y] = (r, g, b, 0)
        return img

    @staticmethod
    def _crop_to_fill(img: Image.Image, full: bool, target: Optional[int] = None) -> Image.Image:
        """Crop to the opaque bounding box and scale to fill a square cell."""
        img = img.convert("RGBA")
        width, height = img.size
        if target is None:
            target = width if width == height else max(width, height)
        if target < 1:
            return img

        bbox = SpriteManager._opaque_bbox(img)
        if bbox is None:
            if width == target and height == target:
                return img
            return Image.new("RGBA", (target, target), (0, 0, 0, 0))

        crop = img.crop(bbox)
        cw, ch = crop.size
        if full:
            return SpriteManager._smooth_resize(crop, (target, target))

        inner = max(1, int(round(target * (1.0 - 2 * SpriteManager.PROP_FILL_PAD))))
        scale = min(inner / cw, inner / ch)
        nw = max(1, min(inner, int(round(cw * scale))))
        nh = max(1, min(inner, int(round(ch * scale))))
        resized = SpriteManager._smooth_resize(crop, (nw, nh))
        canvas = Image.new("RGBA", (target, target), (0, 0, 0, 0))
        # Copy onto the empty canvas without using alpha as a mask, which would darken edges.
        canvas.paste(resized, ((target - nw) // 2, (target - nh) // 2))
        return canvas

    @staticmethod
    def _process_image(
        img: Image.Image,
        object_name: str = "",
        description: str = "",
        fill_cell: bool = False,
    ) -> Image.Image:
        """Remove the backdrop, then crop and scale the sprite to fill the cell.

        fill_cell tiles skip chroma-keying and corner flood-fill: the generated
        image is kept as an opaque full-bleed square so every pixel reaches the edge.

        Stage 1 keys out pixels within Euclidean distance 0.70 of #FF00FF in
        normalized RGB, the same metric as the legacy Godot client. The global
        threshold is left at 0.70 because a higher value punches holes in
        legitimate purple and pink interiors. If the corners agree on a different
        uniform color, that backdrop is flood-filled out too.

        Stage 2 looks at leftover pixels within 2px of a transparent neighbor.
        If a pixel is more magenta than the median of its opaque neighbors, it
        is treated as fringe: hard-keyed up to distance 0.85, otherwise R and B
        are pulled down toward G and alpha is faded. Interior purple and pink
        stay intact because their neighbors are similarly colored.

        Stage 3 crops to the opaque bounding box and scales to the original size
        with nearest-neighbour sampling: full-frame art fills the cell with no padding,
        anything smaller keeps 6% padding and its aspect ratio. The name and description
        do not change the result for isolated sprites.
        """
        img = img.convert("RGBA")
        if fill_cell:
            return img
        if img.width < 8 or img.height < 8:
            return img

        pixels = img.load()
        width, height = img.size
        hard_sq = 0.70 * 0.70
        for y in range(height):
            for x in range(width):
                r, g, b, a = pixels[x, y]
                if a == 0:
                    continue
                if (r / 255.0 - 1.0) ** 2 + (g / 255.0) ** 2 + (b / 255.0 - 1.0) ** 2 < hard_sq:
                    pixels[x, y] = (r, g, b, 0)

        img = SpriteManager._key_uniform_corner(img)
        img = SpriteManager._clean_edges(img)
        img = SpriteManager._crop_to_fill(img, SpriteManager._is_full_frame(img))
        return SpriteManager._clean_edges(img)

    @staticmethod
    def _clean_edges(img: Image.Image) -> Image.Image:
        """Stage 2 of the chroma key: despill magenta fringe next to transparent pixels.

        Works on an already-keyed RGBA image, so it can also re-clean sprites that
        were cached by an older version. It never applies the global hard key.
        """
        img = img.convert("RGBA")
        if img.width < 8 or img.height < 8:
            return img

        pixels = img.load()
        src_img = img.copy()
        src = src_img.load()
        width, height = img.size
        edge_hard_sq = 0.85 * 0.85

        def _dist_sq(rn: float, gn: float, bn: float) -> float:
            return (rn - 1.0) ** 2 + gn ** 2 + (bn - 1.0) ** 2

        def _spill(rn: float, gn: float, bn: float) -> float:
            return min(rn, bn) - gn

        def _median(values: list[float]) -> float:
            values = sorted(values)
            n = len(values)
            mid = n // 2
            if n % 2:
                return values[mid]
            return (values[mid - 1] + values[mid]) / 2.0

        def _near_transparent(x: int, y: int) -> bool:
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    if (dx == 0 and dy == 0) or dx * dx + dy * dy > 4:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < width and 0 <= ny < height and src[nx, ny][3] == 0:
                        return True
            return False

        def _median_neighbor_spill(x: int, y: int) -> float:
            values: list[float] = []
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    if dx == 0 and dy == 0:
                        continue
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < width and 0 <= ny < height and src[nx, ny][3] > 0:
                        r, g, b, _a = src[nx, ny]
                        values.append(_spill(r / 255.0, g / 255.0, b / 255.0))
            return _median(values) if values else 0.0

        # Cheap prefilter: a 5x5 minimum of alpha is 0 wherever a transparent pixel is
        # within the window, which is a superset of the radius-2 disc checked below.
        alpha = img.getchannel("A")
        near = alpha.filter(ImageFilter.MinFilter(5))
        near_px = near.load()
        alpha_px = alpha.load()

        for y in range(height):
            for x in range(width):
                if alpha_px[x, y] == 0 or near_px[x, y] != 0:
                    continue
                r, g, b, a = src[x, y]
                if not _near_transparent(x, y):
                    continue
                rn, gn, bn = r / 255.0, g / 255.0, b / 255.0
                spill = _spill(rn, gn, bn)
                base = _median_neighbor_spill(x, y)
                extra = spill - max(base, 0.0)
                is_fringe = (
                    (extra >= 0.06 and spill >= 0.04)
                    or (spill >= 0.10 and base <= 0.08)
                    or (min(rn, bn) >= 0.70 and extra >= 0.03)
                )
                if not is_fringe:
                    continue
                if _dist_sq(rn, gn, bn) < edge_hard_sq and extra >= 0.08:
                    pixels[x, y] = (r, g, b, 0)
                    continue
                adj = max(extra, 0.0)
                rn2 = max(0.0, rn - adj)
                bn2 = max(0.0, bn - adj)
                fade = min(1.0, adj / 0.22)
                a2 = int(round(a * (1.0 - fade)))
                pixels[x, y] = (int(round(rn2 * 255)), g, int(round(bn2 * 255)), a2)
        return img


# ------------------------------------------------------------------
# Fallback art: colorful '?' on a transparent background
# ------------------------------------------------------------------

def _colorful_question_mark(size: int = 256) -> Image.Image:
    """Draw a rainbow question mark with a dark outline and fully transparent background."""
    # Draw at 2x and downscale with Lanczos for clean edges.
    scale = 2
    S = size * scale

    def _mask(stroke: int, inflate: int = 0) -> Image.Image:
        mask = Image.new("L", (S, S), 0)
        d = ImageDraw.Draw(mask)
        s = S / 256.0
        w = int(stroke * s) + inflate * 2
        cx, cy, r = 128 * s, 100 * s, 70 * s
        d.arc([cx - r, cy - r, cx + r, cy + r], start=200, end=470, fill=255, width=max(w, 1))
        stem_x0 = cx - w // 2
        stem_x1 = cx + w // 2
        stem_top = cy + r * 0.45
        stem_bot = 186 * s
        d.rounded_rectangle([stem_x0, stem_top, stem_x1, stem_bot], radius=max(w // 2, 1), fill=255)
        dr = 22 * s + inflate
        dot_cy = 218 * s
        d.ellipse([cx - dr, dot_cy - dr, cx + dr, dot_cy + dr], fill=255)
        return mask

    outline = _mask(42, inflate=7).filter(ImageFilter.GaussianBlur(radius=1.2))
    fill = _mask(42, inflate=0).filter(ImageFilter.GaussianBlur(radius=0.8))

    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    outline_col = Image.new("RGBA", (S, S), (28, 16, 64, 255))
    out = Image.composite(outline_col, out, outline)

    grad = Image.new("RGBA", (S, S))
    px = grad.load()
    denom = max(S - 1, 1)
    for y in range(S):
        t = y / denom
        h = 0.02 + t * 0.72
        for x in range(S):
            h2 = (h + 0.08 * (x / denom)) % 1.0
            r, g, b = colorsys.hsv_to_rgb(h2, 0.45, 0.90)
            px[x, y] = (int(r * 255), int(g * 255), int(b * 255), 255)
    out = Image.composite(grad, out, fill)
    return out.resize((size, size), Image.Resampling.LANCZOS)


# ------------------------------------------------------------------
# Convenience singleton accessor (simple module-level cache)
# ------------------------------------------------------------------

_manager: Optional[SpriteManager] = None


def get_sprite_manager() -> SpriteManager:
    global _manager
    if _manager is None:
        _manager = SpriteManager()
    return _manager
