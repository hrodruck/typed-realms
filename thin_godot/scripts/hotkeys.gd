extends RefCounted

## Hotkey prototype: pure logic and storage for the play-screen hotkeys.
##   - Arrow keys move a target tile; the prompt bar shows only its coordinate, in the same
##     "Row: r, Column: c" form a tile click types (0-based, row 0 = top, col 0 = left).
##   - Number keys 1-9 fill the prompt bar with a saved slot text; Enter sends it as usual.
## Slots live in the client (user:// on desktop, localStorage on the web) and persist.

const SLOT_COUNT := 9
const DEFAULT_SLOTS: Array[String] = [
	"Attack the nearest creature",
	"Dodge away from the nearest threat",
	"Hide in the nearest cover",
	"Look around",
	"", "", "", "", "",
]
const DESKTOP_PATH := "user://hotkeys.json"
const WEB_KEY := "pw_hotkeys"

const ARROW_DELTAS := {
	KEY_UP: Vector2i(0, -1),
	KEY_DOWN: Vector2i(0, 1),
	KEY_LEFT: Vector2i(-1, 0),
	KEY_RIGHT: Vector2i(1, 0),
}

## Tests point storage elsewhere (a scratch file / a unique localStorage key).
var desktop_path := DESKTOP_PATH
var web_key := WEB_KEY
var slots: Array[String] = DEFAULT_SLOTS.duplicate()


static func coordinate_text(cell: Vector2i) -> String:
	return "Row: %d, Column: %d" % [cell.y, cell.x]


## The cell written in `text` if the whole bar is exactly one coordinate, else (-1, -1).
static func parse_coordinate(text: String) -> Vector2i:
	var re := RegEx.new()
	re.compile("^Row: (\\d+), Column: (\\d+)$")
	var m := re.search(text.strip_edges())
	if m == null:
		return Vector2i(-1, -1)
	return Vector2i(int(m.get_string(2)), int(m.get_string(1)))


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


## Arrows act while the bar is empty or holds one coordinate.
static func arrows_allowed(bar_text: String) -> bool:
	var t := bar_text.strip_edges()
	return t.is_empty() or parse_coordinate(t).x >= 0


## Numbers act while the bar is empty, holds a coordinate, or holds another slot's text.
func numbers_allowed(bar_text: String) -> bool:
	return arrows_allowed(bar_text) or is_slot_text(bar_text)


## Next target after an arrow press. `current` is (-1, -1) when no target is active: the
## first press only puts the target on the player's tile (or the grid corner if unknown).
static func next_target(current: Vector2i, player: Vector2i, delta: Vector2i, dims: Vector2i) -> Vector2i:
	if dims.x <= 0 or dims.y <= 0:
		return Vector2i(-1, -1)
	var base := current
	if base.x < 0:
		base = player if player.x >= 0 else Vector2i.ZERO
		return Vector2i(clampi(base.x, 0, dims.x - 1), clampi(base.y, 0, dims.y - 1))
	return Vector2i(clampi(base.x + delta.x, 0, dims.x - 1), clampi(base.y + delta.y, 0, dims.y - 1))


## The player is any cell listing PlayerBody among its ";"-separated objects.
static func find_player(grid: Array) -> Vector2i:
	for y in grid.size():
		if not (grid[y] is Array):
			continue
		var row: Array = grid[y]
		for x in row.size():
			for part in str(row[x]).split(";"):
				if part.strip_edges() == "PlayerBody":
					return Vector2i(x, y)
	return Vector2i(-1, -1)


## Hint strip: "↑↓←→ move · 1 Attack the nearest creature · …", skipping empty slots.
func hint_text() -> String:
	var parts: Array[String] = ["↑↓←→ move"]
	for i in SLOT_COUNT:
		var s := slots[i].strip_edges()
		if not s.is_empty():
			parts.append("%d %s" % [i + 1, s])
	return " · ".join(parts)


func reset_to_defaults() -> void:
	slots = DEFAULT_SLOTS.duplicate()


static func normalize(values: Variant) -> Array[String]:
	var out: Array[String] = DEFAULT_SLOTS.duplicate()
	if values is Array:
		for i in mini(SLOT_COUNT, (values as Array).size()):
			out[i] = str((values as Array)[i])
	return out


func load_slots() -> void:
	var raw := ""
	if OS.has_feature("web"):
		var result = JavaScriptBridge.eval("localStorage.getItem(%s)" % JSON.stringify(web_key))
		raw = str(result) if result != null else ""
	elif FileAccess.file_exists(desktop_path):
		raw = FileAccess.get_file_as_string(desktop_path)
	if raw.strip_edges().is_empty():
		slots = DEFAULT_SLOTS.duplicate()
		return
	var parsed = JSON.parse_string(raw)
	if parsed is Dictionary and (parsed as Dictionary).has("slots"):
		slots = normalize((parsed as Dictionary)["slots"])
	else:
		slots = DEFAULT_SLOTS.duplicate()


func save_slots() -> void:
	var raw := JSON.stringify({"slots": slots})
	if OS.has_feature("web"):
		JavaScriptBridge.eval("localStorage.setItem(%s, %s)" % [JSON.stringify(web_key), JSON.stringify(raw)])
		return
	var file := FileAccess.open(desktop_path, FileAccess.WRITE)
	if file:
		file.store_string(raw)
		file.close()
