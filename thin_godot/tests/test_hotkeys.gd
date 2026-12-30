extends SceneTree

## Headless test: hotkey prototype logic (coordinate text, when arrows/numbers act, target
## movement) and arrow/number keys filling the prompt bar on the play screen.
##   godot --headless --path thin_godot --script res://tests/test_hotkeys.gd

const Hotkeys := preload("res://scripts/hotkeys.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _key(code: int, echo: bool = false) -> InputEventKey:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	e.echo = echo
	return e


func _initialize() -> void:
	var hk = Hotkeys.new()

	_check(Hotkeys.coordinate_text(Vector2i(0, 9)) == "Row: 9, Column: 0", "coordinate matches tile click form")
	_check(Hotkeys.go_to_text(Vector2i(5, 3)) == "go to Row: 3, Column: 5", "go-to form matches empty-box click")
	_check(Hotkeys.parse_coordinate("Row: 3, Column: 5") == Vector2i(5, 3), "parse coordinate")
	_check(Hotkeys.parse_coordinate("I walk to Row: 3, Column: 5").x < 0, "sentence is not a bare coordinate")
	_check(Hotkeys.parse_target("go to Row: 3, Column: 5") == Vector2i(5, 3), "parse go-to form")
	_check(Hotkeys.is_go_to_form("go to Row: 3, Column: 5"), "detect go-to form")
	_check(not Hotkeys.is_go_to_form("Row: 3, Column: 5"), "bare coordinate is not go-to form")

	_check(Hotkeys.arrows_allowed(""), "arrows on empty bar")
	_check(Hotkeys.arrows_allowed("Row: 1, Column: 2"), "arrows on a coordinate")
	_check(Hotkeys.arrows_allowed("go to Row: 1, Column: 2"), "arrows on the go-to form")
	_check(not Hotkeys.arrows_allowed("look"), "arrows not on typed text")
	_check(hk.numbers_allowed(""), "numbers on empty bar")
	_check(hk.numbers_allowed("Row: 1, Column: 2"), "numbers on a coordinate")
	_check(hk.numbers_allowed("go to Row: 1, Column: 2"), "numbers on the go-to form")
	_check(hk.numbers_allowed("Look around"), "numbers on another slot's text")
	_check(not hk.numbers_allowed("look"), "numbers not on typed text")

	var dims := Vector2i(9, 9)
	var player := Vector2i(4, 7)
	_check(Hotkeys.next_target(Vector2i(-1, -1), player, Vector2i(0, -1), dims) == Vector2i(4, 6), "first arrow: neighbor above player")
	_check(Hotkeys.next_target(Vector2i(-1, -1), player, Vector2i(-1, 0), dims) == Vector2i(3, 7), "first arrow: neighbor left of player")
	_check(Hotkeys.next_target(Vector2i(-1, -1), Vector2i(0, 0), Vector2i(-1, 0), dims) == Vector2i(0, 0), "first arrow clamped to grid")
	_check(Hotkeys.next_target(player, player, Vector2i(0, -1), dims) == Vector2i(4, 6), "next arrow moves")
	_check(Hotkeys.next_target(Vector2i(0, 0), player, Vector2i(-1, -1), dims) == Vector2i(0, 0), "clamped to grid")

	_check(Hotkeys.find_player([["Moss", "Moss;PlayerBody"]]) == Vector2i(1, 0), "find player")

	# The server's copy replaces the in-memory slots; anything but nine slots is ignored.
	var served: Array = ["Stone Ward!", "Gale Push!", "a", "b", "c", "d", "", "", ""]
	_check(hk.apply_server_slots(served) and hk.slot_text(1) == "Stone Ward!", "server slots applied")
	_check(not hk.apply_server_slots([]) and hk.slot_text(2) == "Gale Push!", "a state without slots keeps them")
	_check(not hk.apply_server_slots(null), "no slots field keeps them")
	_check(not ("desktop_path" in hk) and not ("web_key" in hk), "no local hotkey storage")
	hk.reset_to_defaults()
	_check(hk.slot_text(1).is_empty() and hk.slot_text(3) == "Attack the nearest creature" and hk.slot_text(6) == "Look around", "new defaults")

	# Play screen.
	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	main._show_game_ui()
	var grid: Array = []
	for y in range(9):
		var row: Array = []
		for x in range(9):
			row.append("Moss")
		grid.append(row)
	grid[7][4] = "Moss;PlayerBody"
	main._current_state = {"grid": grid, "level_name": "hk", "objects": {}}
	main.hotkeys.slots = Hotkeys.DEFAULT_SLOTS.duplicate()
	main.input_buffer.text = ""

	main._input(_key(KEY_UP))
	_check(main.input_buffer.text == "Row: 6, Column: 4", "first Up selects the tile above the player: " + main.input_buffer.text)
	main._input(_key(KEY_RIGHT))
	_check(main.input_buffer.text == "Row: 6, Column: 5", "Right moves target: " + main.input_buffer.text)
	main._input(_key(KEY_RIGHT, true))
	_check(main.input_buffer.text == "Row: 6, Column: 5", "echo ignored")
	main._input(_key(KEY_4))
	_check(main.input_buffer.text == "Dodge away from the nearest threat", "4 fills slot 4: " + main.input_buffer.text)
	main._input(_key(KEY_3))
	_check(main.input_buffer.text == "Attack the nearest creature", "3 swaps to slot 3: " + main.input_buffer.text)
	main._input(_key(KEY_1))
	_check(main.input_buffer.text == "Attack the nearest creature", "empty slot ignored")
	main._on_state_received({"grid": grid, "level_name": "hk", "objects": {}, "hotkeys": ["Soothe!", "", "", "", "", "", "", "", ""]})
	_check(main.hotkeys.slot_text(1) == "Soothe!", "a state carries the seat's slots")
	main.hotkeys.slots = Hotkeys.DEFAULT_SLOTS.duplicate()
	main._current_state = {"grid": grid, "level_name": "hk", "objects": {}}
	main._set_hotkey_target(Vector2i(5, 6))
	main.input_buffer.text = "Attack the nearest creature"
	main.input_buffer.text = "hello"
	_check(not main._handle_hotkey(_key(KEY_3)), "digit on typed text is not a hotkey")
	_check(not main._handle_hotkey(_key(KEY_LEFT)), "arrow on typed text is not a hotkey")
	main.input_buffer.text = "Row: 2, Column: 2"
	main._input(_key(KEY_DOWN))
	_check(main.input_buffer.text == "Row: 3, Column: 2", "arrow continues from a coordinate in the bar: " + main.input_buffer.text)
	main._input(_key(KEY_ESCAPE))
	_check(main.input_buffer.text.is_empty() and main._hotkey_target.x < 0, "Esc clears target and bar")
	main.hover_instruction.grab_focus()
	_check(not main.hover_instruction.has_focus(), "description panel does not take keyboard focus")
	main.input_buffer.text = ""
	main._input(_key(KEY_UP))
	_check(main.input_buffer.text == "Row: 6, Column: 4", "arrows still work after clicking the description panel: " + main.input_buffer.text)
	main._input(_key(KEY_ESCAPE))

	# Empty-box click fills "go to …"; arrows keep that prefix, numbers and Esc still work.
	main.input_buffer.text = ""
	main._insert_tile_reference(Vector2i(2, 2))
	_check(main.input_buffer.text == "go to Row: 2, Column: 2", "click fills go-to: " + main.input_buffer.text)
	main._input(_key(KEY_DOWN))
	_check(main.input_buffer.text == "go to Row: 3, Column: 2", "arrow continues from go-to and keeps the prefix: " + main.input_buffer.text)
	main._input(_key(KEY_RIGHT))
	_check(main.input_buffer.text == "go to Row: 3, Column: 3", "further arrow keeps go to: " + main.input_buffer.text)
	main._input(_key(KEY_4))
	_check(main.input_buffer.text == "Dodge away from the nearest threat", "4 fills slot 4 from the go-to form: " + main.input_buffer.text)
	main.input_buffer.text = "go to Row: 3, Column: 3"
	main._set_hotkey_target(Vector2i(3, 3))
	main._input(_key(KEY_ESCAPE))
	_check(main.input_buffer.text.is_empty() and main._hotkey_target.x < 0, "Esc clears go-to target and bar")
	main.input_buffer.text = "go to Row: 4, Column: 4"
	main._set_hotkey_target(Vector2i(4, 4))
	main._reset_hotkey_target_for_turn()
	_check(main.input_buffer.text.is_empty() and main._hotkey_target.x < 0, "turn reset clears the go-to form")

	# Keyboard-only coordinate in a sentence: type, Esc, arrows, keep typing.
	main.input_buffer.text = "I harvest a mushroom, move to "
	main.input_buffer.grab_focus()
	main.input_buffer.set_caret_line(0)
	main.input_buffer.set_caret_column(main.input_buffer.text.length())
	main._input(_key(KEY_ESCAPE))
	_check(not main.input_buffer.has_focus(), "Esc releases the box focus")
	_check(main.input_buffer.text == "I harvest a mushroom, move to ", "Esc keeps the text")
	main._input(_key(KEY_UP))
	_check(main.input_buffer.text == "I harvest a mushroom, move to Row: 6, Column: 4", "arrow writes at the cursor: " + main.input_buffer.text)
	main._input(_key(KEY_DOWN))
	main._input(_key(KEY_RIGHT))
	_check(main.input_buffer.text == "I harvest a mushroom, move to Row: 7, Column: 5", "arrows replace the inserted coordinate: " + main.input_buffer.text)
	_check(main._hotkey_target == Vector2i(5, 7), "target follows")
	var typed := _key(KEY_COMMA)
	typed.unicode = 44
	main._input(typed)
	_check(main.input_buffer.has_focus(), "typing returns focus")
	_check(main.input_buffer.text == "I harvest a mushroom, move to Row: 7, Column: 5,", "typed key lands after the coordinate: " + main.input_buffer.text)
	_check(main._hotkey_target.x < 0, "target dropped once typing resumes")

	# Esc, arrow, Enter: back to the box without sending; Esc again drops the coordinate.
	main.input_buffer.text = "move to"
	main.input_buffer.set_caret_column(7)
	main._input(_key(KEY_ESCAPE))
	main._input(_key(KEY_LEFT))
	_check(main.input_buffer.text == "move to Row: 7, Column: 3", "space added after a word: " + main.input_buffer.text)
	main._input(_key(KEY_ENTER))
	_check(main.input_buffer.has_focus() and main.input_buffer.text == "move to Row: 7, Column: 3", "Enter returns focus without sending")
	main.input_buffer.text = "go to "
	main.input_buffer.grab_focus()
	main.input_buffer.set_caret_column(6)
	main._input(_key(KEY_ESCAPE))
	main._input(_key(KEY_UP))
	main._input(_key(KEY_ESCAPE))
	_check(main.input_buffer.text == "go to " and main._hotkey_target.x < 0 and not main.input_buffer.has_focus(), "Esc again drops the coordinate and target: " + main.input_buffer.text)
	main._kb_pick = false

	if _failures == 0:
		print("test_hotkeys: OK")
	else:
		printerr("test_hotkeys: %d failure(s)" % _failures)
	quit(1 if _failures > 0 else 0)
