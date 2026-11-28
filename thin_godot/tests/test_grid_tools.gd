extends SceneTree

## Headless test: Grid tab tools (replace, rect fill, flood fill, pick, resize, wall border,
## 50-step undo/redo and its keyboard shortcuts).
##   godot --headless --path thin_godot --script res://tests/test_grid_tools.gd

const GridTools := preload("res://scripts/grid_tools.gd")
const LevelData := preload("res://scripts/level_data.gd")

var _failures := 0


func _check(cond: bool, label: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + label)


func _initialize() -> void:
	_test_pure()
	await _test_editor()
	print("grid tools test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_pure() -> void:
	var g := [["Floor", "Floor;Rug"], ["Rug", ""]]
	var r := GridTools.replace_object(g, "Rug", "Floor")
	_check(r == [["Floor", "Floor"], ["Floor", ""]], "replace swaps and dedupes")
	_check(g[0][1] == "Floor;Rug", "replace leaves the input alone")
	_check(GridTools.replace_object(g, "Rug", "") == [["Floor", "Floor"], ["", ""]], "replace with nothing removes")

	var blank := GridTools.resize([], 3, 4)
	_check(GridTools.size_of(blank) == Vector2i(3, 4), "resize builds a 3x4 grid")
	var rect := GridTools.rect_fill(blank, Vector2i(2, 3), Vector2i(1, 1), "Floor")
	var count := 0
	for row in rect:
		for cell in row:
			if cell == "Floor":
				count += 1
	_check(count == 6 and rect[0][0] == "" and rect[1][1] == "Floor", "rect fill covers corners in any order")
	_check(GridTools.rect_fill(rect, Vector2i(1, 1), Vector2i(1, 1), "Floor")[1][1] == "Floor", "rect fill adds once")

	var room := [["Wall", "Wall", "Wall"], ["Wall", "", "Wall"], ["", "", "Wall"]]
	var flood := GridTools.flood_fill(room, Vector2i(1, 1), "Water")
	_check(flood[1][1] == "Water" and flood[2][0] == "Water" and flood[2][1] == "Water", "flood fill reaches connected empties")
	_check(flood[0][0] == "Wall" and flood[1][0] == "Wall", "flood fill stops at other tiles")
	var mixed := GridTools.flood_fill([["A;B", "B;A", "A"]], Vector2i(0, 0), "C")
	_check(mixed == [["A;B;C", "B;A;C", "A"]], "flood fill matches tile contents in any order")

	var objs := {"Floor": {"z_index": 0}, "Chest": {"z_index": 2}, "Rug": {"z_index": 1}}
	_check(GridTools.pick([["Chest;Floor;Rug"]], Vector2i(0, 0), objs) == "Chest", "pick takes the highest z")
	_check(GridTools.pick([[""]], Vector2i(0, 0), objs) == "", "pick on empty tile gives nothing")

	var big := GridTools.resize([["a", "b"], ["c", "d"]], 3, 1)
	_check(big == [["a"], ["c"], [""]], "resize keeps what fits")
	_check(GridTools.size_of(GridTools.resize(big, 0, 99)) == Vector2i(1, 30), "resize clamps to 1..30")

	var border := GridTools.add_wall_border(GridTools.resize([], 3, 3, "Floor"), "Wall")
	_check(border[0][0] == "Floor;Wall" and border[2][1] == "Floor;Wall" and border[1][1] == "Floor", "wall border on edges only")
	_check(GridTools.add_wall_border(border, "Wall") == border, "wall border is idempotent")

	var h := GridTools.History.new()
	for i in 60:
		h.record([[str(i)]])
	_check(h.undo_count() == GridTools.HISTORY_LIMIT, "history keeps 50 steps")
	var back = h.undo([["now"]])
	_check(back == [["59"]] and h.can_redo(), "undo returns the last snapshot")
	_check(h.redo([["59"]]) == [["now"]], "redo returns where we were")


func _ctrl_key(keycode: Key, shift := false) -> InputEventKey:
	var ev := InputEventKey.new()
	ev.keycode = keycode
	ev.pressed = true
	ev.ctrl_pressed = true
	ev.shift_pressed = shift
	return ev


func _test_editor() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	editor._populate_from_level(LevelData.load_template())
	editor.refresh_grid_tab()
	await process_frame
	_check(editor.find_child("GridTools", true, false) != null, "Grid tab has the tools row")
	_check(not editor.grid_history.can_undo(), "fresh scene has no undo")

	var start: Array = editor._grid_get()
	var dims := GridTools.size_of(start)
	editor.resize_grid(dims.x + 2, dims.y + 1)
	var grown: Array = editor._grid_get()
	_check(GridTools.size_of(grown) == Vector2i(dims.x + 2, dims.y + 1), "resize grows the scene")
	_check(grown[0][0] == start[0][0] and grown[dims.x - 1][dims.y - 1] == start[dims.x - 1][dims.y - 1], "resize keeps tiles")
	_check(int(editor._rows_spin.value) == dims.x + 2, "size boxes follow the grid")

	editor.grid_undo()
	_check(GridTools.same_grid(editor._grid_get(), start), "undo restores the old size")
	editor.grid_redo()
	_check(GridTools.size_of(editor._grid_get()) == Vector2i(dims.x + 2, dims.y + 1), "redo re-applies the resize")
	editor.grid_undo()

	var objects: Dictionary = editor._objects_snapshot()
	var wall := "Wall" if objects.has("Wall") else ""
	if wall == "":
		editor._set_palette_brush(str(objects.keys()[0]))
		wall = editor.palette_brush
	editor.add_wall_border()
	var walled: Array = editor._grid_get()
	_check(wall in str(walled[0][0]).split(";") and wall in str(walled[dims.x - 1][dims.y - 1]).split(";"), "add wall border puts %s on the edge" % wall)

	# Fill an empty-sized scene so rect/flood/replace are easy to see.
	editor.resize_grid(1, 1)
	editor.resize_grid(4, 4)
	var cleared := GridTools.resize([], 4, 4)
	editor.apply_grid_edit(cleared)
	_check(GridTools.same_grid(editor._grid_get(), cleared), "scene cleared to 4x4")
	var obj: String = str(objects.keys()[0])
	editor._set_palette_brush(obj)
	editor.set_grid_tool(editor.GridTool.RECT)
	editor._on_grid_cell_clicked(0, 0)
	editor._on_grid_cell_clicked(1, 1)
	var after_rect: Array = editor._grid_get()
	_check(after_rect[1][1] == obj and after_rect[0][1] == obj and after_rect[2][2] == "", "rect fill via two clicks")
	editor.set_grid_tool(editor.GridTool.FILL)
	var other: String = str(objects.keys()[1]) if objects.size() > 1 else obj
	editor._set_palette_brush(other)
	editor._on_grid_cell_clicked(3, 3)
	var after_fill: Array = editor._grid_get()
	_check(after_fill[3][3] == other and after_fill[2][0] == other and after_fill[0][0] == obj, "flood fill via click")

	editor.replace_all(obj, editor.REMOVE_OPTION)
	_check(editor._grid_get()[0][0] == "", "replace all removes an object")
	editor.grid_undo()
	_check(editor._grid_get()[0][0] == obj, "replace is undoable")

	editor.clear_palette_brush()
	editor.set_grid_tool(editor.GridTool.PICK)
	editor._on_grid_cell_clicked(0, 0)
	_check(editor.palette_brush == obj and editor.grid_tool == editor.GridTool.PLACE, "pick sets the brush and returns to Place")

	# Keyboard shortcuts on the Grid tab.
	editor.tabs.current_tab = editor.Tab.GRID
	editor.visible = true
	var before_keys: Array = editor._grid_get()
	editor.add_to_tile(2, 2, obj)
	_check(obj in str(editor._grid_get()[2][2]).split(";"), "place adds to the tile")
	editor._unhandled_key_input(_ctrl_key(KEY_Z))
	_check(GridTools.same_grid(editor._grid_get(), before_keys), "Ctrl+Z undoes a tile edit")
	editor._unhandled_key_input(_ctrl_key(KEY_Y))
	_check(obj in str(editor._grid_get()[2][2]).split(";"), "Ctrl+Y redoes")
	editor._unhandled_key_input(_ctrl_key(KEY_Z))
	editor._unhandled_key_input(_ctrl_key(KEY_Z, true))
	_check(obj in str(editor._grid_get()[2][2]).split(";"), "Ctrl+Shift+Z redoes")

	for i in 60:
		editor.resize_grid(2 + (i % 2), 2)
	_check(editor.grid_history.undo_count() == 50, "editor undo stops at 50 steps")

	editor._populate_from_level(LevelData.load_template())
	_check(not editor.grid_history.can_undo(), "loading a scene clears undo")
	editor.queue_free()
	await process_frame
