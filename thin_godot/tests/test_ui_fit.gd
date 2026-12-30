extends SceneTree

## Headless test: the play UI scales to the window, the arrow hint follows the command box,
## and tile hit-testing still maps to the right cell.
##   godot --headless --path thin_godot --script res://tests/test_ui_fit.gd

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _fits_window(window: Vector2, canvas: Vector2) -> bool:
	var scale := minf(window.x / canvas.x, window.y / canvas.y)
	return canvas.x * scale <= window.x + 0.5 and canvas.y * scale <= window.y + 0.5


func _inside_viewport(node: Control, viewport: Rect2) -> bool:
	var r := node.get_global_rect()
	return r.position.x >= viewport.position.x - 1.0 \
			and r.position.y >= viewport.position.y - 1.0 \
			and r.end.x <= viewport.end.x + 1.0 \
			and r.end.y <= viewport.end.y + 1.0


func _initialize() -> void:
	_check(str(ProjectSettings.get_setting("display/window/stretch/mode")) == "canvas_items",
		"stretch mode is canvas_items")
	_check(str(ProjectSettings.get_setting("display/window/stretch/aspect")) == "keep",
		"stretch aspect is keep")
	_check(int(ProjectSettings.get_setting("display/window/size/viewport_width")) == 1600, "design width 1600")
	_check(int(ProjectSettings.get_setting("display/window/size/viewport_height")) == 700, "design height 700")

	var canvas := Vector2(1600, 700)
	_check(_fits_window(Vector2(1366, 650), canvas), "1366x650 fits the design canvas")
	_check(_fits_window(Vector2(1280, 720), canvas), "1280x720 fits the design canvas")
	_check(_fits_window(Vector2(1600, 700), canvas), "native window fits the design canvas")

	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	await process_frame

	_check(main.arrow_hint != null, "arrow hint exists")
	_check(main.arrow_hint.text == "Arrows pick a tile, 1-9 hotkeys, Enter sends", "hint text")
	_check(not main.arrow_hint.visible, "hint hidden while the command box is hidden")
	_check(main.input_buffer.placeholder_text == "Type any action (e.g., look around, open door, talk, hide...)",
		"opening placeholder is unchanged")

	main._show_game_ui()
	await process_frame
	_check(main.input_buffer.visible and main.arrow_hint.visible, "hint shows with the command box")
	_check(main.arrow_hint.offset_top >= main.input_buffer.offset_bottom, "hint sits just below the command box")

	var viewport: Rect2 = main.get_viewport_rect()
	_check(_inside_viewport(main.grid_panel, viewport), "grid fits the design viewport")
	_check(_inside_viewport(main.narrative_panel, viewport), "narrative fits the design viewport")
	_check(_inside_viewport(main.input_buffer, viewport), "command box fits the design viewport")
	_check(_inside_viewport(main.hover_instruction, viewport), "description panel fits the design viewport")
	_check(_inside_viewport(main.arrow_hint, viewport), "hint fits the design viewport")
	if main.help_button:
		_check(_inside_viewport(main.help_button, viewport), "help button fits the design viewport")
	if main.play_level_picker:
		_check(main.play_level_picker.get_global_rect().size.x <= viewport.size.x + 1.0, "picker width fits")
		_check(main.play_level_picker.get_global_rect().size.y <= viewport.size.y + 1.0, "picker height fits")

	main._hide_game_ui()
	_check(not main.arrow_hint.visible, "hint hides with the command box")
	main._show_game_ui()

	var grid: Array = []
	for y in range(10):
		var row: Array = []
		for x in range(10):
			row.append("Floor")
		grid.append(row)
	main._current_state = {"grid": grid, "level_name": "fit", "objects": {"Floor": {}}}
	_check(main._grid_cell_at(Vector2(5 * 64 + 10, 3 * 64 + 10)) == Vector2i(5, 3), "tile click still hits the cell")
	_check(main._grid_cell_at(Vector2(10, 10)) == Vector2i(0, 0), "top-left cell")
	_check(main._grid_cell_at(Vector2(639, 639)) == Vector2i(9, 9), "bottom-right cell")

	_check(main.hover_instruction.focus_mode == Control.FOCUS_NONE, "description panel cannot take focus")

	var before: Vector2 = main.position
	main._center_on_viewport()
	_check(main.position == before, "recenter keeps the design-size placement")
	_check(main.position == viewport.size / 2.0, "main stays centered on the viewport")

	var backend = root.get_node_or_null("BackendClient")
	if backend and backend.has_method("screen_metrics"):
		var metrics: Dictionary = backend.screen_metrics()
		for key in ["viewport_width", "viewport_height", "screen_width", "screen_height", "device_pixel_ratio"]:
			_check(metrics.has(key), "screen metrics include " + key)
		_check(int(metrics["viewport_width"]) > 0 and int(metrics["viewport_height"]) > 0, "viewport size is positive")
		_check(float(metrics["device_pixel_ratio"]) > 0.0, "devicePixelRatio is positive")

	main.queue_free()
	await process_frame
	if _failures == 0:
		print("test_ui_fit: OK")
	else:
		printerr("test_ui_fit: %d failure(s)" % _failures)
	quit(1 if _failures > 0 else 0)
