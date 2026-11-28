extends RefCounted

## Pure Grid tab tools: replace, rect fill, flood fill, pick, resize, wall border, and a
## bounded undo/redo history. A grid is an Array of rows; a cell is object names joined by ";"
## (bottom to top). Every edit returns a new grid and never changes its input.

const LevelObjects := preload("res://scripts/level_objects.gd")

const MIN_SIZE := 1
const MAX_SIZE := 30
const HISTORY_LIMIT := 50


static func copy_grid(grid: Array) -> Array:
	var out: Array = []
	for row in grid:
		var new_row: Array = []
		if row is Array:
			for cell in row:
				new_row.append(str(cell))
		out.append(new_row)
	return out


static func size_of(grid: Array) -> Vector2i:
	var rows := grid.size()
	var cols := (grid[0] as Array).size() if rows > 0 and grid[0] is Array else 0
	return Vector2i(rows, cols)


static func in_bounds(grid: Array, cell: Vector2i) -> bool:
	return cell.x >= 0 and cell.x < grid.size() and grid[cell.x] is Array and cell.y >= 0 and cell.y < (grid[cell.x] as Array).size()


## `cell` with `obj_name` added on top (once).
static func add_to_cell(cell: String, obj_name: String) -> String:
	var parts := LevelObjects.split_cell(cell)
	if obj_name.is_empty() or parts.has(obj_name):
		return LevelObjects.join_cell(parts)
	parts.append(obj_name)
	return LevelObjects.join_cell(parts)


## Every `from_name` swapped for `to_name` ("" removes it). A cell that already has `to_name`
## keeps a single copy. Returns the new grid.
static func replace_object(grid: Array, from_name: String, to_name: String) -> Array:
	var out := copy_grid(grid)
	if from_name.is_empty() or from_name == to_name:
		return out
	for r in out.size():
		for c in (out[r] as Array).size():
			var parts := LevelObjects.split_cell(str(out[r][c]))
			if not parts.has(from_name):
				continue
			var next: Array[String] = []
			for nm in parts:
				var swapped := to_name if nm == from_name else nm
				if not swapped.is_empty() and not next.has(swapped):
					next.append(swapped)
			out[r][c] = LevelObjects.join_cell(next)
	return out


## Number of tiles that list `obj_name` (what Replace would touch).
static func count_object(grid: Array, obj_name: String) -> int:
	return LevelObjects.count_usage(grid, obj_name)


## Adds `obj_name` to every tile of the rectangle with corners `a` and `b` (clamped to the grid).
static func rect_fill(grid: Array, a: Vector2i, b: Vector2i, obj_name: String) -> Array:
	var out := copy_grid(grid)
	var dims := size_of(out)
	if obj_name.is_empty() or dims.x == 0 or dims.y == 0:
		return out
	var r0 := clampi(mini(a.x, b.x), 0, dims.x - 1)
	var r1 := clampi(maxi(a.x, b.x), 0, dims.x - 1)
	var c0 := clampi(mini(a.y, b.y), 0, dims.y - 1)
	var c1 := clampi(maxi(a.y, b.y), 0, dims.y - 1)
	for r in range(r0, r1 + 1):
		for c in range(c0, c1 + 1):
			out[r][c] = add_to_cell(str(out[r][c]), obj_name)
	return out


## The set of names in a cell, order-independent (so "Floor;Rug" matches "Rug;Floor").
static func _cell_key(cell: String) -> String:
	var parts := LevelObjects.split_cell(cell)
	parts.sort()
	return ";".join(parts)


## Flood fill: adds `obj_name` to the 4-connected region of tiles whose contents match `start`.
static func flood_fill(grid: Array, start: Vector2i, obj_name: String) -> Array:
	var out := copy_grid(grid)
	if obj_name.is_empty() or not in_bounds(out, start):
		return out
	var target := _cell_key(str(out[start.x][start.y]))
	if LevelObjects.split_cell(str(out[start.x][start.y])).has(obj_name):
		return out
	var seen := {}
	var stack: Array[Vector2i] = [start]
	while not stack.is_empty():
		var cell: Vector2i = stack.pop_back()
		if seen.has(cell) or not in_bounds(out, cell):
			continue
		seen[cell] = true
		if _cell_key(str(out[cell.x][cell.y])) != target:
			continue
		out[cell.x][cell.y] = add_to_cell(str(out[cell.x][cell.y]), obj_name)
		for d in [Vector2i(1, 0), Vector2i(-1, 0), Vector2i(0, 1), Vector2i(0, -1)]:
			stack.append(cell + d)
	return out


## Eyedropper: the top object of a tile (highest z_index; on a tie, the later one). "" if empty.
static func pick(grid: Array, cell: Vector2i, objects: Dictionary) -> String:
	if not in_bounds(grid, cell):
		return ""
	var parts := LevelObjects.split_cell(str(grid[cell.x][cell.y]))
	var best := ""
	var best_z := -2147483648
	for nm in parts:
		var z := 0
		if objects.has(nm) and objects[nm] is Dictionary:
			z = int((objects[nm] as Dictionary).get("z_index", 0))
		if best.is_empty() or z >= best_z:
			best = nm
			best_z = z
	return best


## A rows x cols grid (clamped to 1..30) keeping every tile that still fits; new tiles get `fill`.
static func resize(grid: Array, rows: int, cols: int, fill: String = "") -> Array:
	rows = clampi(rows, MIN_SIZE, MAX_SIZE)
	cols = clampi(cols, MIN_SIZE, MAX_SIZE)
	var out: Array = []
	for r in range(rows):
		var new_row: Array = []
		for c in range(cols):
			if in_bounds(grid, Vector2i(r, c)):
				new_row.append(str(grid[r][c]))
			else:
				new_row.append(fill)
		out.append(new_row)
	return out


## Adds `wall_name` to every tile on the outer edge (once per tile).
static func add_wall_border(grid: Array, wall_name: String) -> Array:
	var out := copy_grid(grid)
	var dims := size_of(out)
	if wall_name.is_empty() or dims.x == 0 or dims.y == 0:
		return out
	for r in range(dims.x):
		for c in range(dims.y):
			if r == 0 or c == 0 or r == dims.x - 1 or c == dims.y - 1:
				out[r][c] = add_to_cell(str(out[r][c]), wall_name)
	return out


static func same_grid(a: Array, b: Array) -> bool:
	return copy_grid(a) == copy_grid(b)


## Undo/redo of whole-grid snapshots, at most HISTORY_LIMIT steps back.
class History:
	extends RefCounted

	var _undo: Array = []
	var _redo: Array = []

	## Call with the grid as it was BEFORE an edit. Clears the redo steps.
	func record(before: Array) -> void:
		_undo.append(GridToolsCopy.copy(before))
		if _undo.size() > HISTORY_LIMIT_INNER:
			_undo.pop_front()
		_redo.clear()

	## Returns the grid to show, or null when there is nothing to undo.
	func undo(current: Array) -> Variant:
		if _undo.is_empty():
			return null
		_redo.append(GridToolsCopy.copy(current))
		return _undo.pop_back()

	func redo(current: Array) -> Variant:
		if _redo.is_empty():
			return null
		_undo.append(GridToolsCopy.copy(current))
		if _undo.size() > HISTORY_LIMIT_INNER:
			_undo.pop_front()
		return _redo.pop_back()

	func can_undo() -> bool:
		return not _undo.is_empty()

	func can_redo() -> bool:
		return not _redo.is_empty()

	func undo_count() -> int:
		return _undo.size()

	func clear() -> void:
		_undo.clear()
		_redo.clear()

	const HISTORY_LIMIT_INNER := 50


class GridToolsCopy:
	static func copy(grid: Array) -> Array:
		var out: Array = []
		for row in grid:
			var new_row: Array = []
			if row is Array:
				for cell in row:
					new_row.append(str(cell))
			out.append(new_row)
		return out
