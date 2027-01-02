"""SQLite WAL store for persistent shared worlds, players, and translation cache."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.headless.paths import PYTHON_ROOT

_STORE: Optional["WorldStore"] = None
_STORE_LOCK = threading.Lock()

RESUME_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
BACKUP_KEEP_DAYS = 90
BACKUP_HOUR = 4
_BACKUP_NAME = re.compile(r"^persistent_worlds_(\d{4}-\d{2}-\d{2})\.db$")


def normalize_display_name(display_name: Any) -> str:
    """Case-insensitive, trimmed key used for persistent-world name uniqueness."""
    return str(display_name or "").strip().lower()


def display_name_taken_message(display_name: Any) -> str:
    shown = str(display_name or "").strip()
    return f"The name '{shown}' is already taken in this world. Please choose another name."


class DuplicateDisplayNameError(ValueError):
    """Raised when a saved player would take a display name already used in that world."""

    def __init__(self, display_name: Any):
        self.display_name = str(display_name or "").strip()
        super().__init__(display_name_taken_message(self.display_name))


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".pw_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def default_db_path() -> Path:
    """PERSISTENT_WORLD_DB_PATH, else /data when that disk is writable, else python/data."""
    configured = (os.getenv("PERSISTENT_WORLD_DB_PATH") or "").strip()
    if configured:
        return Path(configured)
    data_mount = Path("/data")
    if data_mount.is_dir() and os.access(data_mount, os.W_OK):
        return data_mount / "persistent_worlds.db"
    return PYTHON_ROOT / "data" / "persistent_worlds.db"


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=list)


def _json_load(raw: Any, fallback: Any) -> Any:
    if raw is None or raw == "":
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


class WorldStore:
    """Thread-safe SQLite store. One connection, WAL mode, serialized writes."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def backup_dir(self) -> Path:
        return self.path.parent / "backups"

    def backup_path_for(self, day: Optional[date] = None) -> Path:
        stamp = (day or date.today()).isoformat()
        return self.backup_dir() / f"persistent_worlds_{stamp}.db"

    def backup_to(self, dest: Path | str) -> Path:
        """Copy a consistent snapshot with SQLite's online backup API."""
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        if tmp.exists():
            tmp.unlink()
        with self._lock:
            dest_conn = sqlite3.connect(str(tmp))
            try:
                self._conn.backup(dest_conn)
                dest_conn.commit()
            finally:
                dest_conn.close()
        tmp.replace(target)
        return target

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS worlds (
                    world_id TEXT PRIMARY KEY,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rooms (
                    world_id TEXT NOT NULL,
                    room_id TEXT NOT NULL,
                    level_json TEXT NOT NULL,
                    history_json TEXT NOT NULL DEFAULT '[]',
                    last_empty_at REAL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (world_id, room_id)
                );
                CREATE TABLE IF NOT EXISTS players (
                    player_token TEXT PRIMARY KEY,
                    resume_code TEXT NOT NULL UNIQUE,
                    world_id TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT 'English',
                    current_room TEXT NOT NULL DEFAULT '',
                    body_state TEXT NOT NULL DEFAULT '',
                    sprite_description TEXT NOT NULL DEFAULT '',
                    inventory_json TEXT NOT NULL DEFAULT '[]',
                    hotkeys_json TEXT NOT NULL DEFAULT '[]',
                    hotkey_class TEXT NOT NULL DEFAULT '',
                    last_seen REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS translation_cache (
                    cache_key TEXT NOT NULL,
                    language TEXT NOT NULL,
                    translated_text TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (cache_key, language)
                );
                CREATE TABLE IF NOT EXISTS runtime_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_players_resume ON players(resume_code);
                CREATE INDEX IF NOT EXISTS idx_players_world_room ON players(world_id, current_room);
                """
            )
            self._conn.commit()
            self._ensure_display_name_index()

    def _ensure_display_name_index(self) -> None:
        """Add a case-insensitive unique name index when existing rows allow it."""
        try:
            self._conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_players_world_display_name
                ON players(world_id, LOWER(TRIM(display_name)))
                WHERE TRIM(display_name) != ''
                """
            )
            self._conn.commit()
        except sqlite3.Error:
            # Older local databases may already contain duplicate names; keep opening.
            try:
                self._conn.rollback()
            except sqlite3.Error:
                pass

    def ensure_world(self, world_id: str, meta: Optional[Dict[str, Any]] = None) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO worlds(world_id, meta_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(world_id) DO NOTHING
                """,
                (world_id, _json_dump(meta or {}), now),
            )
            self._conn.commit()

    def get_world(self, world_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT world_id, meta_json, created_at FROM worlds WHERE world_id = ?",
                (world_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "world_id": row["world_id"],
            "meta": _json_load(row["meta_json"], {}),
            "created_at": row["created_at"],
        }

    def is_world_shared(self, world_id: str) -> bool:
        """True unless this world was explicitly created as private and not yet shared."""
        world = self.get_world(world_id)
        if world is None:
            return True
        meta = world.get("meta")
        if isinstance(meta, dict) and "shared" in meta:
            return bool(meta["shared"])
        return True

    def set_world_shared(self, world_id: str, shared: bool) -> None:
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT meta_json FROM worlds WHERE world_id = ?",
                (world_id,),
            ).fetchone()
            meta = _json_load(row["meta_json"], {}) if row is not None else {"world": world_id}
            if not isinstance(meta, dict):
                meta = {"world": world_id}
            meta["shared"] = bool(shared)
            self._conn.execute(
                """
                INSERT INTO worlds(world_id, meta_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(world_id) DO UPDATE SET meta_json = excluded.meta_json
                """,
                (world_id, _json_dump(meta), now),
            )
            self._conn.commit()

    def delete_world(self, world_id: str) -> None:
        """Drop a world and all of its saved rooms and room reset markers."""
        with self._lock:
            self._conn.execute("DELETE FROM rooms WHERE world_id = ?", (world_id,))
            self._conn.execute("DELETE FROM worlds WHERE world_id = ?", (world_id,))
            self._conn.execute(
                "DELETE FROM runtime_meta WHERE key LIKE ?",
                (f"reset_boundary:{world_id}:%",),
            )
            self._conn.commit()

    def save_room(
        self,
        world_id: str,
        room_id: str,
        level: Dict[str, Any],
        history: Optional[List[Any]] = None,
        last_empty_at: Optional[float] = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rooms(world_id, room_id, level_json, history_json, last_empty_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(world_id, room_id) DO UPDATE SET
                    level_json = excluded.level_json,
                    history_json = excluded.history_json,
                    last_empty_at = excluded.last_empty_at,
                    updated_at = excluded.updated_at
                """,
                (
                    world_id,
                    room_id,
                    _json_dump(level),
                    _json_dump(history or []),
                    last_empty_at,
                    now,
                ),
            )
            self._conn.commit()

    def get_room(self, world_id: str, room_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT world_id, room_id, level_json, history_json, last_empty_at, updated_at
                FROM rooms WHERE world_id = ? AND room_id = ?
                """,
                (world_id, room_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "world_id": row["world_id"],
            "room_id": row["room_id"],
            "level": _json_load(row["level_json"], {}),
            "history": _json_load(row["history_json"], []),
            "last_empty_at": row["last_empty_at"],
            "updated_at": row["updated_at"],
        }

    def mark_room_empty(self, world_id: str, room_id: str, when: Optional[float] = None) -> None:
        now = time.time() if when is None else when
        with self._lock:
            self._conn.execute(
                """
                UPDATE rooms SET last_empty_at = ?, updated_at = ?
                WHERE world_id = ? AND room_id = ?
                """,
                (now, now, world_id, room_id),
            )
            self._conn.commit()

    def clear_room_empty(self, world_id: str, room_id: str) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE rooms SET last_empty_at = NULL, updated_at = ?
                WHERE world_id = ? AND room_id = ?
                """,
                (now, world_id, room_id),
            )
            self._conn.commit()

    def delete_room(self, world_id: str, room_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM rooms WHERE world_id = ? AND room_id = ?",
                (world_id, room_id),
            )
            self._conn.commit()

    def is_display_name_taken(
        self,
        world_id: str,
        display_name: str,
        exclude_player_token: Optional[str] = None,
    ) -> bool:
        """True when another saved player in this world already uses this name."""
        with self._lock:
            return self._display_name_taken_locked(world_id, display_name, exclude_player_token)

    def _display_name_taken_locked(
        self,
        world_id: str,
        display_name: str,
        exclude_player_token: Optional[str] = None,
    ) -> bool:
        key = normalize_display_name(display_name)
        if not key:
            return False
        exclude = (exclude_player_token or "").strip()
        rows = self._conn.execute(
            "SELECT player_token, display_name FROM players WHERE world_id = ?",
            (world_id,),
        ).fetchall()
        for row in rows:
            if exclude and str(row["player_token"] or "") == exclude:
                continue
            if normalize_display_name(row["display_name"]) == key:
                return True
        return False

    def _player_keeps_own_display_name_locked(self, player_token: str, display_name: str) -> bool:
        row = self._conn.execute(
            "SELECT display_name FROM players WHERE player_token = ?",
            (player_token,),
        ).fetchone()
        if row is None:
            return False
        return normalize_display_name(row["display_name"]) == normalize_display_name(display_name)

    def save_player(self, player: Dict[str, Any]) -> None:
        now = time.time()
        display_name = player.get("display_name") or ""
        world_id = player["world_id"]
        player_token = player["player_token"]
        with self._lock:
            if (
                normalize_display_name(display_name)
                and self._display_name_taken_locked(world_id, display_name, player_token)
                and not self._player_keeps_own_display_name_locked(player_token, display_name)
            ):
                raise DuplicateDisplayNameError(display_name)
            try:
                self._conn.execute(
                    """
                    INSERT INTO players(
                        player_token, resume_code, world_id, display_name, language, current_room,
                        body_state, sprite_description, inventory_json, hotkeys_json, hotkey_class, last_seen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(player_token) DO UPDATE SET
                        resume_code = excluded.resume_code,
                        world_id = excluded.world_id,
                        display_name = excluded.display_name,
                        language = excluded.language,
                        current_room = excluded.current_room,
                        body_state = excluded.body_state,
                        sprite_description = excluded.sprite_description,
                        inventory_json = excluded.inventory_json,
                        hotkeys_json = excluded.hotkeys_json,
                        hotkey_class = excluded.hotkey_class,
                        last_seen = excluded.last_seen
                    """,
                    (
                        player["player_token"],
                        player["resume_code"],
                        player["world_id"],
                        player.get("display_name") or "",
                        player.get("language") or "English",
                        player.get("current_room") or "",
                        player.get("body_state") or "",
                        player.get("sprite_description") or "",
                        _json_dump(player.get("inventory") if "inventory" in player else _json_load(player.get("inventory_json"), [])),
                        _json_dump(player.get("hotkeys") if "hotkeys" in player else _json_load(player.get("hotkeys_json"), [])),
                        player.get("hotkey_class") or "",
                        float(player.get("last_seen") or now),
                    ),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                try:
                    self._conn.rollback()
                except sqlite3.Error:
                    pass
                message = str(exc).lower()
                if "display_name" in message or "idx_players_world_display_name" in message:
                    raise DuplicateDisplayNameError(display_name) from exc
                raise

    def get_player(self, player_token: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM players WHERE player_token = ?",
                (player_token,),
            ).fetchone()
        return self._player_row(row)

    def get_player_by_resume_code(self, resume_code: str) -> Optional[Dict[str, Any]]:
        code = (resume_code or "").strip().upper()
        if not code:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM players WHERE resume_code = ?",
                (code,),
            ).fetchone()
        return self._player_row(row)

    def list_players_in_room(self, world_id: str, room_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM players WHERE world_id = ? AND current_room = ?",
                (world_id, room_id),
            ).fetchall()
        return [p for p in (self._player_row(r) for r in rows) if p]

    def list_players(self, world_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM players WHERE world_id = ?",
                (world_id,),
            ).fetchall()
        return [p for p in (self._player_row(r) for r in rows) if p]

    def get_world_version(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM runtime_meta WHERE key = ?",
                ("world_version",),
            ).fetchone()
        if row is None:
            return 0
        try:
            return max(0, int(row["value"]))
        except (TypeError, ValueError):
            return 0

    def set_world_version(self, version: int) -> None:
        value = str(max(0, int(version)))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runtime_meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                ("world_version", value),
            )
            self._conn.commit()

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM runtime_meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO runtime_meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )
            self._conn.commit()

    def resume_code_taken(self, resume_code: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM players WHERE resume_code = ?",
                (resume_code,),
            ).fetchone()
        return row is not None

    def get_translation(self, cache_key: str, language: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT translated_text FROM translation_cache
                WHERE cache_key = ? AND language = ?
                """,
                (cache_key, language),
            ).fetchone()
        return None if row is None else str(row["translated_text"])

    def put_translation(self, cache_key: str, language: str, translated_text: str) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO translation_cache(cache_key, language, translated_text, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key, language) DO UPDATE SET
                    translated_text = excluded.translated_text,
                    updated_at = excluded.updated_at
                """,
                (cache_key, language, translated_text, now),
            )
            self._conn.commit()

    @staticmethod
    def _player_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        return {
            "player_token": row["player_token"],
            "resume_code": row["resume_code"],
            "world_id": row["world_id"],
            "display_name": row["display_name"],
            "language": row["language"],
            "current_room": row["current_room"],
            "body_state": row["body_state"],
            "sprite_description": row["sprite_description"],
            "inventory": _json_load(row["inventory_json"], []),
            "hotkeys": _json_load(row["hotkeys_json"], []),
            "hotkey_class": row["hotkey_class"],
            "last_seen": row["last_seen"],
        }


def get_world_store(path: Optional[Path | str] = None) -> WorldStore:
    global _STORE
    with _STORE_LOCK:
        if path is not None:
            if _STORE is not None:
                try:
                    _STORE.close()
                except Exception:
                    pass
            _STORE = WorldStore(path)
            return _STORE
        if _STORE is None:
            _STORE = WorldStore(default_db_path())
        return _STORE


def reset_world_store() -> None:
    """Close the process-wide store (tests)."""
    global _STORE
    with _STORE_LOCK:
        if _STORE is not None:
            try:
                _STORE.close()
            except Exception:
                pass
        _STORE = None


def prune_world_backups(
    backup_dir: Path | str,
    *,
    keep_days: int = BACKUP_KEEP_DAYS,
    today: Optional[date] = None,
) -> List[Path]:
    """Delete backup files older than keep_days. Returns the removed paths."""
    root = Path(backup_dir)
    if not root.is_dir():
        return []
    cutoff = (today or date.today()) - timedelta(days=keep_days)
    removed: List[Path] = []
    for path in root.iterdir():
        match = _BACKUP_NAME.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            stamp = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if stamp < cutoff:
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed


def backup_world_store_if_needed(
    store: Optional[WorldStore] = None,
    *,
    today: Optional[date] = None,
    force: bool = False,
) -> Optional[Path]:
    """Write today's backup when missing (or forced), then prune old files."""
    db = store or get_world_store()
    day = today or date.today()
    dest = db.backup_path_for(day)
    written = None
    if force or not dest.exists():
        written = db.backup_to(dest)
    prune_world_backups(db.backup_dir(), today=day)
    return written


def seconds_until_backup_hour(now: Optional[datetime] = None, hour: int = BACKUP_HOUR) -> float:
    """Seconds until the next local/server `hour`:00, or a full day if it is exactly that time."""
    current = now or datetime.now()
    target = current.replace(hour=hour, minute=0, second=0, microsecond=0)
    if current >= target:
        target = target + timedelta(days=1)
    return max(0.0, (target - current).total_seconds())
