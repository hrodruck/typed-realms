extends RefCounted

## Hotkey prototype: pure logic and storage for the play-screen hotkeys.
##   - Arrow keys move a target tile; the prompt bar shows its coordinate, in the same
##     "Row: r, Column: c" form a tile click types (0-based, row 0 = top, col 0 = left).
##     After a click on an empty box the bar holds "go to Row: r, Column: c"; arrows keep that prefix.
##   - Number keys 1-9 fill the prompt bar with a saved slot text; Enter sends it as usual.
## Slots live on the server, per seat and per session; this is only an in-memory copy so key
## presses stay instant. Edits go back to the server (http_client.save_hotkeys).

const SLOT_COUNT := 9
## Same defaults as the server (core/api/hotkeys.py), used until the server's copy arrives.
const DEFAULT_SLOTS: Array[String] = [
	"", "",
	"Attack the nearest creature",
	"Dodge away from the nearest threat",
	"Hide in the nearest cover",
	"Look around",
	"", "", "",
]

const ARROW_DELTAS := {
	KEY_UP: Vector2i(0, -1),
	KEY_DOWN: Vector2i(0, 1),
	KEY_LEFT: Vector2i(-1, 0),
	KEY_RIGHT: Vector2i(1, 0),
}

var slots: Array[String] = DEFAULT_SLOTS.duplicate()


static func coordinate_text(cell: Vector2i) -> String:
	return "Row: %d, Column: %d" % [cell.y, cell.x]


static func go_to_text(cell: Vector2i) -> String:
	return "go to " + coordinate_text(cell)


## The cell written in `text` if the whole bar is exactly one coordinate, else (-1, -1).
static func parse_coordinate(text: String) -> Vector2i:
	var re := RegEx.new()
	re.compile("^Row: (\\d+), Column: (\\d+)$")
	var m := re.search(text.strip_edges())
	if m == null:
		return Vector2i(-1, -1)
	return Vector2i(int(m.get_string(2)), int(m.get_string(1)))


## True when the whole bar is "go to Row: r, Column: c".
static func is_go_to_form(text: String) -> bool:
	var t := text.strip_edges()
	return t.begins_with("go to ") and parse_coordinate(t.substr(6)).x >= 0


## The cell in a bare coordinate or in the "go to" form, else (-1, -1).
static func parse_target(text: String) -> Vector2i:
	var t := text.strip_edges()
	var cell := parse_coordinate(t)
	if cell.x >= 0:
		return cell
	if t.begins_with("go to "):
		return parse_coordinate(t.substr(6))
	return Vector2i(-1, -1)


## True when the bar still shows `cell` as a bare coordinate or as the "go to" form.
static func bar_shows_target(bar_text: String, cell: Vector2i) -> bool:
	if cell.x < 0:
		return false
	var t := bar_text.strip_edges()
	return t == coordinate_text(cell) or t == go_to_text(cell)


static func arrow_delta(keycode: int) -> Vector2i:
	return ARROW_DELTAS.get(keycode, Vector2i.ZERO)


## 1-9 for the plain digit keys (top row or keypad), else 0.
static func digit_slot(keycode: int) -> int:
	if keycode >= KEY_1 and keycode <= KEY_9:
		return keycode - KEY_1 + 1
	if keycode >= KEY_KP_1 and keycode <= KEY_KP_9:
		return keycode - KEY_KP_1 + 1
	return 0


func slot_text(slot: int) -> String:
	if slot < 1 or slot > SLOT_COUNT:
		return ""
	return slots[slot - 1]


## True when the bar holds the text of some non-empty slot (so another number may swap it).
func is_slot_text(text: String) -> bool:
	var t := text.strip_edges()
	if t.is_empty():
		return false
	for s in slots:
		if not s.strip_edges().is_empty() and s.strip_edges() == t:
			return true
	return false


## Arrows act while the bar is empty, holds one coordinate, or holds the "go to" form.
static func arrows_allowed(bar_text: String) -> bool:
	var t := bar_text.strip_edges()
	return t.is_empty() or parse_target(t).x >= 0


## Numbers act while the bar is empty, holds a coordinate, or holds another slot's text.
func numbers_allowed(bar_text: String) -> bool:
	return arrows_allowed(bar_text) or is_slot_text(bar_text)


## Next target after an arrow press. `current` is (-1, -1) when no target is active: the
## first press selects the neighboring tile of the player in that direction (or of the grid
## corner if the player is unknown), clamped to the grid.
static func next_target(current: Vector2i, player: Vector2i, delta: Vector2i, dims: Vector2i) -> Vector2i:
	if dims.x <= 0 or dims.y <= 0:
		return Vector2i(-1, -1)
	var base := current
	if base.x < 0:
		base = player if player.x >= 0 else Vector2i.ZERO
	return Vector2i(clampi(base.x + delta.x, 0, dims.x - 1), clampi(base.y + delta.y, 0, dims.y - 1))


## The player is the cell listing their body (found by ControlledBy; PlayerBody in older levels)
## among its ";"-separated objects.
static func find_player(grid: Array, body: String = "PlayerBody") -> Vector2i:
	for y in grid.size():
		if not (grid[y] is Array):
			continue
		var row: Array = grid[y]
		for x in row.size():
			for part in str(row[x]).split(";"):
				if part.strip_edges() == body:
					return Vector2i(x, y)
	return Vector2i(-1, -1)


func reset_to_defaults() -> void:
	slots = DEFAULT_SLOTS.duplicate()


static func normalize(values: Variant) -> Array[String]:
	var out: Array[String] = DEFAULT_SLOTS.duplicate()
	if values is Array:
		for i in mini(SLOT_COUNT, (values as Array).size()):
			out[i] = str((values as Array)[i])
	return out


## The server's copy for this seat (sent with every state and after an edit). False when the value
## is not a nine-slot list (e.g. a state without a seat), so the current copy stays.
func apply_server_slots(values: Variant) -> bool:
	if not (values is Array) or (values as Array).size() != SLOT_COUNT:
		return false
	slots = normalize(values)
	return true
