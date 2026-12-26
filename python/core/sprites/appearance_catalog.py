"""Index of sprite descriptions already drawn or in flight.

The catalog stores sentences and points aliases at cache keys. It does not
decide whether two sentences look the same.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Optional


def normalize_description(text: str) -> str:
    """Same normalization the cache key uses."""
    s = text.strip().lower()
    s = s.replace("  ", " ").replace("\n", " ").replace("\t", " ")
    for ch in ". , ! ?".split():
        s = s.replace(ch, "")
    return s.strip()


def _fill_slot(key: str) -> bool:
    """Fill-cell cache keys end with `_fill` so they do not share wording hits."""
    return str(key).endswith("_fill")


def _norm_slot(description: str, key: str) -> tuple[str, bool]:
    return normalize_description(description), _fill_slot(key)


@dataclass
class CatalogEntry:
    key: str
    description: str
    object_name: str
    status: Literal["pending", "ready", "fallback", "rejected"]

    @property
    def norm(self) -> str:
        return normalize_description(self.description)


@dataclass(frozen=True)
class CatalogHit:
    """A file that can be served, or a generation already in flight."""

    key: str
    description: str
    future: Optional[asyncio.Future]


class AppearanceCatalog:
    """Persistent description index beside the PNG cache."""

    def __init__(self, cache_dir: Path):
        self._path = cache_dir / "sprite_catalog.json"
        self._lock = asyncio.Lock()
        self.entries: dict[str, CatalogEntry] = {}
        self.aliases: dict[str, str] = {}
        self.by_norm: dict[tuple[str, bool], str] = {}
        self.rejected_by_norm: dict[tuple[str, bool], str] = {}
        self.futures: dict[str, asyncio.Future] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        entries = raw.get("entries") or {}
        aliases = raw.get("aliases") or {}
        if not isinstance(entries, dict) or not isinstance(aliases, dict):
            return
        for key, row in entries.items():
            if not isinstance(row, dict):
                continue
            status = row.get("status")
            description = row.get("description")
            object_name = row.get("object_name")
            if status not in ("ready", "fallback", "rejected"):
                # A pending row did not finish. Drop it so restart does not wait
                # on a future that no longer exists.
                continue
            if not isinstance(description, str) or not isinstance(object_name, str):
                continue
            self.entries[str(key)] = CatalogEntry(
                key=str(key),
                description=description,
                object_name=object_name,
                status=status,
            )
        for src, dest in aliases.items():
            if isinstance(src, str) and isinstance(dest, str) and dest in self.entries:
                self.aliases[src] = dest
        self._reindex()

    def _reindex(self) -> None:
        self.by_norm = {}
        self.rejected_by_norm = {}
        for key, entry in self.entries.items():
            if entry.status == "ready":
                self.by_norm.setdefault((entry.norm, _fill_slot(key)), key)
            elif entry.status == "rejected":
                self.rejected_by_norm.setdefault((entry.norm, _fill_slot(key)), key)

    def _save(self) -> None:
        payload = {
            "version": 1,
            "entries": {
                key: {
                    "description": entry.description,
                    "object_name": entry.object_name,
                    "status": entry.status,
                }
                for key, entry in self.entries.items()
                if entry.status != "pending"
            },
            "aliases": {
                src: dest
                for src, dest in self.aliases.items()
                if dest in self.entries and self.entries[dest].status == "ready"
            },
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def lookup(
        self,
        exact_key: str,
        description: str,
        files_ready: Callable[[str], bool],
    ) -> Optional[CatalogHit]:
        """Resolve an exact key, an alias, or identical normalized wording.

        Transient fallback rows are not hits (they may be retried).
        Guardrail rejections (HTTP 422) are hits, so the wording is not retried.
        Identical wording across object names reuses the stored sentence.
        """
        norm = normalize_description(description)

        def ready(key: str) -> Optional[CatalogHit]:
            entry = self.entries.get(key)
            if entry is None:
                return None
            if entry.status == "pending":
                fut = self.futures.get(key)
                if fut is not None:
                    return CatalogHit(key, entry.description, fut)
                return None
            if entry.status in ("ready", "rejected") and files_ready(key):
                return CatalogHit(key, entry.description, None)
            return None

        aliased = self.aliases.get(exact_key)
        if aliased:
            hit = ready(aliased)
            if hit is not None:
                return hit
            self.aliases.pop(exact_key, None)

        own = self.entries.get(exact_key)
        if own is not None and own.status != "fallback":
            hit = ready(exact_key)
            if hit is not None:
                return hit
        elif own is None and files_ready(exact_key):
            # Drawn before the catalog existed. Keep the caller's sentence.
            return CatalogHit(exact_key, description, None)

        slot = (norm, _fill_slot(exact_key))
        canon = self.by_norm.get(slot)
        if canon and canon != exact_key:
            hit = ready(canon)
            if hit is not None:
                if hit.future is None:
                    self.aliases[exact_key] = canon
                    try:
                        self._save()
                    except Exception:
                        pass
                return hit

        # Same description already hit a provider guardrail (HTTP 422).
        # Reuse that fallback and do not start another Imagine call.
        rejected = self.rejected_by_norm.get(slot)
        if rejected and files_ready(rejected):
            entry = self.entries.get(rejected)
            if entry is not None:
                return CatalogHit(rejected, entry.description, None)
        return None

    def candidates(self, files_ready: Callable[[str], bool]) -> dict[str, str]:
        """Descriptions Jev may compare. Pending and ready rows count.
        Transient fallbacks and guardrail rejections do not."""
        out: dict[str, str] = {}
        for key, entry in self.entries.items():
            if entry.status == "pending":
                out[key] = entry.description
            elif entry.status == "ready" and files_ready(key):
                out[key] = entry.description
        return out

    def reserve(self, key: str, description: str, object_name: str) -> asyncio.Future:
        """Mark a description as in flight. Caller starts Imagine after this."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self.entries[key] = CatalogEntry(
            key=key,
            description=description,
            object_name=object_name,
            status="pending",
        )
        self.futures[key] = fut
        self.by_norm.setdefault(_norm_slot(description, key), key)
        return fut

    def complete(self, key: str, status: Literal["ready", "fallback", "rejected", "failed"]) -> None:
        entry = self.entries.get(key)
        fut = self.futures.pop(key, None)
        if entry is None:
            if fut is not None and not fut.done():
                fut.set_result(status)
            return
        slot = (entry.norm, _fill_slot(key))
        if status == "ready":
            entry.status = "ready"
            self.by_norm.setdefault(slot, key)
            self.rejected_by_norm.pop(slot, None)
        else:
            if status == "fallback":
                entry.status = "fallback"
            elif status == "rejected":
                entry.status = "rejected"
                self.rejected_by_norm.setdefault(slot, key)
            else:
                self.entries.pop(key, None)
                if self.rejected_by_norm.get(slot) == key:
                    self.rejected_by_norm.pop(slot, None)
            if self.by_norm.get(slot) == key:
                self.by_norm.pop(slot, None)
            self.aliases = {src: dest for src, dest in self.aliases.items() if dest != key}
        try:
            self._save()
        except Exception:
            pass
        if fut is not None and not fut.done():
            fut.set_result("ready" if status == "ready" else status)

    def add_ready(self, key: str, description: str, object_name: str) -> None:
        """Mark files already written for `key` (an editor pick) as a ready sprite."""
        self.entries[key] = CatalogEntry(key=key, description=description, object_name=object_name, status="ready")
        slot = _norm_slot(description, key)
        self.by_norm.setdefault(slot, key)
        self.rejected_by_norm.pop(slot, None)
        try:
            self._save()
        except Exception:
            pass

    def is_rejected(self, description: str, fill_cell: bool = False) -> bool:
        """True when this wording already received a provider guardrail (HTTP 422)."""
        return (normalize_description(description), bool(fill_cell)) in self.rejected_by_norm

    def add_alias(self, exact_key: str, canonical_key: str) -> None:
        if exact_key == canonical_key:
            return
        self.aliases[exact_key] = canonical_key
        try:
            self._save()
        except Exception:
            pass
