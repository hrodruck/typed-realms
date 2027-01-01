extends SceneTree

## Headless test for the Objects tab: create, rename, delete, the off-map section, the
## usage counts, and fields the editor does not show surviving a round trip.
##   godot --headless --path thin_godot --script res://tests/test_objects_tab.gd

const LevelObjects := preload("res://scripts/level_objects.gd")
const LevelData := preload("res://scripts/level_data.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_test_helpers()
	await _test_editor()
	print("objects tab test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_helpers() -> void:
	var grid := [["Wall", "Floor;Chest"], ["Floor", "Floor;PlayerBody"]]
	_check(LevelObjects.count_usage(grid, "Floor") == 3, "floor used on 3 tiles")
	_check(LevelObjects.usage_counts(grid).get("Chest") == 1, "usage counts")
	_check(LevelObjects.rename_in_grid(grid, "Chest", "Crate")[0][1] == "Floor;Crate", "rename in grid")
	_check(LevelObjects.remove_from_grid(grid, "Floor")[1][1] == "PlayerBody", "remove keeps other names")
	_check(LevelObjects.unique_name("NewObject", ["NewObject", "NewObject2"]) == "NewObject3", "unique name")
	_check(LevelObjects.usage_text(0, false) == "Not drawn on the map", "off-map usage text")


func _card_named(editor, obj_name: String) -> VBoxContainer:
	for card in editor._object_cards():
		if card.get_child(0).get_node("NameEdit").text == obj_name:
			return card
	return null


func _test_editor() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	editor.show()
	var tpl := LevelData.load_template()
	tpl["Objects"]["Floor"]["sprite_id"] = "pick_abc"
	editor._populate_from_level(tpl)

	var help_text := ""
	for l in editor._tab_pages[editor.Tab.OBJECTS].get_node("Help").find_children("*", "Label", true, false):
		help_text += l.text + "\n"
	_check(help_text.contains("State and Looks (sprite_description) take free text") and help_text.contains("try to follow it"), "Objects help explains free-text State and Looks")
	var inv := _card_named(editor, "Inventory")
	_check(inv != null and inv.get_parent() == editor.offmap_container, "Inventory sits in the off-map section")
	_check(_card_named(editor, "Floor").get_parent() == editor.objects_container, "Floor sits on the map section")
	var floor_usage: Label = _card_named(editor, "Floor").get_child(0).get_node("UsageLabel")
	_check(floor_usage.text == "Used on 64 tiles", "Floor usage shown (got %s)" % floor_usage.text)

	# Toggle in_grid moves the card both ways.
	var inv_check: CheckBox = inv.find_child("InGridCheck", true, false)
	inv_check.button_pressed = true
	_check(inv.get_parent() == editor.objects_container, "ticking On the map moves it up")
	inv_check.button_pressed = false
	_check(inv.get_parent() == editor.offmap_container, "unticking moves it back")

	# Create.
	editor.tabs.current_tab = 0
	var card: VBoxContainer = editor.add_object_at_top()
	await process_frame
	_check(editor.objects_container.get_child(0) == card, "new object at the top")
	_check(editor.tabs.current_tab == 1, "switches to the Objects tab")
	var state_edit: TextEdit = card.get_node("StateEdit")
	var looks_edit: TextEdit = card.get_node("SpriteEdit")
	_check(state_edit.text == "" and state_edit.placeholder_text == "e.g. locked, opens with the brass key", "State example is a placeholder, not text")
	_check(looks_edit.text == "" and looks_edit.placeholder_text == "e.g. a moss-covered stone frog", "Looks example is a placeholder, not text")
	var door := _card_named(editor, "TalkingDoor")
	_check(door != null and door.get_parent() == editor.objects_container, "template's TalkingDoor is on the map list")
	_check((door.get_child(0).get_node("UsageLabel") as Label).text == "Not placed on the grid yet", "TalkingDoor is not placed")
	_check(not editor._assemble_objects().has("_error") and LevelData.structural_validate(editor._assemble_level_dict()).get("ok", false), "an unplaced on-map object passes validation")
	_check(card.get_child(0).get_node("NameEdit").text == "NewObject", "default name")
	_check(editor.add_object_at_top().get_child(0).get_node("NameEdit").text == "NewObject2", "second name unique")

	# Rename follows on the grid.
	var wall: VBoxContainer = _card_named(editor, "Wall")
	var wall_name: LineEdit = wall.get_child(0).get_node("NameEdit")
	wall_name.text = "StoneWall"
	editor._commit_object_rename(wall)
	var grid: Array = editor._grid_get()
	_check(grid[0][0] == "StoneWall", "rename updates the grid")
	_check(LevelObjects.count_usage(grid, "Wall") == 0, "old name gone from grid")

	# Delete takes it off every tile.
	editor.delete_object_card(_card_named(editor, "StoneWall"))
	grid = editor._grid_get()
	_check(LevelObjects.count_usage(grid, "StoneWall") == 0 and grid[0][0] == "", "delete clears the tiles")
	_check(_card_named(editor, "StoneWall") == null, "card gone")

	# Assemble keeps hidden fields and both sections.
	var result: Dictionary = editor._assemble_objects()
	_check(not result.has("_error"), "assemble ok")
	var objects: Dictionary = result.get("Objects", {})
	_check(objects.has("Inventory") and objects["Inventory"]["in_grid"] == false, "off-map object assembled")
	_check(objects.get("Floor", {}).get("sprite_id", "") == "pick_abc", "sprite_id survives")

	# fill_cell: loaded into the checkbox, saved only when ticked, shown to the grid view.
	var floor_fill: CheckBox = _card_named(editor, "Floor").find_child("FillCellCheck", true, false)
	_check(floor_fill != null and floor_fill.button_pressed, "Floor loads with Fill whole cell ticked")
	_check(objects["Floor"].get("fill_cell", false) == true, "fill_cell saved for Floor")
	_check(not objects["Inventory"].has("fill_cell"), "fill_cell left out when unticked")
	floor_fill.button_pressed = false
	_check(not editor._assemble_objects()["Objects"]["Floor"].has("fill_cell"), "unticking drops fill_cell")
	floor_fill.button_pressed = true
	_check(editor._objects_snapshot()["Floor"]["fill_cell"] == true, "snapshot carries fill_cell")

	# fill_cell scales the solid art up (aspect kept) until it covers the cell, clipping the overflow.
	var blob := Image.create(64, 64, false, Image.FORMAT_RGBA8)
	blob.fill_rect(Rect2i(20, 24, 10, 16), Color(0, 0, 0, 1))
	blob.fill_rect(Rect2i(20, 24, 10, 1), Color(0, 1, 0, 1))  # top row: cut off by cover
	blob.fill_rect(Rect2i(20, 25, 1, 15), Color(1, 0, 0, 1))  # left column: kept at the edge
	_check(GridRenderer.art_rect(blob) == Rect2i(20, 24, 10, 16), "art rect finds drawn pixels")
	var filled := GridRenderer.fill_image(blob, 64)
	_check(filled.get_size() == Vector2i(64, 64) and filled.get_pixel(0, 0).a > 0.99 and filled.get_pixel(63, 63).a > 0.99, "fill_image covers the cell")
	_check(filled.get_pixel(32, 0).g < 0.5, "overflow past the cell edge is clipped (aspect kept)")
	_check(filled.get_pixel(0, 32).r > 0.99 and filled.get_pixel(7, 32).r < 0.5, "the narrow side touches the edges at cover scale")
	_check(GridRenderer.fills_cell({"fill_cell": true}) and not GridRenderer.fills_cell({}), "fills_cell reads the flag")
	# Faint fringe is ignored by the crop; see-through parts of the art stay see-through.
	var ring := Image.create(64, 64, false, Image.FORMAT_RGBA8)
	ring.fill_rect(Rect2i(8, 8, 1, 48), Color(1, 1, 1, 0.03))  # faint chroma-key fringe
	for y in 64:
		for x in 64:
			var d := Vector2(x - 32, y - 32).length()
			if d <= 20 and d >= 6:
				ring.set_pixel(x, y, Color(0.4, 0.2, 0.0, 1))
	_check(GridRenderer.solid_rect(ring) == Rect2i(12, 12, 41, 41), "solid rect ignores faint fringe")
	var tile := GridRenderer.fill_image(ring, 64)
	_check(tile.get_pixel(32, 32).a < 0.01 and tile.get_pixel(0, 0).a < 0.01, "transparency inside the art is kept")
	_check(tile.get_pixel(0, 32).a > 0.5 and tile.get_pixel(63, 32).a > 0.5, "the art reaches the cell edges")
	_check(GridRenderer.fill_image(ring, 256).get_size() == Vector2i(256, 256), "fill_image works at preview size")

	# The large sprite view follows the fill_cell box.
	var floor_card := _card_named(editor, "Floor")
	var thumb: TextureRect = floor_card.find_child("SpriteThumb", true, false)
	if thumb:
		thumb.texture = ImageTexture.create_from_image(blob)
		var lanczos = load("res://scripts/lanczos_sprites.gd")
		var source: Texture2D = lanczos.source_of(thumb.texture)
		var dialog := AcceptDialog.new()
		var large := TextureRect.new()
		large.name = "BigSprite"
		large.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		large.custom_minimum_size = Vector2(256, 256)
		large.size = Vector2(256, 256)
		large.scale = Vector2(100, 100)
		dialog.add_child(large)
		editor.add_child(dialog)
		floor_card.set_meta("big_dialog", dialog)
		large.texture = editor._big_texture(floor_card, thumb.texture)
		lanczos.attach(large, large.get_node_or_null("LanczosSprite").fill)
		var cover := large.texture.get_image()
		_check(large.get_node("LanczosSprite").fill and cover != null, "large view shows the covering sprite")
		if cover != null and cover.get_width() > 2:
			_check(cover.get_pixel(cover.get_width() / 2, 0).a > 0.99 and cover.get_pixel(0, cover.get_height() / 2).a > 0.99, "large view covers the sprite edges")
		floor_fill.button_pressed = false
		_check(editor._big_texture(floor_card, thumb.texture) == source and not large.get_node("LanczosSprite").fill, "large view shows the raw sprite when unticked")
		floor_fill.button_pressed = true
		floor_card.remove_meta("big_dialog")
		dialog.free()
	editor.queue_free()
