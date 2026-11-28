extends SceneTree

## Headless test for the Grid tab: the drawn room, tile focus, removing layers, the palette
## (on-map objects only), drag and drop, and click-to-place.
##   godot --headless --path thin_godot --script res://tests/test_grid_tab.gd

const LevelData := preload("res://scripts/level_data.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_test_shared_helpers()
	await _test_editor()
	print("grid tab test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_shared_helpers() -> void:
	var objects := {"Floor": {"z_index": 0}, "Chest": {"z_index": 200}, "Rug": {"z_index": 50}}
	var layers := GridRenderer.sorted_layers("Chest;Floor;Rug", objects)
	_check(Array(layers) == ["Floor", "Rug", "Chest"], "layers sorted by z (got %s)" % [layers])
	_check(GridRenderer.fallback_color("Wall") != GridRenderer.fallback_color("Chest"), "fallback colors differ")


func _palette_names(editor) -> Array:
	var out: Array = []
	for item in editor.palette_container.get_children():
		if "obj_name" in item:
			out.append(item.obj_name)
	return out


func _test_editor() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	editor.show()
	var tpl := LevelData.load_template()
	editor._populate_from_level(tpl)
	await process_frame
	editor.refresh_grid_tab()

	var view = editor.grid_view
	_check(view.rows() == tpl["Grid"].size() and view.cols() == tpl["Grid"][0].size(), "view matches grid size")
	_check(view.custom_minimum_size.x <= view.max_width + 0.1 and view.cell_px >= view.MIN_CELL_PX, "fits the tab")
	_check(not editor.find_child("GridSection", true, false).visible, "text grid hidden by default")
	editor._grid_text_toggle.button_pressed = true
	_check(editor.find_child("GridSection", true, false).visible, "text grid toggles on")

	var palette := _palette_names(editor)
	_check(palette.has("Floor") and palette.has("PlayerBody"), "palette lists on-map objects (%s)" % [palette])
	_check(not palette.has("Inventory"), "palette skips off-map objects")

	# Click a tile: focus and inspector.
	var px: int = view.cell_px
	view._gui_input(_click(Vector2(px * 1 + 2, px * 1 + 2)))
	await process_frame
	_check(editor.focused_cell == Vector2i(1, 1), "click focuses tile (got %s)" % editor.focused_cell)
	_check(view.selected == Vector2i(1, 1), "view highlights focused tile")
	var cell_text: String = editor._tile_text(Vector2i(1, 1))
	var layer_rows := 0
	for c in editor.tile_inspector.get_children():
		if str(c.name).begins_with("Layer_"):
			layer_rows += 1
	_check(layer_rows == cell_text.split(";", false).size(), "inspector lists every layer")

	# Drag and drop from the palette.
	var item: Button = editor.palette_container.get_node("Palette_PlayerBody")
	var data = item._get_drag_data(Vector2.ZERO)
	_check(view._can_drop_data(Vector2(px * 2 + 3, px * 1 + 3), data), "palette data can drop on a tile")
	_check(not view._can_drop_data(Vector2(-5, -5), data), "no drop outside the grid")
	view._drop_data(Vector2(px * 2 + 3, px * 1 + 3), data)
	await process_frame
	_check("PlayerBody" in editor._tile_text(Vector2i(1, 2)).split(";"), "drop adds the object")
	_check(editor.focused_cell == Vector2i(1, 2), "drop focuses the tile")
	_check(not editor.add_to_tile(1, 2, "PlayerBody"), "no duplicate on one tile")

	# Remove via the inspector.
	var remove_btn: Button = editor.tile_inspector.get_node("Layer_PlayerBody/RemoveLayer")
	remove_btn.pressed.emit()
	await process_frame
	_check(not ("PlayerBody" in editor._tile_text(Vector2i(1, 2)).split(";")), "remove takes it off the tile")

	# Click-to-place with a palette brush.
	editor._set_palette_brush("Floor")
	editor.remove_from_tile(2, 2, "Floor")
	view._gui_input(_click(Vector2(px * 2 + 2, px * 2 + 2)))
	await process_frame
	_check("Floor" in editor._tile_text(Vector2i(2, 2)).split(";"), "brush click places the object")
	var placing: Label = editor.find_child("PlacingLabel", true, false)
	_check(placing.text == "Placing: Floor (click empty palette space or Esc to stop)", "placing indicator: " + placing.text)

	# Clicking empty palette space stops placing; then a tile click only focuses it.
	editor._on_palette_gui_input(_click(Vector2(1, 150)))
	_check(editor.palette_brush == "" and not placing.text.begins_with("Placing"), "empty palette click deselects")
	_check(not (editor.palette_container.get_node("Palette_Floor") as Button).button_pressed, "palette item unpressed")
	editor.remove_from_tile(2, 2, "Floor")
	var before_text: String = editor._tile_text(Vector2i(2, 2))
	view._gui_input(_click(Vector2(px * 2 + 2, px * 2 + 2)))
	await process_frame
	_check(editor._tile_text(Vector2i(2, 2)) == before_text, "no brush: click places nothing")
	_check(editor.focused_cell == Vector2i(2, 2), "no brush: click focuses the tile")
	_check(editor.tile_inspector.get_node("TileTitle").text.begins_with("Row 2, column 2"), "contents panel shows the tile")

	# Clicking the selected palette object again deselects it.
	var floor_item: Button = editor.palette_container.get_node("Palette_Floor")
	floor_item.button_pressed = true
	_check(editor.palette_brush == "Floor", "clicking an item selects it")
	floor_item.button_pressed = false
	_check(editor.palette_brush == "", "clicking it again deselects it")

	# Esc deselects.
	floor_item.button_pressed = true
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	editor._unhandled_key_input(esc)
	_check(editor.palette_brush == "" and not floor_item.button_pressed, "Esc deselects")
	editor._set_palette_brush("Floor")
	editor.remove_from_tile(2, 2, "Floor")
	view._gui_input(_click(Vector2(px * 2 + 2, px * 2 + 2)))
	await process_frame
	_check("Floor" in editor._tile_text(Vector2i(2, 2)).split(";"), "brush still places after reselecting")
	editor.clear_palette_brush()

	# Text edits and object changes redraw the room; changes survive assembly.
	var grid_out: Dictionary = editor._assemble_grid()
	_check("Floor" in str(grid_out["Grid"][2][2]), "grid tab edits reach the saved level")
	var img := Image.create(8, 8, false, Image.FORMAT_RGBA8)
	editor.sprite_thumbs["Floor"] = img
	editor.sprite_thumbs_changed.emit()
	await process_frame
	_check(view.textures.has("Floor"), "sprite thumbs are drawn in the room")

	editor.queue_free()


func _click(pos: Vector2) -> InputEventMouseButton:
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = true
	ev.position = pos
	return ev
