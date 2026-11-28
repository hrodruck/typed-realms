extends RefCounted

## Pure helpers for object definitions and the grid cells that use them.
## A grid cell is a string of object names joined by ";" (bottom to top).


static func split_cell(cell: String) -> Array[String]:
	var out: Array[String] = []
	for part in cell.split(";"):
		var p := part.strip_edges()
		if not p.is_empty():
			out.append(p)
	return out


static func join_cell(names: Array) -> String:
	return ";".join(names)


## Number of tiles whose cell lists `obj_name`.
static func count_usage(grid: Array, obj_name: String) -> int:
	var n := 0
	for row in grid:
		if row is Array:
			for cell in row:
				if split_cell(str(cell)).has(obj_name):
					n += 1
	return n


## Usage of every name found on the grid: name -> tile count.
static func usage_counts(grid: Array) -> Dictionary:
	var counts := {}
	for row in grid:
		if row is Array:
			for cell in row:
				var seen := {}
				for nm in split_cell(str(cell)):
					if not seen.has(nm):
						seen[nm] = true
						counts[nm] = int(counts.get(nm, 0)) + 1
	return counts


## A copy of `grid` with every `old_name` replaced by `new_name`.
static func rename_in_grid(grid: Array, old_name: String, new_name: String) -> Array:
	var out: Array = []
	for row in grid:
		var new_row: Array = []
		for cell in (row as Array):
			var names := split_cell(str(cell))
			for i in names.size():
				if names[i] == old_name:
					names[i] = new_name
			new_row.append(join_cell(names))
		out.append(new_row)
	return out


## A copy of `grid` without `obj_name` in any cell.
static func remove_from_grid(grid: Array, obj_name: String) -> Array:
	var out: Array = []
	for row in grid:
		var new_row: Array = []
		for cell in (row as Array):
			var names := split_cell(str(cell))
			names.erase(obj_name)
			while names.has(obj_name):
				names.erase(obj_name)
			new_row.append(join_cell(names))
		out.append(new_row)
	return out


## `base`, or base2, base3... whichever is not in `existing` (Array or Dictionary keys).
static func unique_name(base: String, existing) -> String:
	var taken: Array = existing.keys() if existing is Dictionary else existing
	if not taken.has(base):
		return base
	var n := 2
	while taken.has("%s%d" % [base, n]):
		n += 1
	return "%s%d" % [base, n]


static func usage_text(count: int, in_grid: bool) -> String:
	if not in_grid:
		return "Not drawn on the map"
	if count == 0:
		return "Not placed on the grid yet"
	return "Used on %d tile%s" % [count, "" if count == 1 else "s"]
