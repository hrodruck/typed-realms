"""
ResponseParser (v2 only) - Ported from legacy Godot ResponseParser.gd

Focuses exclusively on the modern Objects + Grid format.
Removes all v1 / legacy 4-digit code / LegendMd paths.
"""

import json
import re
from typing import Any

from core.engine.state_apply import apply_ending_status, apply_object_updates, remove_token_from_grid, teleport_token
from core.parser.rich_text import strip_markup


class ResponseParser:
    """Parses LLM responses for the v2 (Objects + Grid) game format."""

    RESPONSE_BEGIN = "<response>"
    RESPONSE_END = "</response>"

    # Section headers (exact match to what the prompts ask for)
    SECTION_DATA_INTERPRETATION = "Data Interpretation"
    SECTION_REASONING = "Reasoning"
    SECTION_PLAYER_VIEW = "Player View"
    SECTION_SPRITE_APPEARANCE_CHECK = "Sprite Appearance Check"
    SECTION_OPTIONAL_OBJECT_UPDATES = "Optional Object Updates"
    SECTION_GRID_REASONING = "Grid Reasoning"
    SECTION_GRID_DELTA = "Grid Delta"
    SECTION_ENDING_STATUS = "Ending Status"
    SECTION_NEXT_ACTIONS = "Next Actions"  # tick-chain mode only

    def _merged_response_content(self, response_text: str) -> str:
        """Inner simulator text from every <response> block, in order.

        Zero or one block keeps the historical slice (from the first <response>, or
        the start of the text, up to the first </response> or the end). Extra blocks
        are concatenated so a reply split across tags still yields every section.
        An unclosed trailing <response> is kept through the end of the text.
        """
        text = response_text or ""
        begin = self.RESPONSE_BEGIN
        end = self.RESPONSE_END
        if begin not in text:
            end_idx = text.find(end)
            return text if end_idx == -1 else text[:end_idx]

        chunks: list[str] = []
        pos = 0
        while True:
            begin_idx = text.find(begin, pos)
            if begin_idx == -1:
                break
            end_idx = text.find(end, begin_idx + len(begin))
            if end_idx == -1:
                chunks.append(text[begin_idx:])
                break
            chunks.append(text[begin_idx:end_idx])
            pos = end_idx + len(end)
        if len(chunks) == 1:
            return chunks[0]
        return "\n".join(chunks)

    def parse_response_sections(self, response_text: str, json_reply: bool = False) -> dict[str, Any]:
        """
        Split the response into named sections.
        Only handles v2 sections.
        """
        if json_reply:
            return self._parse_json_reply(response_text)

        content = self._merged_response_content(response_text)

        sections: dict[str, Any] = {
            "player_view": "",
            "object_updates": {},
            "grid_delta": {},
            "full_grid": [],  # arrival turns only: the whole Grid instead of a delta
            "ending_status": {},
            "parse_failed": False,
            "raw_reasoning": "",
            "next_actions": "",
            "reaction_window_ms": None,  # tick output: ### Reaction Window in seconds, as ms; None if unset
        }

        # Split on ### headers
        parts = re.split(r"\n###\s*", content)

        for part in parts:
            part = part.strip()
            if not part:
                continue

            lower = part.lower()

            if lower.startswith("player view"):
                view = part.split("\n", 1)[-1].strip() if "\n" in part else ""
                sections["player_view"] = "" if self.is_bare_true(view) else view
            elif lower.startswith("optional object updates"):
                json_text = self._clean_json_section(part)
                sections["object_updates"] = self._safe_parse_json_object(json_text)
            elif lower.startswith("grid delta"):
                json_text = self._clean_json_section(part)
                sections["grid_delta"] = self._safe_parse_json_object(json_text)
            elif lower.startswith("full grid"):
                sections["full_grid"] = self._safe_parse_json_array(self._clean_json_section(part))
            elif lower.startswith("ending status"):
                json_text = self._clean_json_section(part)
                sections["ending_status"] = self._safe_parse_json_object(json_text)
            elif lower.startswith("next actions"):
                body = part.split("\n", 1)[-1].strip() if "\n" in part else ""
                sections["next_actions"] = self._clean_next_actions(body)
            elif lower.startswith("reaction window"):
                sections["reaction_window_ms"] = self._clean_reaction_window(part)
            elif lower.startswith("reasoning") or lower.startswith("data interpretation"):
                sections["raw_reasoning"] = part.split("\n", 1)[-1].strip() if "\n" in part else part

        # A turn with no usable Player View is unreadable: callers must retry or fall back
        # instead of applying an empty no-op tick.
        if not (sections.get("player_view") or "").strip():
            sections["parse_failed"] = True

        return sections



    def _parse_json_reply(self, response_text: str) -> dict[str, Any]:
        """One Tool 3: one JSON object, optionally wrapped in a fenced json block."""
        sections: dict[str, Any] = {
            "player_view": "",
            "object_updates": {},
            "grid_delta": {},
            "full_grid": [],
            "ending_status": {},
            "parse_failed": False,
            "raw_reasoning": "",
            "next_actions": "",
            "reaction_window_ms": None,
            "moves": [],
        }
        text = (response_text or "").strip()
        if self.is_bare_true(text):
            sections["parse_failed"] = True
            return sections
        fenced = re.search(r"```(?:\s*json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
        if fenced:
            text = fenced.group(1).strip()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            sections["parse_failed"] = True
            return sections
        if not isinstance(data, dict):
            sections["parse_failed"] = True
            return sections

        view = data.get("player_view", "")
        if not isinstance(view, str):
            view = "" if view is None else str(view)
        sections["player_view"] = "" if self.is_bare_true(view) else view

        updates = data.get("object_updates", {})
        sections["object_updates"] = updates if isinstance(updates, dict) else {}
        delta = data.get("grid_delta", {})
        sections["grid_delta"] = delta if isinstance(delta, dict) else {}
        ending = data.get("ending_status", {})
        sections["ending_status"] = ending if isinstance(ending, dict) else {}
        full = data.get("full_grid", [])
        sections["full_grid"] = full if isinstance(full, list) else []
        moves = data.get("moves", [])
        sections["moves"] = moves if isinstance(moves, list) else []

        reasoning = data.get("reasoning", "")
        if isinstance(reasoning, str):
            sections["raw_reasoning"] = reasoning
        elif reasoning is not None:
            sections["raw_reasoning"] = json.dumps(reasoning, ensure_ascii=False)

        nxt = data.get("next_actions", "")
        if isinstance(nxt, list):
            nxt = "\n".join(str(x) for x in nxt if str(x).strip())
        elif not isinstance(nxt, str):
            nxt = "" if nxt is None else str(nxt)
        sections["next_actions"] = self._clean_next_actions(nxt)

        if "reaction_window" in data and data.get("reaction_window") is not None:
            rw = data.get("reaction_window")
            if isinstance(rw, bool):
                pass
            elif isinstance(rw, (int, float)):
                sections["reaction_window_ms"] = self._clean_reaction_window(str(int(rw)))
            elif isinstance(rw, str):
                sections["reaction_window_ms"] = self._clean_reaction_window(rw)

        if not (sections.get("player_view") or "").strip():
            sections["parse_failed"] = True
        return sections

    @staticmethod
    def is_bare_true(text: str) -> bool:
        """A Player View whose only content is the escalate token True (ignore light decoration)."""
        s = (text or "").strip()
        for wrap in ("**", "__"):
            if len(s) >= 2 * len(wrap) and s.startswith(wrap) and s.endswith(wrap):
                s = s[len(wrap):-len(wrap)].strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in "*`\"'“”‘’":
            s = s[1:-1].strip()
        if s.endswith("."):
            s = s[:-1].rstrip()
        return s.lower() == "true"


    @staticmethod
    def _streaming_json_player_view(partial: str) -> str:
        """player_view string of a JSON reply that is still arriving."""
        m = re.search(r'"player_view"\s*:\s*"', partial or '')
        if not m:
            return ''
        i = m.end()
        out = []
        while i < len(partial):
            ch = partial[i]
            if ch == '\\':
                if i + 1 >= len(partial):
                    break
                nxt = partial[i + 1]
                out.append({'n': '\n', 't': '\t', '"': '"', '\\': '\\', '/': '/'}.get(nxt, nxt))
                i += 2
                continue
            if ch == '"':
                break
            out.append(ch)
            i += 1
        return ''.join(out)

    @staticmethod
    def streaming_player_view(partial: str, json_reply: bool = False) -> str:
        """Player View text of a reply that is still arriving ("" until its header shows up).

        Stops at the next ### header or </response>; a half-arrived header or tag at the
        end is held back so it never flashes on screen.
        """
        if json_reply:
            return ResponseParser._streaming_json_player_view(partial or "")
        m = re.search(r"###\s*Player View[^\n]*\n", partial or "", re.IGNORECASE)
        if not m:
            return ""
        body = partial[m.end():]
        cut = len(body)
        for stop in ("\n###", "</response>"):
            i = body.find(stop)
            if i != -1:
                cut = min(cut, i)
        body = body[:cut]
        # Hold back a possible start of a header or closing tag.
        for tail in ("\n##", "\n#", "\n", "</response", "</"):
            if body.endswith(tail):
                body = body[: -len(tail)]
                break
        k = body.rfind("<")
        if k != -1 and ">" not in body[k:] and len(body) - k < 12:
            body = body[:k]
        view = body.strip()
        return "" if ResponseParser.is_bare_true(view) else view

    @staticmethod
    def _clean_next_actions(text: str) -> str:
        """Free-text remainder of a chained command; placeholders like "none" or "[]" mean empty."""
        value = (text or "").strip().strip("`").strip()
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1].strip()
        value = value.strip().strip('"').strip()
        if value.lower().rstrip(".") in {"", "none", "empty", "nothing", "n/a", "-", "(empty)", "(none)"}:
            return ""
        # Tag-only leftovers such as "</next>" are not a queued command.
        if value and re.fullmatch(r"(?:</?[A-Za-z][\w:.-]*(?:\s[^<>]*)?/?>\s*)+", value):
            return ""
        return value

    # A whole number below this is seconds. At or above it, the model wrote milliseconds
    # (the old unit): 30000 stays 30 seconds, and is not read as 30000 seconds.
    _REACTION_WINDOW_AS_MS_AT = 1000

    @staticmethod
    def _clean_reaction_window(part: str) -> int | None:
        """Milliseconds from ### Reaction Window, or None when the tick left it empty.

        The model writes seconds ("30" is 30 seconds). A number of 1000 or more is kept as
        milliseconds, so a reply that still says 30000 is not 30000 seconds. The header
        line itself may hold the number. Words like "none" or "empty" mean no window was set.
        """
        text = re.sub(r"^reaction window\b", "", part or "", count=1, flags=re.IGNORECASE).strip()
        if not text:
            return None
        bare = text.strip("`").strip().strip('"').strip()
        if bare.lower().rstrip(".") in {"", "none", "empty", "nothing", "n/a", "-", "(empty)", "(none)", "default"}:
            return None
        match = re.search(r"\d+", bare)
        if not match:
            return None
        value = int(match.group())
        if value >= ResponseParser._REACTION_WINDOW_AS_MS_AT:
            return value
        return value * 1000

    def extract_response_body(self, response_text: str) -> str:
        """Return inner simulator text between <response> and </response> tags (tags omitted)."""
        if not response_text:
            return ""
        merged = self._merged_response_content(response_text)
        return merged.replace(self.RESPONSE_BEGIN, "").replace(self.RESPONSE_END, "").strip()

    def extract_player_view(self, response_text: str) -> str:
        """Extract just the human-visible 'Player View' narrative from a raw Mercury response.

        This is what a human player should see after loading a snapshot,
        rather than the full internal simulator trace.
        """
        if not response_text:
            return ""
        sections = self.parse_response_sections(response_text)
        return sections.get("player_view", "")

    def process_response_data(
        self, level_data: dict, sections: dict
    ) -> dict[str, Any]:
        """
        Apply parsed sections to the current level state (v2 path only).
        """
        # Start from current objects and states
        current_objects: dict = level_data.get("objects", {}).copy()
        if isinstance(current_objects, str):
            try:
                current_objects = json.loads(current_objects) if current_objects.strip() else {}
            except json.JSONDecodeError:
                current_objects = {}

        # Extract states if present (some levels keep a flat states dict)
        current_states: dict = level_data.get("states", {}).copy()
        if isinstance(current_states, str):
            try:
                current_states = json.loads(current_states) if current_states.strip() else {}
            except json.JSONDecodeError:
                current_states = {}

        # === Apply Optional Object Updates ===
        # LLM patches are partial: merge into the existing object so omitted
        # fields (z_index, sprite_description, in_grid, …) are preserved.
        object_updates = sections.get("object_updates", {})
        removed = apply_object_updates(
            current_objects,
            [],
            object_updates,
            states=current_states,
            strip_fn=strip_markup,
            copy_split_fill_cell=True,
            clear_grid_on_delete=False,
        )

        # === Apply Grid Delta ===
        grid = level_data.get("grid", level_data.get("keyed_level", []))
        if isinstance(grid, str):
            try:
                grid = json.loads(grid) if grid.strip() else []
            except json.JSONDecodeError:
                grid = []

        grid_delta = sections.get("grid_delta", {})
        if isinstance(grid_delta, dict):
            for pos, new_value in grid_delta.items():
                try:
                    y, x = map(int, pos.split(","))
                    if 0 <= y < 10 and 0 <= x < 10:
                        if isinstance(grid, list) and len(grid) > y:
                            if isinstance(grid[y], list) and len(grid[y]) > x:
                                grid[y][x] = new_value
                except (ValueError, IndexError):
                    pass

        if (
            isinstance(level_data, dict)
            and level_data.get("one_tool_3") is True
            and isinstance(grid, list)
        ):
            for move in sections.get("moves") or []:
                if not isinstance(move, dict):
                    continue
                obj_key = move.get("object")
                dest = move.get("to")
                if not isinstance(obj_key, str) or not obj_key or obj_key in removed:
                    continue
                if not isinstance(dest, (list, tuple)) or len(dest) != 2:
                    continue
                try:
                    row, col = int(dest[0]), int(dest[1])
                except (TypeError, ValueError):
                    continue
                teleport_token(grid, obj_key, row, col)

        if removed and isinstance(grid, list):
            for obj_name in removed:
                remove_token_from_grid(grid, obj_name, empty_fallback="Floor")

        # === Ending Status ===
        ending = sections.get("ending_status", {})
        has_ended, has_won, has_lost = apply_ending_status(ending)
        new_level = ending.get("NewLevel", "") or ""
        if new_level:
            # Normalize: level files are keyed by stem (no .json). Behavior rules
            # sometimes emit the full filename; strip it so load always succeeds.
            new_level = new_level.replace(".json", "").replace(".JSON", "").strip()
        persistency_keys = ending.get("PersistencyKeys", []) or []
        message_to_new_level = strip_markup(ending.get("MessageToNewLevel", "") or "")
        transitions = self._normalize_transitions(ending, new_level, persistency_keys, message_to_new_level)
        if not new_level and transitions:
            new_level = str(transitions[0].get("target_level") or transitions[0].get("new_level") or "")
            persistency_keys = list(transitions[0].get("persistency_keys") or [])
            message_to_new_level = str(transitions[0].get("message_to_new_level") or "")
        ended_players = ending.get("EndedPlayers", ending.get("ended_players", [])) or []
        if not isinstance(ended_players, list):
            ended_players = []
        ended_players = [str(k) for k in ended_players if isinstance(k, str) and k]
        continue_flag = self._json_bool(ending.get("Continue", ending.get("continue", False)))

        return {
            "current_grid": grid,
            "current_objects": current_objects,
            "current_states": current_states,
            "player_view": sections.get("player_view", ""),
            "has_ended": has_ended,
            "has_won": has_won,
            "has_lost": has_lost,
            "new_level": new_level,
            "persistency_keys": persistency_keys,
            "message_to_new_level": message_to_new_level,
            "transitions": transitions,
            "ended_players": ended_players,
            "continue": continue_flag,
            "raw_reasoning": sections.get("raw_reasoning", ""),
            "removed_objects": removed,
        }

    # --- Helper methods ---

    def _clean_json_section(self, raw: str) -> str:
        """Remove the header and clean the JSON block."""
        # Remove the section title line
        lines = raw.split("\n", 1)
        if len(lines) > 1:
            cleaned = lines[1].strip()
        else:
            cleaned = raw.strip()

        # ```json ... ``` — drop the fence and the language tag, or loads fails.
        fenced = re.search(
            r"```(?:\s*json)?\s*([\s\S]*?)```",
            cleaned,
            flags=re.IGNORECASE,
        )
        if fenced:
            cleaned = fenced.group(1).strip()
        elif cleaned.startswith("```"):
            cleaned = re.sub(
                r"^```(?:\s*json)?\s*", "", cleaned, count=1, flags=re.IGNORECASE
            ).strip()

        # A leftover "json" line in front of the object, with no fence.
        tagged = re.match(r"^json\s*([{\[])", cleaned, flags=re.IGNORECASE)
        if tagged:
            cleaned = cleaned[tagged.start(1) :]

        return cleaned.strip()

    def _json_bool(self, value: Any, default: bool = False) -> bool:
        """Accept a JSON boolean only; omitted or non-boolean values use default."""
        if isinstance(value, bool):
            return value
        return default

    def _normalize_level_stem(self, value: Any) -> str:
        text = str(value or "").replace(".json", "").replace(".JSON", "").strip()
        return text

    def _normalize_transitions(
        self,
        ending: dict,
        new_level: str,
        persistency_keys: list,
        message_to_new_level: str,
    ) -> list:
        """Transitions list from Ending Status. Persistent entries use TargetLevel only.

        A lone top-level NewLevel (solo / non-persistent) still becomes one entry.
        """
        raw = ending.get("Transitions", ending.get("transitions", None))
        entries: list = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                dest = self._normalize_level_stem(item.get("TargetLevel", item.get("target_level", "")))
                if not dest:
                    continue
                keys = item.get("PersistencyKeys", item.get("persistency_keys", [])) or []
                if not isinstance(keys, list):
                    keys = []
                msg = strip_markup(item.get("MessageToNewLevel", item.get("message_to_new_level", "")) or "")
                entries.append({
                    "target_level": dest,
                    "persistency_keys": [k for k in keys if isinstance(k, str) and k],
                    "message_to_new_level": msg,
                })
            return entries
        if new_level:
            keys = persistency_keys if isinstance(persistency_keys, list) else []
            return [{
                "new_level": new_level,
                "persistency_keys": [k for k in keys if isinstance(k, str) and k],
                "message_to_new_level": message_to_new_level,
            }]
        return []

    def _safe_parse_json_object(self, raw: str) -> dict:
        if not raw or not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def _safe_parse_json_array(self, raw: str) -> list:
        if not raw or not raw.strip():
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []
