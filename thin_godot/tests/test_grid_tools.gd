extends SceneTree

## Headless test: Grid tab tools, matching the native client (Inspect, Brush, Replace, Rect,
## Fill, Pick, right-click erase, 50-step undo/redo with shortcuts, resize, Add Wall Border,
## Replace all).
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
	_check(GridTools.replace_object(g, "Rug", "Floor") == [["Floor", "Floor"], ["Floor", ""]], "replace all swaps and dedupes")
	_check(g[0][1] == "Floor;Rug", "edits leave the input alone")
	_check(GridTools.replace_object(g, "Rug", "") == [["Floor", "Floor"], ["", ""]], "replace all with nothing removes")

	var blank := GridTools.resize([], 3, 4)
	var rect := GridTools.rect_fill(blank, Vector2i(2, 3), Vector2i(1, 1), "Floor")
	_check(rect[0][0] == "" and rect[1][1] == "Floor" and rect[2][3] == "Floor", "rect adds to tiles, corners in any order")
	var rect2 := GridTools.rect_fill([["Floor;Rug"]], Vector2i(0, 0), Vector2i(0, 0), "Floor")
	_check(rect2[0][0] == "Floor;Rug", "rect adds once")
	_check(GridTools.rect_fill([["Floor;Rug"]], Vector2i(0, 0), Vector2i(0, 0), "Stone", true)[0][0] == "Stone", "rect with replace sets the whole tile")

	var room := [["Wall", "Wall", "Wall"], ["Wall", "Floor", "Wall"], ["Floor", "Floor", "Floor;Rug"]]
	var flood := GridTools.flood_fill(room, Vector2i(1, 1), "Water")
	_check(flood[1][1] == "Water" and flood[2][0] == "Water" and flood[2][1] == "Water", "fill replaces the matching area")
	_check(flood[2][2] == "Floor;Rug" and flood[0][0] == "Wall", "fill stops at tiles with other content")
	_check(GridTools.flood_fill(room, Vector2i(0, 0), "Wall") == room, "fill with the same content changes nothing")

	var objs := {"Floor": {"z_index": 0}, "Chest": {"z_index": 200}, "Rug": {"z_index": 50}}
	_check(GridTools.pick([["Chest;Floor;Rug"]], Vector2i(0, 0), objs) == "Chest", "pick takes the top layer")
	_check(GridTools.pick([[""]], Vector2i(0, 0), objs) == "", "pick on an empty tile gives nothing")

	_check(GridTools.resize([["a", "b"], ["c", "d"]], 3, 1, "Floor") == [["a"], ["c"], ["Floor"]], "resize keeps what fits and fills new tiles")
	_check(GridTools.size_of(GridTools.resize([], 40, 12)) == Vector2i(30, 12), "resize clamps to 1..30")
	_check(GridTools.size_of(GridTools.resize([["a"]], 0, 0)) == Vector2i(1, 1), "resize allows 1x1")

	var border := GridTools.add_wall_border(GridTools.resize([], 3, 3, "Floor;Rug"), "Wall")
	_check(border[0][0] == "Wall" and border[2][1] == "Wall" and border[1][1] == "Floor;Rug", "wall border replaces edge tiles only")

	var h := GridTools.History.new()
	for i in 60:
		h.record([[str(i)]])
	_check(h.undo_count() == GridTools.HISTORY_LIMIT, "history keeps 50 steps")
	_check(h.undo([["now"]]) == [["59"]] and h.redo_count() == 1, "undo returns the last snapshot")
	_check(h.redo([["59"]]) == [["now"]], "redo returns where we were")


func _mouse(pos: Vector2, pressed: bool, button := MOUSE_BUTTON_LEFT, shift := false, alt := false) -> InputEventMouseButton:
	var ev := InputEventMouseButton.new()
	ev.position = pos
	ev.button_index = button
	ev.pressed = pressed
	ev.shift_pressed = shift
	ev.alt_pressed = alt
	return ev


func _motion(pos: Vector2, shift := false) -> InputEventMouseMotion:
	var ev := InputEventMouseMotion.new()
	ev.position = pos
	ev.button_mask = MOUSE_BUTTON_MASK_LEFT
	ev.shift_pressed = shift
	return ev


func _ctrl_key(keycode: Key, shift := false) -> InputEventKey:
	var ev := InputEventKey.new()
	ev.keycode = keycode
	ev.pressed = true
	ev.ctrl_pressed = true
	ev.shift_pressed = shift
	return ev


func _at(view, r: int, c: int) -> Vector2:
	return Vector2((c + 0.5) * view.cell_px, (r + 0.5) * view.cell_px)


func _test_editor() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	editor.show()
	editor._populate_from_level(LevelData.load_template())
	editor.refresh_grid_tab()
	await process_frame
	var view = editor.grid_view
	_check(editor.find_child("GridTools", true, false) != null, "Grid tab has the tools row")
	_check(editor.grid_tool == editor.GridTool.BRUSH, "Brush is the default tool")
	_check(not editor.grid_history.can_undo() and editor._undo_button.text == "Undo (0)", "fresh scene has no undo")

	var objects: Dictionary = editor._objects_snapshot()
	var names: Array = objects.keys()
	var a: String = str(names[0])
	var b: String = str(names[1]) if names.size() > 1 else a

	# Start from a clean 4x4 scene.
	editor.resize_grid(4, 4)
	editor.apply_grid_edit(GridTools.resize([], 4, 4))
	editor.refresh_grid_tab()
	await process_frame
	_check(GridTools.size_of(editor._grid_get()) == Vector2i(4, 4), "resize to 4x4")

	# Brush stroke: press, drag across two more tiles, release = one undo step.
	editor._set_palette_brush(a)
	var steps: int = editor.grid_history.undo_count()
	view._gui_input(_mouse(_at(view, 0, 0), true))
	view._gui_input(_motion(_at(view, 0, 1)))
	view._gui_input(_motion(_at(view, 0, 2)))
	view._gui_input(_mouse(_at(view, 0, 2), false))
	var g: Array = editor._grid_get()
	_check(g[0][0] == a and g[0][1] == a and g[0][2] == a and g[0][3] == "", "brush drag paints tiles")
	_check(editor.grid_history.undo_count() == steps + 1, "a brush stroke is one undo step")

	# Replace tool sets the whole tile.
	editor.set_grid_tool(editor.GridTool.REPLACE)
	editor._set_palette_brush(b)
	view._gui_input(_mouse(_at(view, 0, 0), true))
	view._gui_input(_mouse(_at(view, 0, 0), false))
	_check(editor._grid_get()[0][0] == b, "replace tool sets the tile content")

	# Rect: drag from (1,0) to (2,1); Shift on release replaces.
	editor.set_grid_tool(editor.GridTool.RECT)
	editor._set_palette_brush(a)
	view._gui_input(_mouse(_at(view, 1, 0), true))
	view._gui_input(_motion(_at(view, 2, 1)))
	_check(view.rect_from == Vector2i(1, 0) and view.rect_to == Vector2i(2, 1), "rect drag shows a preview")
	view._gui_input(_mouse(_at(view, 2, 1), false))
	g = editor._grid_get()
	_check(g[1][0] == a and g[2][1] == a and g[3][3] == "" and view.rect_from.x < 0, "rect drag fills the rectangle")
	editor._set_palette_brush(b)
	view._gui_input(_mouse(_at(view, 2, 1), true))
	view._gui_input(_mouse(_at(view, 2, 1), false, MOUSE_BUTTON_LEFT, true))
	_check(editor._grid_get()[2][1] == b, "Shift+rect replaces tile contents")

	# Fill: the empty area turns into b.
	editor.set_grid_tool(editor.GridTool.FILL)
	editor._on_grid_cell_clicked(3, 3)
	g = editor._grid_get()
	_check(g[3][3] == b and g[0][3] == b and g[1][0] == a, "fill click floods the matching area")

	# Pick (tool) switches back to Brush; Alt+click picks with any tool.
	editor.clear_palette_brush()
	editor.set_grid_tool(editor.GridTool.PICK)
	editor._on_grid_cell_clicked(1, 0)
	_check(editor.palette_brush == a and editor.grid_tool == editor.GridTool.BRUSH, "pick sets the brush and returns to Brush")
	editor.set_grid_tool(editor.GridTool.FILL)
	var before_alt: Array = editor._grid_get()
	view._gui_input(_mouse(_at(view, 3, 3), true, MOUSE_BUTTON_LEFT, false, true))
	view._gui_input(_mouse(_at(view, 3, 3), false))
	_check(editor.palette_brush == b and GridTools.same_grid(editor._grid_get(), before_alt), "Alt+click picks without editing")

	# Right-click erases the top layer.
	editor.set_grid_tool(editor.GridTool.BRUSH)
	editor._set_palette_brush(a)
	editor._on_grid_cell_clicked(3, 3)
	_check(a in str(editor._grid_get()[3][3]).split(";"), "brush click adds a layer")
	view._gui_input(_mouse(_at(view, 3, 3), true, MOUSE_BUTTON_RIGHT))
	_check(editor._grid_get()[3][3] == b or a == b, "right-click erases the top layer")

	# Replace all (swap everywhere).
	editor.replace_all(a, editor.REMOVE_OPTION)
	_check(not (a in str(editor._grid_get()[1][0]).split(";")), "replace all removes an object")
	editor.grid_undo()
	_check(a in str(editor._grid_get()[1][0]).split(";"), "replace all is undoable")

	# Resize keeps content; undo restores size.
	var small: Array = editor._grid_get()
	editor.clear_palette_brush()
	editor.resize_grid(6, 5)
	var grown: Array = editor._grid_get()
	_check(GridTools.size_of(grown) == Vector2i(6, 5) and grown[1][0] == small[1][0] and int(editor._rows_spin.value) == 6, "resize grows and keeps tiles")
	var expected_fill := "Floor" if objects.has("Floor") else ""
	_check(grown[5][4] == expected_fill, "new tiles use Floor when there is no palette object")
	editor.grid_undo()
	_check(GridTools.same_grid(editor._grid_get(), small), "undo restores the old size")
	editor.grid_redo()
	_check(GridTools.size_of(editor._grid_get()) == Vector2i(6, 5), "redo re-applies the resize")
	editor.resize_grid(1, 1)
	_check(GridTools.size_of(editor._grid_get()) == Vector2i(1, 1), "resize down to 1x1")
	editor.resize_grid(30, 30)
	_check(GridTools.size_of(editor._grid_get()) == Vector2i(30, 30), "resize up to 30x30")

	editor.add_wall_border()
	var walled: Array = editor._grid_get()
	_check(walled[0][0] == "Wall" and walled[29][15] == "Wall" and walled[15][15] != "Wall", "Add Wall Border fills the edge with Wall")

	# Shortcuts on the Grid tab.
	editor.tabs.current_tab = editor.Tab.GRID
	editor._unhandled_key_input(_ctrl_key(KEY_Z))
	_check(editor._grid_get()[0][0] != "Wall", "Ctrl+Z undoes")
	editor._unhandled_key_input(_ctrl_key(KEY_Y))
	_check(editor._grid_get()[0][0] == "Wall", "Ctrl+Y redoes")
	editor._unhandled_key_input(_ctrl_key(KEY_Z))
	editor._unhandled_key_input(_ctrl_key(KEY_Z, true))
	_check(editor._grid_get()[0][0] == "Wall", "Ctrl+Shift+Z redoes")
	_check(editor._redo_button.text == "Redo (0)" and editor._undo_button.text.begins_with("Undo ("), "undo/redo buttons show counts")

	for i in 60:
		editor.resize_grid(2 + (i % 2), 2)
	_check(editor.grid_history.undo_count() == 50, "editor undo stops at 50 steps")

	editor._populate_from_level(LevelData.load_template())
	_check(not editor.grid_history.can_undo(), "loading a scene clears undo")
	editor.queue_free()
	await process_frame
