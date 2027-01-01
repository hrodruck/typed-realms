"""
GameSession - Core game state container and orchestrator for the Python backend.

This is the heart of Phase 2. It manages:
- Current level state
- Persistence across levels (carried player data)
- Recompute / backup support
- Integration with PromptBuilder and ResponseParser (via orchestrator later)
"""

import copy
import time
from typing import Any, Dict, List, Optional, Tuple

from ..levels import LevelRepository
from ..parser import ResponseParser
from ..prompt_as_code import build_initial_prompt as build_initial_prompt_pac
from ..prompt_as_code import build_turn_prompt as build_turn_prompt_pac
from ..prompt_as_code import enabled as prompt_as_code_enabled
from ..prompts import build_turn_prompt_v2
from ..prompts.prompt_builder import build_arrival_prompt
from .tick_chain import recompute_enabled



ROOM_GAP_NOTE_SEC = 30.0
ROOM_GAP_NOTE_PREFIX = "No player was in this room for"


def is_room_gap_note(note: Any) -> bool:
    return str(note or "").startswith(ROOM_GAP_NOTE_PREFIX)


def room_gap_note(seconds: float) -> str:
    """The catch-up note for a room no player was in (it did not tick meanwhile)."""
    if seconds < 90:
        span = f"about {int(round(seconds))} seconds"
    elif seconds < 5400:
        span = f"about {int(round(seconds / 60))} minutes"
    else:
        span = f"about {seconds / 3600:.1f} hours"
    return (f"{ROOM_GAP_NOTE_PREFIX} {span}. Before anything else, apply what that much time "
            "would change here, and mention it briefly in the Player View.")

class GameSession:
    """Represents one active game run/session."""

    # Set only for persistent-world rooms by core.api.persistent_runtime.
    world_clock: Optional[Dict[str, Any]] = None

    def __init__(self, level_repo: LevelRepository):
        self.level_repo = level_repo
        self.parser = ResponseParser()

        # Current state
        self.current_level_name: Optional[str] = None
        self.current_objects: Dict[str, Any] = {}
        self.current_grid: List[List[str]] = []
        self.current_behaviors: Dict[str, str] = {}
        self._initial_behaviors: Dict[str, str] = {}
        self.current_states: Dict[str, Any] = {}
        # Room-base program for the prompt-as-code builder. The default builder ignores it.
        self._prompt_glossary: Dict[str, Any] = {}
        self._prompt_contracts: Dict[str, Any] = {}

        # Persistence across levels
        self.persistent_player_data: Dict[str, Any] = {}
        self.persistent_player_behaviors: Dict[str, str] = {}

        # Saved full state per room, so returning to a previously visited room
        # (e.g. stones <-> goblins) restores the room as left instead of resetting from template.
        # Stores non-player world content; player is re-placed on entry via transition.
        self._saved_room_states: Dict[str, Dict[str, Any]] = {}

        # Recompute support
        self._recompute_backup: Optional[Dict[str, Any]] = None
        self.last_player_input: str = ""

        # Initial message handling (like the original)
        self._initial_message_cache: Dict[str, str] = {}
        # Non-clearing copy for level-editor snapshot (get_and_clear wipes the cache at start)
        self._level_initial_message: str = ""
        self._level_player_instructions: str = ""
        self._level_entrypoint: bool = False

        # Session-scoped overlay: editor/library levels registered by the thin client.
        self._registered_levels: Dict[str, Dict[str, Any]] = {}

        # One-shot note about a live scene edit, added to the next turn prompt (see core.api.live_edit).
        self.designer_note: str = ""
        # Multiplayer (set by the API, see core.api.multiplayer): the engine's multiplayer prompt
        # section ("" with one player), and one-shot notes such as a player joining.
        self.multiplayer_section: str = ""
        self.prompt_notes: List[str] = []
        # Shared persistent rooms: keep this session on the current room when a player leaves.
        self.hold_shared_transition: bool = False
        self.persistent_shared_room: bool = False
        self.pending_shared_transitions: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Level Loading & Reset
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_level_stem(level_name: str) -> str:
        return (level_name or "").replace(".json", "").replace(".JSON", "").strip()

    def _template_from_level_payload(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Build a disk-shaped level template from an apply/register payload."""
        grid = data.get("Grid", data.get("grid"))
        objects = data.get("Objects", data.get("objects"))
        behaviors = data.get("Behaviors", data.get("behaviors"))
        if not grid or not objects or not behaviors:
            return None
        template: Dict[str, Any] = {
            "Objects": copy.deepcopy(objects),
            "Grid": copy.deepcopy(grid),
            "Behaviors": copy.deepcopy(behaviors),
            "InitialMessage": str(data.get("InitialMessage", data.get("initial_message", "")))[:2048],
            "PlayerInstructions": str(
                data.get("PlayerInstructions", data.get("player_instructions", ""))
            )[:2048],
        }
        if "Entrypoint" in data:
            template["Entrypoint"] = bool(data.get("Entrypoint"))
        for key in (
            "Glossary", "RuleContracts", "LiveClock", "MaxTicks", "Recompute", "EachVisit",
            "SpriteStyle", "StarterChants", "Hotkeys", "LLM", "TickArrival", "TickSpeculate",
        ):
            if key in data:
                template[key] = copy.deepcopy(data[key])
        # PersistentWorld is never taken from a client overlay; trusted disk levels supply it.
        template.pop("PersistentWorld", None)
        return template

    def register_level(self, level_name: str, data: Dict[str, Any], *, trigger: str = "register") -> bool:
        """Store a level template in the session overlay (no live swap)."""
        normalized = self.normalize_level_stem(level_name)
        if not normalized:
            return False
        payload = copy.deepcopy(data) if isinstance(data, dict) else {}
        payload.pop("PersistentWorld", None)
        payload.pop("persistent_world", None)
        template = self._template_from_level_payload(payload)
        if not template:
            return False
        self._registered_levels[normalized] = template
        print(f"GameSession: Registered level '{normalized}' in session overlay")
        self._schedule_rule_analysis(normalized, template, trigger=trigger)
        return True

    def list_registered_level_names(self) -> List[str]:
        return sorted(self._registered_levels.keys())

    def get_registered_levels(self) -> Dict[str, Dict[str, Any]]:
        """Copy of the session overlay (levels synced from the designer's library)."""
        return copy.deepcopy(self._registered_levels)

    def _resolve_level_template(self, level_name: str) -> Optional[Dict[str, Any]]:
        normalized = self.normalize_level_stem(level_name)
        if not normalized:
            return None
        if normalized in self._registered_levels:
            return self._registered_levels[normalized]
        return self.level_repo.get_level(normalized)

    def current_level_template(self) -> Optional[Dict[str, Any]]:
        """The template of the room being played (session overlay first, then disk)."""
        if not self.current_level_name:
            return None
        return self._resolve_level_template(self.current_level_name)

    def load_level(self, level_name: str, *, trigger: str = "load") -> bool:
        """Load a level into the session (session overlay first, then disk)."""
        normalized = self.normalize_level_stem(level_name)
        level_data = self._resolve_level_template(level_name)
        if not level_data:
            print(f"GameSession: Level not found: {level_name} (normalized: {normalized})")
            return False

        self.current_level_name = normalized
        self.current_objects = copy.deepcopy(level_data.get("Objects", {}))
        self.current_grid = copy.deepcopy(level_data.get("Grid", []))
        self._initial_behaviors = copy.deepcopy(level_data.get("Behaviors", {}))
        self.current_behaviors = copy.deepcopy(self._initial_behaviors)
        self.current_states = self._extract_states_from_objects(self.current_objects)
        self._set_prompt_program(level_data)

        initial_msg = level_data.get("InitialMessage", "") or ""
        self._initial_message_cache[normalized] = initial_msg
        self._level_initial_message = initial_msg
        self._level_player_instructions = level_data.get("PlayerInstructions", "") or ""
        self._level_entrypoint = bool(level_data.get("Entrypoint", False))

        print(f"GameSession: Loaded level '{normalized}'")
        self._schedule_rule_analysis(normalized, level_data, trigger=trigger)
        return True

    def get_level_editor_snapshot(self) -> Dict[str, Any]:
        """Return live session state shaped like a level JSON file (read-only)."""
        snapshot = {
            "level_name": self.current_level_name or "",
            "Behaviors": copy.deepcopy(self.current_behaviors),
            "Objects": copy.deepcopy(self.current_objects),
            "Grid": copy.deepcopy(self.current_grid),
            "InitialMessage": self._level_initial_message,
            "PlayerInstructions": self._level_player_instructions,
            "Entrypoint": self._level_entrypoint,
            "Glossary": copy.deepcopy(self._prompt_glossary),
            "RuleContracts": copy.deepcopy(self._prompt_contracts),
        }
        template = self.current_level_template() or {}
        for key in (
            "LiveClock", "MaxTicks", "Recompute", "EachVisit", "SpriteStyle",
            "StarterChants", "Hotkeys", "LLM", "TickArrival", "TickSpeculate",
        ):  # per-realm keys
            if key in template:
                snapshot[key] = template[key]
        trusted = None
        try:
            trusted = self.level_repo.get_level(self.current_level_name or "")
        except Exception:
            trusted = None
        if isinstance(trusted, dict) and isinstance(trusted.get("PersistentWorld"), dict):
            snapshot["PersistentWorld"] = copy.deepcopy(trusted["PersistentWorld"])
        return snapshot

    def _extract_states_from_objects(self, objects: Dict[str, Any]) -> Dict[str, Any]:
        states = {}
        for name, obj in objects.items():
            if isinstance(obj, dict) and "state" in obj:
                states[name] = obj["state"]
        return states

    # ------------------------------------------------------------------
    # Persistence (ported/adapted from legacy)
    # ------------------------------------------------------------------

    def extract_persistent_payload(self, persistency_keys: List[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Objects and rule texts named by persistency_keys, without mutating session carry-over."""
        data: Dict[str, Any] = {}
        behaviors: Dict[str, Any] = {}
        for key in persistency_keys:
            if key in self.current_objects:
                data[key] = copy.deepcopy(self.current_objects[key])
            if key in self.current_states:
                data.setdefault(key, {})["state"] = self.current_states[key]
            if key in self.current_behaviors:
                behaviors[key] = self.current_behaviors[key]
        return data, behaviors

    def extract_persistent_data(self, persistency_keys: List[str]) -> None:
        """Extract data that should carry over to the next level.
        PersistencyKeys may name objects (carried via persistent_player_data) or
        behavior rules (e.g. "Blessing") whose full rule text must be injected
        into the target level so the next simulator knows the mechanic.
        """
        self.persistent_player_data, self.persistent_player_behaviors = self.extract_persistent_payload(
            persistency_keys
        )

    def apply_persistent_data(self) -> None:
        """Apply previously extracted persistent data into the current level.
        This merges carried objects/states AND any behavior rule texts named
        by PersistencyKeys (so mechanics like Blessing survive the transition).
        """
        for key, data in self.persistent_player_data.items():
            if key in self.current_objects and isinstance(data, dict):
                self.current_objects[key].update(data)
            else:
                self.current_objects[key] = copy.deepcopy(data)

            if "state" in data:
                self.current_states[key] = data["state"]

        for key, rule in self.persistent_player_behaviors.items():
            self.current_behaviors[key] = rule

    # ------------------------------------------------------------------
    # Multi-room persistence (return visits preserve room state)
    # ------------------------------------------------------------------

    def save_current_room_state(self) -> None:
        """Save the full current state of this room (grid, objects, etc., including
        the player object's current grid position) so that returning later restores
        the room exactly as left (at the exit used).
        Player object key is dynamic per level (from PersistencyKeys); do not assume "PlayerBody".
        """
        if not self.current_level_name:
            return
        self._saved_room_states[self.current_level_name] = {
            "left_at": time.time(),  # the room is frozen while no player is in it
            "objects": copy.deepcopy(self.current_objects),
            "grid": copy.deepcopy(self.current_grid),
            "behaviors": copy.deepcopy(self.current_behaviors),
            "states": copy.deepcopy(self.current_states),
            "player_instructions": self._level_player_instructions,
            "glossary": copy.deepcopy(self._prompt_glossary),
            "rule_contracts": copy.deepcopy(self._prompt_contracts),
        }

    def _copy_grid_without_player(self, grid: List[List[str]], player_key: str = "PlayerBody") -> List[List[str]]:
        """Deprecated for main save path (we now save full state including player position).
        Kept for backward/legacy use. Now accepts optional player_key for agnosticism.
        """
        new_grid = copy.deepcopy(grid)
        for y, row in enumerate(new_grid):
            for x, cell in enumerate(row):
                if isinstance(cell, str) and player_key in cell:
                    parts = [p.strip() for p in cell.split(";") if p.strip() and p.strip() != player_key]
                    new_grid[y][x] = ";".join(parts) if parts else ""
        return new_grid

    def _restore_room_state(self, level_name: str) -> bool:
        """Restore previously saved full state for a room if present.
        The saved state includes the player object's grid position at time of leave (typically the exit).
        Returns True on success.
        """
        if level_name not in self._saved_room_states:
            return False
        saved = self._saved_room_states[level_name]
        self.current_objects = copy.deepcopy(saved.get("objects", {}))
        self.current_grid = copy.deepcopy(saved.get("grid", []))
        if "behaviors" in saved:
            self.current_behaviors = copy.deepcopy(saved["behaviors"])
        self.current_states = copy.deepcopy(saved.get("states", {}))
        if "player_instructions" in saved:
            self._level_player_instructions = saved["player_instructions"]
        else:
            template = self.level_repo.get_level(level_name)
            self._level_player_instructions = (template or {}).get("PlayerInstructions", "") or ""
        if "glossary" in saved or "rule_contracts" in saved:
            self._prompt_glossary = copy.deepcopy(saved.get("glossary") or {})
            self._prompt_contracts = copy.deepcopy(saved.get("rule_contracts") or {})
        else:
            self._set_prompt_program(self._resolve_level_template(level_name))
        self.current_level_name = level_name
        gap = time.time() - float(saved.get("left_at") or time.time())
        if gap >= ROOM_GAP_NOTE_SEC:
            # Catch-up: the first tick back in the room lets the time that passed take effect.
            self.prompt_notes.append(room_gap_note(gap))
        print(f"GameSession: Restored previous state for returning to '{level_name}'")
        return True

    def _place_player_at_level_entry(self, level_name: str, player_key: str = "PlayerBody") -> None:
        """Legacy helper. For first visits we now rely on load_level (which places the player
        per the template using whatever key the level defines).
        Kept for compatibility; made slightly more generic via player_key.
        """
        template = self.level_repo.get_level(level_name)
        if not template:
            return
        template_grid = template.get("Grid", [])
        if not isinstance(template_grid, list) or not template_grid:
            return

        self.current_grid = self._copy_grid_without_player(self.current_grid, player_key)

        for y, trow in enumerate(template_grid):
            if not isinstance(trow, list):
                continue
            for x, tcell in enumerate(trow):
                if isinstance(tcell, str) and player_key in tcell:
                    if 0 <= y < len(self.current_grid) and 0 <= x < len(self.current_grid[y]):
                        self.current_grid[y][x] = tcell
                    if player_key in self.current_objects:
                        self.current_objects[player_key]["in_grid"] = True
                    return

    # ------------------------------------------------------------------
    # Recompute / Backup
    # ------------------------------------------------------------------

    def backup_for_recompute(self, player_input: str) -> None:
        self._recompute_backup = {
            "objects": copy.deepcopy(self.current_objects),
            "grid": copy.deepcopy(self.current_grid),
            "behaviors": copy.deepcopy(self.current_behaviors),
            "states": copy.deepcopy(self.current_states),
            "level_name": self.current_level_name,
            "initial_behaviors": copy.deepcopy(self._initial_behaviors),
            "player_instructions": self._level_player_instructions,
            "level_initial_message": self._level_initial_message,
            "entrypoint": self._level_entrypoint,
            "saved_room_states": copy.deepcopy(self._saved_room_states),
            "persistent_player_data": copy.deepcopy(self.persistent_player_data),
            "persistent_player_behaviors": copy.deepcopy(self.persistent_player_behaviors),
            "initial_message_cache": copy.deepcopy(self._initial_message_cache),
            "prompt_glossary": copy.deepcopy(self._prompt_glossary),
            "prompt_contracts": copy.deepcopy(self._prompt_contracts),
        }
        self.last_player_input = player_input

    def restore_from_backup(self) -> bool:
        if not self._recompute_backup:
            return False

        backup = self._recompute_backup
        self.current_objects = backup["objects"]
        self.current_grid = backup["grid"]
        if "behaviors" in backup:
            self.current_behaviors = backup["behaviors"]
        self.current_states = backup["states"]
        # Room identity must rewind with the Markov snapshot. Otherwise a
        # recompute right after a door writes the old room's grid into the new
        # room's name (and can save that mashup as the destination).
        if "level_name" in backup:
            self.current_level_name = backup["level_name"]
        if "initial_behaviors" in backup:
            self._initial_behaviors = backup["initial_behaviors"]
        if "player_instructions" in backup:
            self._level_player_instructions = backup["player_instructions"]
        if "level_initial_message" in backup:
            self._level_initial_message = backup["level_initial_message"]
        if "entrypoint" in backup:
            self._level_entrypoint = backup["entrypoint"]
        if "saved_room_states" in backup:
            self._saved_room_states = backup["saved_room_states"]
        if "persistent_player_data" in backup:
            self.persistent_player_data = backup["persistent_player_data"]
        if "persistent_player_behaviors" in backup:
            self.persistent_player_behaviors = backup["persistent_player_behaviors"]
        if "initial_message_cache" in backup:
            self._initial_message_cache = backup["initial_message_cache"]
        if "prompt_glossary" in backup:
            self._prompt_glossary = backup["prompt_glossary"]
        if "prompt_contracts" in backup:
            self._prompt_contracts = backup["prompt_contracts"]
        self._recompute_backup = None
        return True

    def get_recompute_backup(self) -> Optional[Dict[str, Any]]:
        """Return a deep copy of the recompute backup (pre-state for last command, now includes behaviors), or None."""
        if not self._recompute_backup:
            return None
        return copy.deepcopy(self._recompute_backup)

    def clear_recompute_backup(self) -> None:
        """Clear the recompute backup (e.g. after manually loading a snapshot state)."""
        self._recompute_backup = None
        self.last_player_input = ""

    # ------------------------------------------------------------------
    # Repro Snapshot Restore (new in Turn Repro Snapshots feature)
    # ------------------------------------------------------------------

    def restore_markov_state(self, state: Dict[str, Any]) -> None:
        """
        Restore the core Markov state (objects, grid, behaviors, states)
        from a repro snapshot. This is the canonical (and only) restore path.

        Expects the *inner* state dict (the value under snapshot["state"], or
        an equivalent dict containing objects/grid/behaviors/states directly).

        This function is strict: missing required keys cause immediate failure
        (no defensive fallbacks, no silent partial restores).

        Does not touch persistent_player_data / persistent_player_behaviors or the recompute backup.
        """
        required = ("objects", "grid", "behaviors", "states")
        missing = [k for k in required if k not in state]
        if missing:
            raise ValueError(
                f"Snapshot state is missing required key(s): {missing}. "
                "Pass the inner state dict (snapshot.get('state') or equivalent)."
            )

        self.current_objects = {k: dict(v) for k, v in state["objects"].items()}
        self.current_grid = [list(row) for row in state["grid"]]
        self.current_behaviors = dict(state["behaviors"])
        self.current_states = dict(state["states"])

    # ------------------------------------------------------------------
    # Prompt Generation (convenience methods)
    # ------------------------------------------------------------------

    def _timed_reset_check(self) -> None:
        """Persistent rooms: restore the room from its level JSON if a reset boundary passed."""
        if getattr(self, "persistent_shared_room", False):
            from ..api.persistent_runtime import check_timed_reset

            check_timed_reset(self)

    def build_initial_prompt(self, carried_message: str = "") -> str:
        if self.world_clock is not None:
            self._timed_reset_check()
        level_data = self._build_level_data_for_prompt(carried_message=carried_message)
        if prompt_as_code_enabled():
            return build_initial_prompt_pac(level_data)
        # A run starts as a first visit with nothing carried: the arrival prompt.
        if self.world_clock is not None:
            return build_arrival_prompt(
                level_data, carried_message, [], self.get_level_initial_message(), False,
                world_clock=self.world_clock,
            )
        return build_arrival_prompt(
            level_data, carried_message, [], self.get_level_initial_message(), False
        )

    def build_turn_prompt(self, player_input: str, chain: bool = False) -> str:
        if self.world_clock is not None:
            self._timed_reset_check()
        level_data = self._build_level_data_for_prompt()
        from .tick_chain import fixed_tick as realm_fixed_tick
        fixed = chain and realm_fixed_tick(self.current_level_template())
        if prompt_as_code_enabled():
            prompt = build_turn_prompt_pac(level_data, player_input, chain=chain)
        else:
            if self.world_clock is not None:
                from ..prompts.world_clock import clock_lines
                prompt = build_turn_prompt_v2(
                    level_data, player_input, chain=chain,
                    persistent=bool(self.persistent_shared_room),
                    clock_line=clock_lines(self.world_clock)[0],
                    fixed_tick=fixed,
                )
            else:
                prompt = build_turn_prompt_v2(
                    level_data, player_input, chain=chain,
                    persistent=bool(self.persistent_shared_room),
                    fixed_tick=fixed,
                )
        return self._order_for_cache(prompt)

    def _order_for_cache(self, prompt: str) -> str:
        """Stable parts first, for the provider's prefix cache: the multiplayer rules and the designer
        note go before Data (they change rarely); the notes go after the grid, just before the
        Command; RandomData stays last."""
        stable = "".join("\n" + part + "\n" for part in (self.multiplayer_section, self.designer_note) if part)
        notes = "".join(note + "\n" for note in self.prompt_notes if note)
        data_at = prompt.find("\nData:\n")
        command_at = prompt.find("\n- Command: ")
        if data_at < 0 or command_at < data_at:
            # Unknown layout (e.g. another builder): append as before.
            return prompt + "".join("\n\n" + p + "\n" for p in
                                    [self.multiplayer_section, *self.prompt_notes, self.designer_note] if p)
        head, data, tail = prompt[:data_at], prompt[data_at:command_at], prompt[command_at:]
        if notes:
            data += "\n- Notes:\n" + notes.rstrip("\n")
        return head + ("\n" + stable if stable else "") + data + tail

    def _set_prompt_program(self, level_data: Optional[Dict[str, Any]]) -> None:
        """Store Glossary and RuleContracts. Missing keys clear them."""
        if not isinstance(level_data, dict):
            self._prompt_glossary = {}
            self._prompt_contracts = {}
            return
        glossary = level_data.get("Glossary", level_data.get("glossary", {}))
        contracts = level_data.get("RuleContracts", level_data.get("rule_contracts", {}))
        self._prompt_glossary = copy.deepcopy(glossary) if isinstance(glossary, dict) else {}
        self._prompt_contracts = copy.deepcopy(contracts) if isinstance(contracts, dict) else {}

    def _build_level_data_for_prompt(self, carried_message: str = "") -> Dict[str, Any]:
        return {
            "objects": self.current_objects,
            "grid": self.current_grid,
            "behaviors": self.current_behaviors,
            "states": self.current_states,
            "carried_message_to_new_level": carried_message,
            "glossary": self._prompt_glossary,
            "rule_contracts": self._prompt_contracts,
            "persistent_shared_room": bool(self.persistent_shared_room),
            "one_tool_3": (self.current_level_template() or {}).get("OneTool3") is True,
        }

    # ------------------------------------------------------------------
    # Cheat mode — behaviors editing (session-only, no disk writes)
    # ------------------------------------------------------------------

    def update_behaviors(self, behaviors: Dict[str, str]) -> None:
        """Replace current_behaviors with a validated copy (caller validates first)."""
        self.current_behaviors = copy.deepcopy(behaviors)
        self._schedule_rule_analysis(self.current_level_name, trigger="behaviors")

    def reset_behaviors_to_initial(self) -> None:
        """Restore behaviors to the snapshot taken when the current level was loaded."""
        self.current_behaviors = copy.deepcopy(self._initial_behaviors)
        self._schedule_rule_analysis(self.current_level_name, trigger="reset")

    def apply_level_data(self, data: Dict[str, Any]) -> None:
        """Replace live level data from the level editor Save (or external).

        The caller (apply endpoint) is responsible for full validation + moderation.
        Here we still apply basic sanitization and hard limits as defense-in-depth.
        """
        if isinstance(data, dict):
            data = copy.deepcopy(data)
            data.pop("PersistentWorld", None)
            data.pop("persistent_world", None)
        grid = data.get("Grid", data.get("grid"))
        objects = data.get("Objects", data.get("objects"))
        behaviors = data.get("Behaviors", data.get("behaviors"))
        initial_msg = data.get("InitialMessage", data.get("initial_message"))
        player_instructions = data.get("PlayerInstructions", data.get("player_instructions"))
        level_name = data.get("level_name", data.get("LevelName"))

        if grid is not None:
            self.current_grid = copy.deepcopy(grid)

        if objects is not None:
            self.current_objects = copy.deepcopy(objects)
            self.current_states = self._extract_states_from_objects(self.current_objects)

        if behaviors is not None:
            self.current_behaviors = copy.deepcopy(behaviors)
            self._initial_behaviors = copy.deepcopy(behaviors)

        self._set_prompt_program(data)

        if initial_msg is not None:
            self._level_initial_message = str(initial_msg)[:2048]

        if player_instructions is not None:
            self._level_player_instructions = str(player_instructions)[:2048]

        # Sanitize and apply level name (alphanumeric + underscore, max 64)
        if level_name:
            name = str(level_name).strip()
            # keep only ASCII alnum + _
            name = "".join(c for c in name if (c.isalnum() and c.isascii()) or c == "_")[:64]
            if name:
                self.current_level_name = name
            elif not self.current_level_name:
                self.current_level_name = "custom_edited"
        elif not self.current_level_name:
            self.current_level_name = "custom_edited"

        if "Entrypoint" in data:
            self._level_entrypoint = bool(data.get("Entrypoint"))

        if self.current_level_name:
            self.register_level(self.current_level_name, data, trigger="apply")
            if initial_msg is not None:
                self._initial_message_cache[self.current_level_name] = self._level_initial_message

        # Defense-in-depth log (real enforcement is in the apply route)
        if not self.current_grid or len(self.current_grid) == 0 or not self.current_objects:
            print("GameSession: Warning - applied level data looks incomplete (empty grid or no objects). "
                  "This may have come from a custom level edit.")

    def apply_live_patch(self, patch: Any, note: str = "") -> None:
        """Apply a live scene edit (core.api.live_edit.compute_live_patch) without resetting the room.

        The caller validates and moderates first. The room's overlay template gets the same
        design changes, so later visits see them too.
        """
        self.current_behaviors = copy.deepcopy(patch.behaviors)
        self.current_objects = copy.deepcopy(patch.objects)
        self.current_states = copy.deepcopy(patch.states)
        self.current_grid = copy.deepcopy(patch.grid)
        self._initial_behaviors = copy.deepcopy(patch.template.get("Behaviors") or {})
        if patch.player_instructions is not None:
            self._level_player_instructions = patch.player_instructions
        if patch.initial_message is not None:
            self._level_initial_message = patch.initial_message
            if self.current_level_name:
                self._initial_message_cache[self.current_level_name] = patch.initial_message
        if patch.entrypoint is not None:
            self._level_entrypoint = patch.entrypoint
        if "Glossary" in patch.program:
            self._prompt_glossary = copy.deepcopy(patch.program["Glossary"])
        if "RuleContracts" in patch.program:
            self._prompt_contracts = copy.deepcopy(patch.program["RuleContracts"])
        if self.current_level_name:
            self.register_level(self.current_level_name, patch.template, trigger="live_edit")
        if note:
            self.designer_note = note

    def program_identity(self) -> tuple[str, str]:
        """Hash of the normalized turn program and of the glossary."""
        from ..prompt_as_code.compile import glossary_sha256, program_sha256

        return (
            program_sha256(self.current_behaviors, self._prompt_glossary, self._prompt_contracts),
            glossary_sha256(self._prompt_glossary),
        )

    def _schedule_rule_analysis(
        self, level_name: Optional[str], level: Optional[Dict[str, Any]] = None, *, trigger: str = "load",
    ) -> None:
        """Compile-time semantic check. Returns immediately; a turn never awaits it."""
        if not level_name:
            return
        payload = level if level is not None else {
            "Behaviors": self.current_behaviors,
            "Glossary": self._prompt_glossary,
            "RuleContracts": self._prompt_contracts,
        }
        try:
            from ..prompt_as_code.llm_check import schedule_level_analysis
            schedule_level_analysis(level_name, payload, trigger=trigger)
        except Exception as exc:
            print(f"GameSession: rule analysis was not scheduled: {exc}")

    def get_behaviors_snapshot(self) -> Dict[str, Any]:
        """Return current + initial behaviors and level name for the cheat-mode API."""
        return {
            "level_name": self.current_level_name or "",
            "behaviors": copy.deepcopy(self.current_behaviors),
            "initial_behaviors": copy.deepcopy(self._initial_behaviors),
        }

    # ------------------------------------------------------------------
    # State Access
    # ------------------------------------------------------------------

    def get_render_data(self) -> Dict[str, Any]:
        """Return current state in a shape suitable for rendering / API."""
        template = self.current_level_template() or {}
        raw_style = template.get("SpriteStyle") if isinstance(template, dict) else ""
        return {
            "level_name": self.current_level_name,
            "objects": self.current_objects,
            "grid": self.current_grid,
            "states": self.current_states,
            "player_instructions": self._level_player_instructions,
            "recompute_enabled": recompute_enabled(template if isinstance(template, dict) else None),
            "sprite_style": raw_style.strip() if isinstance(raw_style, str) else "",
        }

    def start_run(self, starting_level: Optional[str] = None) -> str:
        """Initialize a new run on the default (or caller-specified) starting level."""
        initial_level = starting_level or "01_treasure_dungeon"
        self.load_level(initial_level, trigger="start")
        self._restore_start_body()
        self.persistent_player_data.clear()
        self.persistent_player_behaviors.clear()
        self._saved_room_states.clear()
        self.last_player_input = ""

        # Return the initial prompt for this run
        return self.build_initial_prompt()

    def _restore_start_body(self) -> None:
        """A direct start in a later room that defines no player body (its body normally arrives
        through PersistencyKeys) gets the body of its dungeon's entrypoint, on the grid if the
        entrypoint's body is. Nothing happens when the room already has a body."""
        from ..domain.players import level_body_key, player_body_keys
        from ..levels.dungeon import dungeon_entrypoints, merge_levels

        if player_body_keys(self.current_objects, on_grid_only=False):
            return
        levels = merge_levels(
            {n: self.level_repo.get_level(n) or {} for n in self.level_repo.list_levels()},
            self.get_registered_levels(),
        )
        for entry in dungeon_entrypoints(self.current_level_name or "", levels):
            source = levels.get(entry) or {}
            key = level_body_key(source.get("Objects"))
            body = (source.get("Objects") or {}).get(key) if key else None
            if not isinstance(body, dict):
                continue
            self.current_objects[key] = copy.deepcopy(body)
            if "state" in body:
                self.current_states[key] = body["state"]
            on_grid = any(
                isinstance(cell, str) and key in [part.strip() for part in cell.split(";")]
                for row in self.current_grid if isinstance(row, list) for cell in row
            )
            if body.get("in_grid") is not False and not on_grid:
                self._place_body_on_first_floor(key)
            return

    def _place_body_on_first_floor(self, key: str) -> None:
        for y, row in enumerate(self.current_grid):
            if not isinstance(row, list):
                continue
            for x, cell in enumerate(row):
                if isinstance(cell, str) and "Floor" in [part.strip() for part in cell.split(";")]:
                    row[x] = f"{cell};{key}" if cell.strip() else key
                    return

    def get_and_clear_initial_message(self) -> str:
        """Mimic original behavior for showing intro text on level load."""
        if not self.current_level_name:
            return ""
        msg = self._initial_message_cache.get(self.current_level_name, "")
        if msg:
            self._initial_message_cache[self.current_level_name] = ""
        return msg

    def get_level_initial_message(self, level_name: Optional[str] = None) -> str:
        """Return the designed intro for a level from its template.

        This is the room's InitialMessage, not MessageToNewLevel (the transition
        handoff). Used when appending the new room's opening text after a move.
        """
        name = self.normalize_level_stem(level_name or self.current_level_name)
        template = self._resolve_level_template(name)
        if not template:
            return ""
        return str(template.get("InitialMessage", "") or "").strip()
