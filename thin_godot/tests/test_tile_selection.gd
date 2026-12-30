extends SceneTree

## Headless test: clicking a play-grid tile pins the hover panel and types its position.
##   godot --headless --path thin_godot --script res://tests/test_tile_selection.gd

var _failures := 0


class _FakeBackend:
	extends Node
	var sent: Array = []
	func send_player_command(cmd: String, _chain_continue: bool = false) -> void:
		sent.append(cmd)
	func is_turn_busy() -> bool:
		return false


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	main._show_game_ui()

	var grid: Array = []
	for y in range(10):
		var row: Array = []
		for x in range(10):
			row.append("Floor")
		grid.append(row)
	grid[3][5] = "Floor;Chest"
	main._current_state = {"grid": grid, "level_name": "a", "objects": {
		"Floor": {"z_index": 0, "sprite_description": "stone floor"},
		"Chest": {"z_index": 10, "sprite_description": "a long description ".repeat(40)}}}

	# GridPanel is 640x640 with a 10x10 grid: 64 px per cell, row = y, column = x.
	_check(main._grid_cell_at(Vector2(5 * 64 + 10, 3 * 64 + 10)) == Vector2i(5, 3), "cell under point")
	_check(main._grid_cell_at(Vector2(-1, 10)) == Vector2i(-1, -1), "outside is no cell")

	main.input_buffer.text = "I walk to"
	main.input_buffer.set_caret_column(9)
	main._insert_tile_reference(Vector2i(5, 3))
	_check(main.input_buffer.text == "I walk to Row: 3, Column: 5", "inserted with a space: " + main.input_buffer.text)
	main.input_buffer.text = "throw the rock at"
	main.input_buffer.set_caret_column(17)
	main._insert_tile_reference(Vector2i(5, 3))
	_check(main.input_buffer.text == "throw the rock at Row: 3, Column: 5", "typed text gets only the coordinate: " + main.input_buffer.text)
	main.input_buffer.text = ""
	main._click_span_on = false
	main._insert_tile_reference(Vector2i(0, 9))
	_check(main.input_buffer.text == "go to Row: 9, Column: 0", "empty box fills the go-to command: " + main.input_buffer.text)

	# Clicks replace the coordinate just inserted, until the player types. A frame passes
	# between clicks, the way a real player does it (text_changed is delivered then).
	await process_frame
	main._insert_tile_reference(Vector2i(5, 3))
	await process_frame
	_check(main.input_buffer.text == "go to Row: 3, Column: 5", "second click replaces the coordinate and keeps go to: " + main.input_buffer.text)
	main.input_buffer.insert_text_at_caret(" now")
	await process_frame
	main._insert_tile_reference(Vector2i(1, 2))
	_check(main.input_buffer.text == "go to Row: 3, Column: 5 now Row: 2, Column: 1", "typing ends replace mode: " + main.input_buffer.text)
	await process_frame
	main._insert_tile_reference(Vector2i(4, 8))
	_check(main.input_buffer.text == "go to Row: 3, Column: 5 now Row: 8, Column: 4", "later clicks replace only the new coordinate: " + main.input_buffer.text)

	# A click while the box is not focused writes after the text already there.
	main.input_buffer.text = "I walk to"
	main.input_buffer.set_caret_column(0)
	main._place_caret_for_click_insert()
	main._insert_tile_reference(Vector2i(2, 7))
	_check(main.input_buffer.text == "I walk to Row: 7, Column: 2", "unfocused click inserts at the end: " + main.input_buffer.text)

	# Placeholder: the opening tick keeps the instruction; later ticks show the queue or "I wait".
	var opening := {"turn_number": 1, "live_clock": true, "chain_tick": 0, "pending_actions": ""}
	_check(main._prompt_placeholder_for(opening) == "Type any action (e.g., look around, open door, talk, hide...)", "first tick keeps the instruction")
	var queued := {"turn_number": 2, "live_clock": true, "chain_tick": 1, "pending_actions": "then force the door"}
	_check(main._prompt_placeholder_for(queued) == "then force the door", "queued next action is the placeholder")
	var waiting := {"turn_number": 3, "live_clock": true, "chain_tick": 2, "pending_actions": "wait (no new command from the player this tick; they hold still)"}
	_check(main._prompt_placeholder_for(waiting) == "I wait", "no queued action on a later tick is I wait")
	_check(main.live_countdown_label.offset_bottom <= main.input_buffer.offset_top - 8.0, "countdown sits above the prompt")
	_check(main.live_countdown_label.offset_top < main.live_countdown_label.offset_bottom, "countdown has height")
	var font_size: int = main.live_countdown_label.get_theme_font_size("font_size")
	_check(font_size == 18, "countdown font fits on two lines, got %d" % font_size)

	# Shift+Enter types a newline instead of sending.
	main.input_buffer.text = "Row: 9, Column: 0"
	main.input_buffer.set_caret_column(17)
	main.input_buffer.grab_focus()
	var shift_enter := InputEventKey.new()
	shift_enter.keycode = KEY_ENTER
	shift_enter.shift_pressed = true
	shift_enter.pressed = true
	main._input(shift_enter)
	_check(main.input_buffer.text == "Row: 9, Column: 0\n", "Shift+Enter inserts a newline")
	main.input_buffer.release_focus()

	main._select_tile(Vector2i(5, 3))
	_check(main._selected_cell == Vector2i(5, 3), "selected")
	_check(main.action_rules_label.text.contains("Chest"), "panel shows the selected tile")
	main._on_grid_mouse_exited()
	main._handle_grid_hover(Vector2.ZERO)
	_check(main._last_hovered_cell == Vector2i(5, 3) and main.action_rules_label.text.contains("Chest"), "hover ignored while pinned")

	# A turn in the same room keeps the selection; a new room clears it.
	main._on_state_received(main._current_state.duplicate())
	_check(main._selected_cell == Vector2i(5, 3), "kept on refresh")
	var other: Dictionary = main._current_state.duplicate()
	other["level_name"] = "b"
	main._on_state_received(other)
	_check(main._selected_cell == Vector2i(-1, -1), "cleared on level change")

	main._select_tile(Vector2i(1, 1))
	main._clear_tile_selection()
	_check(main._selected_cell == Vector2i(-1, -1), "Esc path clears")

	# Sending the command unpins the tile.
	main._select_tile(Vector2i(2, 2))
	main.input_buffer.text = "go to Row: 2, Column: 2"
	var fake := _FakeBackend.new()
	main._backend = fake
	main._submit_command()
	_check(main._selected_cell == Vector2i(-1, -1), "selection clears after send")
	_check(fake.sent == ["go to Row: 2, Column: 2"], "go-to command is sent: %s" % [fake.sent])

	main.queue_free()
	await process_frame
	if _failures == 0:
		print("test_tile_selection: OK")
	quit(1 if _failures > 0 else 0)
