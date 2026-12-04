import json
import os
import random
from typing import Any, Optional


GRID_SIZE = 10


def generate_random_array() -> list[int]:
    """Generate 10 random numbers between 1 and 20 (same as GDScript version)."""
    return [random.randint(1, 20) for _ in range(10)]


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


def _build_level_prompt_data(level_data: dict) -> str:
    """
    Helper: Build the level data shown to the LLM.
    Exact port of _build_level_prompt_data (v2 path).
    """
    base: dict = {}
    if "data" in level_data:
        base = level_data["data"].copy()

    # v2 priority: use Objects + Grid if present
    if "objects" in level_data:
        obj_val = level_data["objects"]
        if isinstance(obj_val, str):
            try:
                base["Objects"] = json.loads(obj_val) if obj_val.strip() else {}
            except json.JSONDecodeError:
                base["Objects"] = {}
        else:
            base["Objects"] = obj_val

    if "grid" in level_data:
        grid_val = level_data["grid"]
        if isinstance(grid_val, str):
            try:
                base["Grid"] = json.loads(grid_val) if grid_val.strip() else []
            except json.JSONDecodeError:
                base["Grid"] = []
        else:
            base["Grid"] = grid_val

    # Also include current behaviors if present
    if "behaviors" in level_data:
        beh_val = level_data["behaviors"]
        if isinstance(beh_val, str):
            try:
                base["Behaviors"] = json.loads(beh_val) if beh_val.strip() else {}
            except json.JSONDecodeError:
                pass
        else:
            base["Behaviors"] = beh_val

    return json.dumps(base, indent=2)


def build_initial_level_prompt_v2(level_data: dict) -> str:
    """
    V2 VERSION: For initial level generation with Objects + Grid format.
    MUST remain byte-identical to the GDScript version.
    """
    init_prompt = f"""You are a strict JSON-only level generator. Respond with **valid JSON and nothing else**.

Return exactly one of these two formats:

1. Full regeneration:
{{
  "Objects": {{ ... }},           // name → {{ z_index, in_grid, sprite_description, state }}
  "Grid": [10x10 array of name stacks],
  "InitialMessage": "..."       // OPTIONAL - new intro text shown to player
}}

2. Minimal patch (small changes only):
{{
  "Objects": {{ ... }},           // only changed or new objects
  "InitialMessage": "..."       // only if you want to change the intro text
}}

Current level state (Objects + Grid + runtime states):
{_build_level_prompt_data(level_data)}

Rules:
- Object names are the ONLY identifiers (PlayerBody, Goblin_3, MysticFountain, etc.).
- Every object must have: z_index (higher = on top), in_grid (bool), sprite_description (visual only), state (current condition).
- Grid: 10x10 array. Each cell is a string of stacked names separated by ";" (e.g. "Floor;PlayerBody").
- If the carried context only requires small changes, return ONLY the deltas you need.
- Output ONLY the JSON."""

    feedback_text = level_data.get("player_feedback", "")
    if feedback_text:
        init_prompt += f"Player wants this to be part of the game rules: {feedback_text}\n\n Treat it as a new SPECIFIC game rule, overriding other rules."

    carried_msg = level_data.get("carried_message_to_new_level", "")
    if carried_msg:
        init_prompt += f"\n\n### CARRIED CONTEXT FROM PREVIOUS LEVEL:\n{carried_msg}\n\nUse this to adjust spawn position or starting states. Do NOT show this to the player."

    return init_prompt


# Thinking sections the parser never reads (kept for debugging; TURN_REASONING_SECTION=off
# for normal turns, TICK_REASONING_SECTION for chain ticks, drops them to cut latency).
REASONING_SECTIONS = "### Data Interpretation\n[BEFORE reasoning about the command: 1) Scan the Grid to locate the player (look for the player object key or the main character object). 2) Note the positions of all other key objects mentioned in Objects data. 3) Verify the current state of relevant objects. 4) If this turn may trigger a level transition (NewLevel): parse Inventory.state as a JSON array of item strings; for each item, scan Rules for any behavior whose text governs that inventory item (e.g. references the item string and Inventory.state) and note the matching behavior key for PersistencyKeys. State these findings explicitly. Only THEN reason about the player's command and plan your response.]\n\n### Reasoning\n[Take into consideration the player's actions, the actions of mobs/creatures and the side effects of those actions. Coordinates are 0-based.]\nDo not accept player commands that aren't clearly allowed by the game rules. For example, drinking a potion if the player is not explicitly carrying a potion is not allowed.\nBe clear in this section about new/deleted/modified objects, including objects whose names need to be changed.\n\n"
GRID_REASONING_SECTION = '### Grid Reasoning\n[Detailed note on grid/positioning changes. Double-check that the changes make sense.]\n\n'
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
    """Normal turns: TURN_REASONING_SECTION (default on). Chain ticks: TICK_REASONING_SECTION (default off)."""
    if chain:
        return _env_flag("TICK_REASONING_SECTION", False)
    return _env_flag("TURN_REASONING_SECTION", True)


# Tick-chain mode: each call resolves one atomic action and hands back the rest.
CHAIN_TICK_INSTRUCTION = (
    "This turn is one tick, and a tick is exactly one action. Resolve only the FIRST atomic action "
    "in the Command (one Move or one Interact, as the Rules define them), whatever the Rules say "
    "about several actions per turn; never add a tip about unused actions. When that action needs the player somewhere else first, such as next to an object, the first action is a Move toward it, and the original action goes under ### Next Actions. Every other creature "
    "or mob takes at most one action during the tick. Under ### Next Actions put everything the Command still asks for after this tick, every remaining step in order, not just the next step. Leave it empty only when the Command is fully done. Leaving the room does not end them.\n\n"
)

CHAIN_NEXT_ACTIONS_SECTION = """### Next Actions
[The rest of the Command still to do after this tick, as plain text, or empty.]

"""

# Router call: the same turn prompt plus this, so a simple tick is fully resolved in one call.
# To escalate, the reply is exactly True (the early cut relies on that). When to escalate is in the room's Routing rule.
ROUTER_INSTRUCTION = """
Before answering, decide: resolve this tick yourself, or escalate it to a better model. Follow this room's Routing rule; when it lists the action as clear, resolve it. To escalate, return only: True
"""

# Arrival call: after a room transition, the destination room answers one turn that places
# the player. Same format as a normal turn, plus the carried context from the previous room.
ARRIVAL_COMMAND = "(none: the player just arrived in this room; see ARRIVAL below)"

ARRIVAL_RETRY_NOTE = (
    "\nYour previous answer could not be used: {problem}. Answer again in the exact format above, "
    "with every carried object that is in_grid placed on the Grid.\n"
)


def build_arrival_prompt(level_data: dict, carried_message: str, persistency_keys: list,
                         initial_message: str, revisit: bool) -> str:
    """Turn prompt for the destination room (saved state or template, carried data merged in)
    with the previous room's MessageToNewLevel and the room's opening text appended."""
    prompt = build_turn_prompt_v2(level_data, ARRIVAL_COMMAND, chain=False, reasoning=False)
    visit = "a return visit: the room is as they left it" if revisit else "their first visit"
    keys = ", ".join(str(k) for k in persistency_keys) or "none"
    return prompt + f"""
### CARRIED CONTEXT FROM PREVIOUS LEVEL:
{carried_message or "(none)"}
Carried over (PersistencyKeys): {keys}. Their objects and rules are already in the Data above.

### ROOM'S OPENING TEXT:
{initial_message or "(none)"}

### ARRIVAL
This turn is the player's arrival from another room ({visit}), not an action. Use the carried context to place the player, and anything they brought that belongs on the Grid, where they enter; remove any other copy of them from the Grid. Apply whatever the Rules say happens on arrival. In Player View, describe the arrival in your own words, continuing from how the player left; the opening text is only a source of facts. Leave NewLevel empty. Do NOT show the carried context to the player.
"""


def build_turn_prompt_v2(
    level_data: dict, player_input: str, chain: bool = False, reasoning: Optional[bool] = None
) -> str:
    """
    V2 VERSION: For levels using Objects + Grid format.

    Layout is prefix-cache friendly: static instructions, then stable Rules,
    then per-turn data (Objects / Grid / Command / RandomData last).

    reasoning=False drops the debug-only thinking sections (None: reasoning_section_enabled(chain)).
    chain=True asks for one tick (first atomic action) plus ### Next Actions. The tick router
    appends ROUTER_INSTRUCTION to this prompt, so router and solver share the cached prefix.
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
    chain_intro = (CHAIN_TICK_INSTRUCTION if chain else "") + ("" if reasoning else NO_REASONING_RULE)
    chain_next = CHAIN_NEXT_ACTIONS_SECTION if chain else ""
    reasoning_block = REASONING_SECTIONS if reasoning else ""
    grid_reasoning_block = GRID_REASONING_SECTION if reasoning else ""

    prompt = f"""You are a fast, strict roguelike state updater. Respond **ONLY** inside <response> ... </response> using the exact headers below.

{chain_intro}<response>
{reasoning_block}### Player View
[Be concise: describe only what is noteworthy; a routine action such as walking is barely more than "You move." When the player looks, examines, searches, or asks, describe fully. Do not recap what they already know. Mention a sense only when it carries game information (a sound behind a door, a smell of gas). No mood padding. Avoid revealing information the in-game character would not know, such as a hidden item or creature. Every time the character gets wounded, mention their new HP value. If they acquired or lost items, state it clearly at the end of the section. Example: "You now have: pebble, tinderbox" or "You no longer have: shield"]

{chain_next}### Sprite Appearance Check
[For each object in to be updated: does its visual appearance (sprite_description) still match its new state? If an object's state changes significantly (e.g., form change, broken, defeated shown as knocked out), its sprite_description MUST be updated to reflect the new visual appearance. Think carefully: would this object look different now? Update sprite_description if yes. Never add wounds, blood, injuries, death or corpses.]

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
Each entry must have: z_index (higher = on top), in_grid (bool), state (current condition), and sprite_description (visual only — UPDATE if appearance changed!). State should be concise: what matters for play. Sprite description shows only the lasting visible look, never wounds, blood, injuries, death or corpses (a defeated creature looks knocked out); keep health, wounds and death in state. Description should NOT mention any game term like "hp". Use exact object name as key.
Anything eaten, destroyed or used up is gone: in the same turn set its state to say so (0 health if it had health), set in_grid false, and clear it from the Grid.
Only include objects that changed or need to be updated. Remember to update inventory when needed.

{grid_reasoning_block}### Grid Delta
[JSON object with ONLY the cells whose content changed this turn. Use string keys in "row,col" format (0-based, e.g. "3,5" for row 3, column 5). Value is the new cell string using object names (e.g. "Floor;PlayerBody" or "Wall;Goblin_3"). 

Only include cells that actually changed. If no changes to the grid this turn, return an empty object {{}} 

Example:
{{
  "4,2": "Floor;PlayerBody",
  "7,8": "Wall"
}}

### Ending Status
[Return a JSON object like so: 
{{
  "HasEnded": bool,
  "HasWon": bool,
  "HasLost": bool,
  "NewLevel": "" or exact level stem (no .json extension), e.g. "level_goblin_v2",
  "PersistencyKeys": ["PlayerBody", "Inventory", ...] or empty array
  "MessageToNewLevel": string
}}]
- HasEnded should only be true if the game ended as a whole (not just level transition)
- HasWon and HasLost can only be true if HasEnded is true. In this case, pick whether the player won/lost the game.

Rules for PersistencyKeys:
- Should only be populated when there's a NewLevel.
- Always include the key that identifies the player (the exact object name that represents the player character, almost always "PlayerBody" but use whatever this level uses).
- Include "Inventory" whenever the player carries items, keys, or other state that must survive.
- Include allied creatures, important carried items, and ongoing effects.
- CRITICAL: Inventory items and behavior rules are separate. Persisting "Inventory" only carries item name strings in Inventory.state. The next level's simulator will NOT know how those items work unless you also include the governing behavior key from Rules.
- If PlayerBody, Inventory, or any other carried state references or is governed by a mechanic from Rules, you **MUST** also include that behavior key in PersistencyKeys. Parse Inventory.state as a JSON array; for each item string, check Rules for a behavior whose text governs that item — if found, include that behavior key.
- You may only choose keys from the Rules keys and the Object Names listed in Data below.
- When carrying a live instance (Goblin_3, Chest, etc.) also consider its base behavior key (Goblins, Chest, ...) if the next level needs the definition.
- When in doubt, include the behavior key for any referenced mechanic. Omitting it means the next level has no idea how the carried state is supposed to work.
- The model in the *next* level will only see the behaviors you listed here plus that level's own definitions.

Rules for MessageToNewLevel:
- Always fill this field with a single string containing all the info the new level needs to know.
- Always tell the next level what member of the PersistencyKeys array identifies the player (it's not always "PlayerBody"!).
- If you included any behavior keys beyond the player object, briefly describe what ongoing mechanics or effects the player is carrying into the new level.

When NewLevel is non-empty (player is leaving the current room this turn):
- Also emit Grid Delta (and Optional Object Updates if needed) showing the player departing via the relevant exit *in the current room*.
- Locate the exit object (e.g. FloorExit, GroundLevelExit, etc.) from the current Objects/Grid/Behaviors.
- Use Grid Delta to place the player's object (the exact key from PersistencyKeys that identifies the player) at or immediately next to the exit tile. Clean the tile the player is leaving (remove the player object from the old cell).
- In Optional Object Updates, include the player's object key (with z_index, state, sprite_description). Use the player's actual object key from this level's data — do not assume it is "PlayerBody".
- The deltas represent the state of *this* room as the player leaves it. This saved state will be used if/when the player returns to this room.
</response>

Data:
- Rules: {level_data.get("behaviors", "{}")}
- Object Names: {object_names}
- Objects: {json.dumps(_objects_for_prompt(level_data.get("objects", {})))}
- Grid (pretty-printed with indentation for easy reading):
{pretty_grid}
- Command: {player_input}
- RandomData: {json.dumps(random_data)}
"""

    feedback_text = level_data.get("player_feedback", "")
    if feedback_text:
        prompt += f"Player wants this to be part of the game rules: {feedback_text}\n\n Treat it as a new SPECIFIC game rule, overriding other rules."

    return prompt
