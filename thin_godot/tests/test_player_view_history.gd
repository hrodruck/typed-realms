extends SceneTree

## Headless test: the Player View history arrows (older / newer) on the play screen.
##   godot --headless --path thin_godot --script res://tests/test_player_view_history.gd

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	main._show_game_ui()
	var np = main.narrative_panel
	await process_frame
	var older: Button = np._older_button
	var newer: Button = np._newer_button
	_check(older != null and newer != null, "arrows exist")
	_check(older.disabled and newer.disabled, "both arrows disabled with no history")
	_check(older.position.x >= 0.0 and older.position.x + older.size.x <= np.size.x, "older arrow sits inside the panel")
	_check(newer.position.x >= 0.0 and newer.position.x + newer.size.x <= np.size.x, "newer arrow sits inside the panel")
	_check(older.z_index > 0 and newer.z_index > 0, "arrows draw above the text")
	var box: StyleBox = np.get_theme_stylebox("normal")
	_check(box.content_margin_left >= older.position.x + older.size.x, "text starts right of the older arrow")
	_check(np.size.x - box.content_margin_right <= newer.position.x, "text ends left of the newer arrow")

	main._show_narrative("First view.", false)
	_check(older.disabled and newer.disabled, "one view: both disabled")
	main._show_narrative("Second view.", false)
	main._show_narrative("Second view.", false)  # the same text again is not a new entry
	main._show_narrative("Third view.", false)
	_check(np._history.size() == 3, "three views kept: %d" % np._history.size())
	_check(not older.disabled and newer.disabled, "at the newest: older enabled, newer disabled")

	older.pressed.emit()
	_check(np.get_parsed_text() == "Second view.", "left shows the older view: " + np.get_parsed_text())
	_check(not older.disabled and not newer.disabled, "in the middle both enabled")
	older.pressed.emit()
	_check(np.get_parsed_text() == "First view.", "left again: " + np.get_parsed_text())
	_check(older.disabled and not newer.disabled, "at the oldest: older disabled")
	newer.pressed.emit()
	_check(np.get_parsed_text() == "Second view.", "right shows the newer view")

	# A new Player View jumps back to the newest.
	main._show_narrative("Fourth view.", false)
	_check(np._history_index == 3 and not older.disabled and newer.disabled, "new view jumps to the newest")
	older.pressed.emit()
	main._on_narration_streamed("Fifth view is")
	_check(np._history_index == 3 and newer.disabled, "a streaming view jumps to the newest")
	main._show_narrative("Fifth view is written.", false)
	_check(np._history.size() == 5 and np._history[-1] == "Fifth view is written.", "streamed view recorded once finished")

	if _failures == 0:
		print("test_player_view_history: OK")
	else:
		printerr("test_player_view_history: %d failure(s)" % _failures)
	quit(1 if _failures > 0 else 0)
