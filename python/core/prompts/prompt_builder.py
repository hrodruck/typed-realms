import json
import os
import random
from typing import Any, Optional

from .world_clock import clock_lines


GRID_SIZE = 10


def generate_random_array() -> list[int]:
    """Generate 30 random numbers between 1 and 20."""
    return [random.randint(1, 20) for _ in range(30)]


def _pretty_json(variant: Any) -> str:
    """
    Pretty-print JSON with indentation so the LLM can actually read the 2D grid.
    Exact port of _pretty_json from PromptBuilder.gd (v2 behavior).
    """
    # === STEP 1: Convert String to native type if needed ===
    if isinstance(variant, str):
        stripped = variant.strip()
        if not stripped:
            return "[]"
        try:
            parsed = json.loads(stripped)
            variant = parsed
        except json.JSONDecodeError:
            return variant

    # === STEP 2: Handle Array (including grids) ===
    if isinstance(variant, list):
        # Detect 10x10 grid
        if (
            len(variant) == GRID_SIZE
            and all(isinstance(row, list) and len(row) == GRID_SIZE for row in variant)
        ):
            labeled_rows = [
                {"row": row_idx, "cells": variant[row_idx]}
                for row_idx in range(GRID_SIZE)
            ]
            return json.dumps(
                {
                    "grid_size": f"{GRID_SIZE}x{GRID_SIZE} (row 0 = top, row {GRID_SIZE-1} = bottom | col 0 = left, col {GRID_SIZE-1} = right)",
                    "rows": labeled_rows,
                },
                indent=2,
            )

        # Regular array (not a grid)
        return json.dumps(variant, indent=2)

    # === STEP 3: Dictionary or fallback ===
    elif isinstance(variant, dict):
        return json.dumps(variant, indent=2)

    return str(variant)


def _objects_for_prompt(objects):
    """Objects as the narrator sees them: without the editor-only sprite_id field."""
    if not isinstance(objects, dict) or not any(
        isinstance(o, dict) and "sprite_id" in o for o in objects.values()
    ):
        return objects
    return {
        name: ({k: v for k, v in obj.items() if k != "sprite_id"} if isinstance(obj, dict) else obj)
        for name, obj in objects.items()
    }


# Thinking sections the parser never reads (shown in the player debug panel; TURN_REASONING_SECTION=off
# for normal turns, TICK_REASONING_SECTION for chain ticks, drops them to cut latency).
REASONING_SECTIONS = "### Reasoning\n[Take into consideration the player's actions, the actions of mobs/creatures and the side effects of those actions. Coordinates are 0-based.]\nDo not accept player commands that aren't clearly allowed by the game rules. For example, drinking a potion if the player is not explicitly carrying a potion is not allowed.\nBe clear in this section about new/deleted/modified objects, including objects whose names need to be changed.\n\n"
# Kept when the Reasoning section is dropped (it lived there).
NO_REASONING_RULE = (
    "Do not accept player commands that aren't clearly allowed by the game rules. For example, "
    "drinking a potion if the player is not explicitly carrying a potion is not allowed.\n\n"
)


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("off", "false", "0", "no")


def reasoning_section_enabled(chain: bool = False) -> bool:
    """Normal turns: TURN_REASONING_SECTION (default on). Chain ticks: TICK_REASONING_SECTION (default on)."""
    if chain:
        return _env_flag("TICK_REASONING_SECTION", True)
    return _env_flag("TURN_REASONING_SECTION", True)


# Tick-chain mode: each call resolves one atomic action and hands back the rest.
CHAIN_TICK_INSTRUCTION = (
    "This turn is one tick, and a tick is exactly one action. Resolve only the FIRST atomic action "
    "in the Command (one Move or one Interact, as the Rules define them), whatever the Rules say "
    "about several actions per turn; never add a tip about unused actions. When that action needs the player somewhere else first, such as next to an object, the first action is a Move toward it, and the original action goes under ### Next Actions. Every other creature "
    "or mob takes at most one action during the tick. Under ### Next Actions, list only the remaining steps the player's Command explicitly asked for, in short plain player-facing words. Something the player only talks about, wonders about or supposes is not a step. Never invent new steps or workarounds, and never include rules, checks, or hidden details. Leave ### Next Actions empty when the Command is done, or when this tick hits a new obstacle, warning, threat, failure, or damage (unless the player explicitly asked to keep retrying). Leaving the room does not end them.\n\n"
)

# Fixed-tick mode: the chain's one-action rule would contradict a tick that holds several actions,
# so it is replaced. How many actions fit in a tick is set by the room's Rules.
FIXED_TICK_INSTRUCTION = (
    "This turn is one fixed tick of 3 seconds. Resolve the whole Command for this tick, as far as the "
    "Rules allow actions in one tick, and let the rest of the world act alongside it as the Rules say. "
    "When an action needs the player somewhere else first, such as next to an object, move toward it "
    "first, then do the action in the same tick if the Rules still allow; anything left goes under "
    "### Next Actions. Under ### Next Actions, list only the remaining steps the player's Command "
    "explicitly asked for, in short plain player-facing words. Something the player only talks about, "
    "wonders about or supposes is not a step. Never invent new steps or workarounds, and never include "
    "rules, checks, or hidden details. If the player asked for a repeated action, keep that full request "
    "under ### Next Actions while it is unfinished. Leave ### Next Actions empty when the Command is done or impossible, or when "
    "this tick hits a new obstacle, warning, threat, failure, or damage (unless the player explicitly "
    "asked to keep going or keep retrying, including asking to continue until a stated end). Leaving the room does not end them.\n\n"
)

NEXT_ACTIONS_SECTION = """### Next Actions
[The rest of the Command still to do after this tick, as plain text, or empty.]

"""

REACTION_WINDOW_SECTION = """### Reaction Window
[How many seconds the player has to type before the next tick. One whole number, or empty. When the Rules set that number, write it here.]

"""

CHAIN_NEXT_ACTIONS_SECTION = NEXT_ACTIONS_SECTION + REACTION_WINDOW_SECTION

# Router call: the same turn prompt plus this, so a simple tick is fully resolved in one call.
# To escalate, the reply is exactly True (the early cut relies on that). When to escalate is in the room's Routing rule.
ROUTER_INSTRUCTION = """
Before answering, decide: resolve this tick yourself, or escalate it to a better model. Follow this room's Routing rule; when it lists the action as clear, resolve it. To escalate, return only: True
"""

# Arrival call: after a room transition, the destination room answers one turn that places
# the player. Same format as a normal turn, plus the carried context from the previous room.
ARRIVAL_COMMAND = "(none: the player just arrived in this room; see ARRIVAL below)"

EVENT_ARRIVAL_COMMAND = "(none: something arrived in this room from elsewhere; see ARRIVAL below)"

ARRIVAL_RETRY_NOTE = (
    "\nYour previous answer could not be used: {problem}. Answer again in the exact format above, "
    "with every carried object that is in_grid placed on the Grid.\n"
)


def build_arrival_prompt(level_data: dict, carried_message: str, persistency_keys: list,
                         initial_message: str, revisit: bool,
                         previous_level_id: Optional[str] = None,
                         shared_room: bool = False,
                         event: bool = False,
                         world_clock: Optional[dict] = None) -> str:
    """Turn prompt for the destination room (saved state or template, carried data merged in)
    with the previous room's MessageToNewLevel and the room's opening text appended.

    previous_level_id is the level the player just left. When it is unknown, the ARRIVAL
    section does not say where they came from.
    shared_room asks for a Grid Delta so other occupants already in the room stay put.
    event=True is a non-player arrival or a pure cross-room signal.
    """
    command = EVENT_ARRIVAL_COMMAND if event else ARRIVAL_COMMAND
    tick_line, gap_line = clock_lines(world_clock, arrival=True)
    prompt = build_turn_prompt_v2(
        level_data, command, chain=False, reasoning=None, reaction_window=True,
        persistent=bool(level_data.get("persistent_shared_room")),
        clock_line=tick_line,
    )
    visit = "a return visit: the room is as they left it" if revisit else "their first visit"
    keys = ", ".join(str(k) for k in persistency_keys) or "none"
    origin = (previous_level_id or "").strip()
    came_from = ""
    if origin and event:
        came_from = (
            f"This came from '{origin}'. "
        )
    elif origin:
        came_from = (
            f"The player came from '{origin}'. "
            f"Place the player at the exit that leads back to '{origin}'. "
        )
    if shared_room and event:
        grid_rule = (
            "On this turn return ### Grid Delta for only the cells that change. Anything that arrived is "
            "not yet on the Grid: place what belongs on the Grid. If the doorway or arrival tile is occupied, "
            "place the arriver on a nearby open tile. Do not move, remove, rewrite, or relocate any player "
            "already in this room; leave those players on their current tiles. Do not return a Full Grid."
        )
    elif shared_room:
        grid_rule = (
            "On this turn return ### Grid Delta for only the cells that change. The arriving player is "
            "not yet on the Grid: place them, and anything they brought that belongs on the Grid. If the "
            "doorway or arrival tile is occupied, place the arriver on a nearby open tile. Do not move, "
            "remove, rewrite, or relocate any other player already in this room; leave those players on "
            "their current tiles. Do not return a Full Grid."
        )
    else:
        grid_rule = (
            "On this turn the Grid is returned whole, not as a delta: leave ### Grid Delta as {} and, "
            "inside the response after ### Ending Status, add a section \"### Full Grid\": a JSON array of "
            "every row of the Grid, each row an array of cell strings, with the same number of rows and "
            "columns as the Grid above. Every cell is a string of object names joined by \";\", written out "
            "even when unchanged."
        )
    if event:
        arrival_rule = (
            f"This turn is an arrival or cross-room event from another room ({visit}), not a player action. "
            f"{came_from}The carried context may describe things that physically arrived, an event "
            "reaching this room, or both. "
            + (f"Place what physically arrived at the exit that leads back to '{origin}', "
               if origin else "Place what physically arrived at the exit it came through, ")
            + "and remove any other copy of it from the Grid. An event is happening here now, across the "
            "whole room: apply it at full strength and update every object it affects, as the Rules say. "
            "Exit names, directions and coordinates in the carried context "
            "describe the room it left, not this one. Describe exits and objects from their current states, "
            "which take precedence over the opening text. The previous room's message is newer than this "
            "room's saved state; trust it. Apply whatever the Rules say happens on arrival or from this "
            "event. In Player View, describe what happens in this room in your own words; the opening text "
            "is only a source of facts. If the reaction sends an object or NPC through an exit or carries a "
            "signal onward, report it in Transitions; otherwise leave Transitions as []. "
            "Set \"Continue\": true only while an off-screen reaction in this room is still in motion "
            "(such as an NPC still walking toward an exit) and needs another tick; otherwise leave "
            "\"Continue\": false. Do NOT show the carried context to the player."
        )
    else:
        arrival_rule = (
            f"This turn is the player's arrival from another room ({visit}), not an action. {came_from}"
            "Use the carried context to place the player, and anything they brought that belongs on the Grid, "
            "where they enter; remove any other copy of them from the Grid. Exit names, directions and "
            "coordinates in the carried context and the player's state describe the room they left, not this "
            "one. Describe exits and objects from their current states, which take precedence over the opening "
            "text. The previous room's message is newer than this room's saved state; trust it. Apply whatever "
            "the Rules say happens on arrival. In Player View, describe the arrival in your own words, "
            "continuing from how the player left; the opening text is only a source of facts. Leave NewLevel "
            "empty. Do NOT show the carried context to the player."
        )
    if gap_line:
        arrival_rule = gap_line + "\n" + arrival_rule
    arrival = prompt + f"""
### CARRIED CONTEXT FROM PREVIOUS LEVEL:
{carried_message or "(none)"}
Carried over (PersistencyKeys): {keys}. Their objects and rules are already in the Data above.

### ROOM'S OPENING TEXT:
{initial_message or "(none)"}

### ARRIVAL
{arrival_rule}

{grid_rule}
"""
    if one_tool_3_enabled(level_data):
        arrival = as_one_tool_3_json_prompt(arrival)
    return arrival


def _ending_status_block(persistent: bool) -> str:
    """Ending Status JSON and rules. Persistent rooms report independent Transitions."""
    if persistent:
        return """### Ending Status
Return a JSON object:
{
  "HasEnded": bool,
  "HasWon": bool,
  "HasLost": bool,
  "EndedPlayers": [] or body keys whose run ended this tick,
  "Transitions": [ {"TargetLevel": "", "PersistencyKeys": [], "MessageToNewLevel": ""}, ... ]
}
- `HasEnded` is true only if every remaining player's run in this room ended; `HasWon`/`HasLost` can only be true when `HasEnded` is true.
- `EndedPlayers` lists this room's actual body keys whose run ended this tick. Use `[]` when nobody's run ended.
- `Transitions` is `[]` when nothing leaves this room and no cross-room signal is sent this tick.
- Add one entry for each player who leaves, even when several leave for the same room.
- Add one entry when a non-player object or NPC leaves through an exit. Its `PersistencyKeys` lists that object's keys and anything it carries, with no player body.
- Add one entry with empty PersistencyKeys and a filled MessageToNewLevel when an event in this room would be noticed in an adjacent room through an exit (such as a loud sound, visible smoke or light, or a tremor), without sending an object.
- In each entry, `TargetLevel` is the exact stem of the destination room.
- Each player entry's `PersistencyKeys` holds only that player's body key, that player's Inventory key (even if empty), and what that player carries (allies, carried instances, ongoing effects, and the governing Rules key for any carried item or mechanic).
- Always fill each entry's `MessageToNewLevel`: for a player, name which `PersistencyKeys` entry is that player (this room's actual body key) and describe how they left in this room's terms, including the exit used; for a non-player exit or a signal, describe what left or what happened in this room's terms. Do not say where they stand in the next room.
- In `Grid Delta`, move each leaving player or object to or next to the exit they crossed.
- Players with no entry stay in this room.
- `PersistencyKeys` may only use `Rules` keys and `Object Names` in Data."""
    return """### Ending Status
Return a JSON object:
{
  "HasEnded": bool,
  "HasWon": bool,
  "HasLost": bool,
  "NewLevel": "" or exact level stem (no .json), e.g. "level_goblin_v2",
  "PersistencyKeys": ["PlayerBody", "Inventory", ...] or [],
  "MessageToNewLevel": string
}
- `HasEnded` is true only if the whole game ended (not a level transition); `HasWon`/`HasLost` can only be true when `HasEnded` is true.
- When `NewLevel` is empty, `PersistencyKeys` is `[]` and `MessageToNewLevel` is `""`.
- When `NewLevel` is non-empty:
  - Always fill `MessageToNewLevel`. Name which `PersistencyKeys` entry is the player (this level's actual body key).
  - Always include that body key and that player's Inventory key, even if `Inventory.state` is empty.
  - Also include allied creatures, carried instances, ongoing effects, and the governing Rules key for any carried item or mechanic.
  - `PersistencyKeys` may only use `Rules` keys and `Object Names` in Data.
  - Describe how the player left in this room's terms, including the exit used. Do not say where they stand in the next room.
  - Departure state: in `Grid Delta`, remove the player's object from its old cell and place it at or adjacent to the exit tile; include the player's actual object key (`z_index`, `state`, `sprite_description`) in `Optional Object Updates` so this room's saved state reflects the exit if the player returns."""



MOVES_GUIDANCE = (
    "moves\n"
    "[Use moves to relocate objects: a list of {\"object\": \"<key>\", \"to\": [row, col]}. "
    "You decide whether the path is walkable and choose the destination; the engine places the "
    "object on that cell. Use grid_delta for other cell changes, such as spawning or terrain. "
    "Use [] when nothing is relocated. Cells changed by moves are handled by the engine; never repeat them in grid_delta.]\n"
)

_JSON_SECTION_NAMES = (
    ("### Optional Object Updates", "object_updates"),
    ("### Player View", "player_view"),
    ("### Grid Delta", "grid_delta"),
    ("### Ending Status", "ending_status"),
    ("### Next Actions", "next_actions"),
    ("### Reaction Window", "reaction_window"),
    ("### Full Grid", "full_grid"),
    ("### Reasoning", "reasoning"),
    ("Optional Object Updates", "object_updates"),
    ("Grid Delta", "grid_delta"),
    ("Ending Status", "ending_status"),
    ("Next Actions", "next_actions"),
    ("Reaction Window", "reaction_window"),
    ("Full Grid", "full_grid"),
    ("Player View", "player_view"),
)


def one_tool_3_enabled(level_data: Optional[dict]) -> bool:
    """True when this room opted into the One Tool 3 reply format."""
    return isinstance(level_data, dict) and level_data.get("one_tool_3") is True


def as_one_tool_3_json_prompt(prompt: str) -> str:
    """Rewrite a header-format turn prompt as the One Tool 3 JSON reply format.

    The static instructions stay first. Section guidance is kept and only the
    section names become snake_case keys. moves is inserted before grid_delta.
    """
    prompt = prompt.replace(
        "Respond **ONLY** inside <response> ... </response> using the exact headers below.",
        "Respond **ONLY** with one JSON object using the exact keys below. "
        "A fenced json block around the object is allowed.",
        1,
    )
    prompt = prompt.replace(
        "<response>\n### Player View\n",
        "Reply with one JSON object. Keys:\nplayer_view\n",
        1,
    )
    prompt = prompt.replace(
        "### Grid Delta\n",
        MOVES_GUIDANCE + "\ngrid_delta\n",
        1,
    )
    prompt = prompt.replace("\n</response>\n", "\n", 1)
    prompt = prompt.replace(
        "Any ### section listed here belongs inside <response> ... </response>, after ### Ending Status:",
        "Any key listed here belongs in the same JSON object:",
    )
    for old, new in _JSON_SECTION_NAMES:
        prompt = prompt.replace(old, new)
    return prompt


def build_turn_prompt_v2(
    level_data: dict, player_input: str, chain: bool = False, reasoning: Optional[bool] = None,
    reaction_window: Optional[bool] = None, persistent: Optional[bool] = None,
    clock_line: str = "", fixed_tick: bool = False,
) -> str:
    """
    V2 VERSION: For levels using Objects + Grid format.

    Layout is prefix-cache friendly: static instructions, then stable Rules,
    then per-turn data (Objects / Grid / Command / RandomData last).

    reasoning=False drops the debug-only thinking sections (None: reasoning_section_enabled(chain)).
    chain=True asks for one tick (first atomic action) plus ### Next Actions. The tick router
    appends ROUTER_INSTRUCTION to this prompt, so router and solver share the cached prefix.
    reaction_window asks for ### Reaction Window (None: same as chain). Arrivals ask for it
    without the chain's Next Actions section.
    """
    random_data = generate_random_array()

    # v2: legend names come from Objects keys
    object_names: list[str] = []
    if "objects" in level_data:
        object_names = list(level_data["objects"].keys())

    # Pretty-print the grid
    raw_grid = level_data.get("keyed_level") or level_data.get("grid", [])
    pretty_grid = _pretty_json(raw_grid)

    if reasoning is None:
        reasoning = reasoning_section_enabled(chain)
    if reaction_window is None:
        reaction_window = chain
    if persistent is None:
        persistent = bool(level_data.get("persistent_shared_room"))
    ending_status = _ending_status_block(bool(persistent))
    # Mode-specific parts (reasoning, tick-chain rules, Next Actions, Reaction Window) go after
    # RandomData, so tick and arrival prompts share one prefix through the static rules and Data.
    mode_tail = (REASONING_SECTIONS if reasoning else NO_REASONING_RULE)
    mode_tail += REACTION_WINDOW_SECTION if reaction_window else ""
    mode_tail += ((FIXED_TICK_INSTRUCTION if fixed_tick else CHAIN_TICK_INSTRUCTION) + NEXT_ACTIONS_SECTION) if chain else ""
    if mode_tail.strip():
        mode_tail = (
            "\nAdditional instructions and response sections for this call. Any ### section listed "
            "here belongs inside <response> ... </response>, after ### Ending Status:\n" + mode_tail
        )

    prompt = f"""You are a fast, strict roguelike state updater. Respond **ONLY** inside <response> ... </response> using the exact headers below.

The player may type commands in any language. Accept those commands. Keep every JSON key, object id, state string (including RigidBody, ControlledBy, and Class: names), Behavior text, PersistencyKeys, and sprite_description in English. sprite_description is used for sprite generation and caching, so it stays English even when Player View is later shown in another language. Magic chant domain words count in any language.

<response>
### Player View
[Be concise: keep each response to two or three short sentences, describing only what is noteworthy; a routine action such as walking is barely more than "You move." When the player looks, examines, searches, or asks, describe fully, but still briefly. Do not recap what they already know. Mention a sense only when it carries game information (a sound behind a door, a smell of gas). No mood padding. Avoid revealing information the in-game character would not know, such as a hidden item or creature. Every time the character gets wounded, mention their new HP value. If they acquired or lost items, state it clearly at the end of the section. Example: "You now have: pebble, tinderbox" or "You no longer have: shield"]

### Optional Object Updates
Return a **valid JSON object** (not markdown, not bullet points). Example format:
{{
  "PlayerBody": {{
	"z_index": 500,
	"in_grid": true,
	"state": "Healthy warrior (20 health)",
	"sprite_description": "armored adventurer with flowing red cape"
  }},
  ...
}}
Each entry must have: z_index (higher = on top), in_grid (bool), state (current condition), and sprite_description (visual only — UPDATE if appearance changed!). State should be concise: what matters for play. Sprite description shows only the lasting visible look, never wounds, blood, injuries, death or corpses (a defeated creature looks knocked out); keep health, wounds and death in state. A sprite description never names another object, even when the pose involves one: write 'crouched low, eyes shut', not 'crouched behind a crate'. Each sprite description shows one core object as it looks on a single tile, never the place or scene around it. Description should NOT mention any game term like "hp". Use exact object name as key.
Only include objects that changed or need to be updated. Remember to update inventory when needed.
To remove an object entirely (it no longer exists), give it the value null, e.g. "Goblin_3": null; it then leaves every Grid cell too.
An object is a player's body when its state says ControlledBy that player.

### Grid Delta
[JSON object with ONLY the cells whose content changed this turn. Use string keys in "row,col" format (0-based, e.g. "3,5" for row 3, column 5). Value is the new cell string using object names (e.g. "Floor;PlayerBody" or "Wall;Goblin_3"). 

Only include cells that actually changed. If no changes to the grid this turn, return an empty object {{}} 

Example:
{{
  "4,2": "Floor;PlayerBody",
  "7,8": "Wall"
}}

{ending_status}
</response>

A player can take an open or unlocked exit from the exit tile itself or from any Chebyshev-adjacent tile (distance <= 1, including diagonals).

Data:
- Rules: {level_data.get("behaviors", "{}")}
- Object Names: {object_names}
- Objects: {json.dumps(_objects_for_prompt(level_data.get("objects", {})))}
- Grid (pretty-printed with indentation for easy reading):
{pretty_grid}
- Command: {player_input}
- RandomData: {json.dumps(random_data)}
""" + mode_tail

    if one_tool_3_enabled(level_data):
        prompt = as_one_tool_3_json_prompt(prompt)

    if clock_line:
        prompt += clock_line + "\n"
    feedback_text = level_data.get("player_feedback", "")
    if feedback_text:
        prompt += f"Player wants this to be part of the game rules: {feedback_text}\n\n Treat it as a new SPECIFIC game rule, overriding other rules."

    return prompt
