extends RefCounted

## Side-by-side change list between two levels, for the assistant's Accept/Undo view.
## Pure logic (no UI), so it is easy to test headlessly.

const FIELDS := ["InitialMessage", "PlayerInstructions", "Entrypoint", "LLM", "TickArrival", "TickSpeculate"]
const MAX_VALUE_CHARS := 600


## Returns an Array of {"section", "item", "before", "after"} (strings; "" means absent).
static func diff(before: Dictionary, after: Dictionary) -> Array:
	var rows: Array = []
	for field in FIELDS:
		var a := _text(before.get(field, ""))
		var b := _text(after.get(field, ""))
		if a != b:
			rows.append(_row("Field", field, a, b))
	_diff_dict(rows, "Behavior", before.get("Behaviors", {}), after.get("Behaviors", {}))
	_diff_dict(rows, "Object", before.get("Objects", {}), after.get("Objects", {}))
	_diff_grid(rows, before.get("Grid", []), after.get("Grid", []))
	return rows


static func _row(section: String, item: String, a: String, b: String) -> Dictionary:
	return {"section": section, "item": item, "before": _clip(a), "after": _clip(b)}


static func _text(value) -> String:
	if value == null:
		return ""
	if value is String:
		return value
	if value is bool:
		return "true" if value else "false"
	if value is Dictionary or value is Array:
		return JSON.stringify(_normalized(value), "", true)
	if value is float and value == floor(value):
		return str(int(value))
	return str(value)


## JSON round trip so 3 and 3.0 print the same.
static func _normalized(value):
	return JSON.parse_string(JSON.stringify(value))


static func _clip(text: String) -> String:
	if text.length() <= MAX_VALUE_CHARS:
		return text
	return text.substr(0, MAX_VALUE_CHARS - 3) + "..."


static func _diff_dict(rows: Array, section: String, a, b) -> void:
	var da: Dictionary = a if a is Dictionary else {}
	var db: Dictionary = b if b is Dictionary else {}
	var keys: Array = []
	for k in da.keys():
		keys.append(str(k))
	for k in db.keys():
		if not keys.has(str(k)):
			keys.append(str(k))
	keys.sort()
	for k in keys:
		var va := _text(da.get(k)) if da.has(k) else ""
		var vb := _text(db.get(k)) if db.has(k) else ""
		if va != vb:
			rows.append(_row(section, k, va, vb))


static func _diff_grid(rows: Array, a, b) -> void:
	var ga: Array = a if a is Array else []
	var gb: Array = b if b is Array else []
	var size_a := _grid_size(ga)
	var size_b := _grid_size(gb)
	if size_a != size_b:
		rows.append(_row("Grid", "size", "%d x %d" % [size_a.x, size_a.y], "%d x %d" % [size_b.x, size_b.y]))
	var changed := 0
	for r in range(mini(ga.size(), gb.size())):
		var ra: Array = ga[r] if ga[r] is Array else []
		var rb: Array = gb[r] if gb[r] is Array else []
		for c in range(mini(ra.size(), rb.size())):
			if str(ra[c]) != str(rb[c]):
				changed += 1
				if changed <= 40:
					rows.append(_row("Grid", "row %d, col %d" % [r, c], str(ra[c]), str(rb[c])))
	if changed > 40:
		rows.append(_row("Grid", "more cells", "", "%d more cells changed" % (changed - 40)))


static func _grid_size(grid: Array) -> Vector2i:
	var cols := 0
	if not grid.is_empty() and grid[0] is Array:
		cols = (grid[0] as Array).size()
	return Vector2i(grid.size(), cols)