extends SceneTree

## Headless test: the Player View history arrows (older / newer), pinning, and Latest.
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
	# Headless windows start tiny; give the panel a play-screen size before layout checks.
	np.size = Vector2(420, 255)
	np._place_controls()
	await process_frame
	var older: Button = np._older_button
	var newer: Button = np._newer_button
	var latest: Button = np._latest_button
	_check(older != null and newer != null, "arrows exist")
	_check(latest != null, "Latest button exists")
	_check(older.disabled and newer.disabled, "both arrows disabled with no history")
	_check(latest.disabled, "Latest disabled with no history")
	_check(older.position.x >= 0.0 and older.position.x + older.size.x <= np.size.x, "older arrow sits inside the panel")
	_check(newer.position.x >= 0.0 and newer.position.x + newer.size.x <= np.size.x, "newer arrow sits inside the panel")
	_check(latest.position.x >= 0.0 and latest.position.x + latest.size.x <= np.size.x + 1.0, "Latest sits inside the panel")
	_check(latest.position.y + latest.size.y <= np.size.y + 1.0, "Latest sits inside the panel vertically")
	_check(older.z_index > 0 and newer.z_index > 0 and latest.z_index > 0, "history controls draw above the text")
	var box: StyleBox = np.get_theme_stylebox("normal")
	_check(box.content_margin_left >= older.position.x + older.size.x, "text starts right of the older arrow")
	_check(np.size.x - box.content_margin_right <= newer.position.x, "text ends left of the newer arrow")
	_check(box.content_margin_bottom >= latest.size.y, "text leaves room for Latest")

	main._show_narrative("First view.", false)
	_check(older.disabled and newer.disabled, "one view: both disabled")
	_check(latest.disabled and latest.text == "Latest", "one view: Latest dimmed")
	main._show_narrative("Second view.", false)
	main._show_narrative("Second view.", false)  # the same text again is not a new entry
	main._show_narrative("Third view.", false)
	_check(np._history.size() == 3, "three views kept: %d" % np._history.size())
	_check(not older.disabled and newer.disabled, "at the newest: older enabled, newer disabled")
	_check(latest.disabled, "at the newest: Latest disabled")

	older.pressed.emit()
	_check(np.get_parsed_text() == "Second view.", "left shows the older view: " + np.get_parsed_text())
	_check(not older.disabled and not newer.disabled, "in the middle both enabled")
	_check(not latest.disabled and latest.text == "Latest (1)", "behind by one: " + latest.text)
	older.pressed.emit()
	_check(np.get_parsed_text() == "First view.", "left again: " + np.get_parsed_text())
	_check(older.disabled and not newer.disabled, "at the oldest: older disabled")
	_check(latest.text == "Latest (2)", "behind by two: " + latest.text)
	newer.pressed.emit()
	_check(np.get_parsed_text() == "Second view.", "right shows the newer view")

	# A new Player View stays pinned on the past entry the player is reading.
	main._show_narrative("Fourth view.", false)
	_check(np._history.size() == 4, "fourth view recorded while pinned")
	_check(np._history_index == 1, "pinned index stays on Second view: %d" % np._history_index)
	_check(np.get_parsed_text() == "Second view.", "pinned display stays on Second view: " + np.get_parsed_text())
	_check(latest.text == "Latest (2)", "two newer entries after pin: " + latest.text)
	older.pressed.emit()
	main._on_narration_streamed("Fifth view is")
	_check(np.get_parsed_text() == "First view.", "streaming does not unpin: " + np.get_parsed_text())
	main._show_narrative("Fifth view is written.", false)
	_check(np._history.size() == 5 and np._history[-1] == "Fifth view is written.", "streamed view recorded once finished")
	_check(np.get_parsed_text() == "First view.", "finished stream stays pinned: " + np.get_parsed_text())
	_check(latest.text == "Latest (4)", "four newer after pin: " + latest.text)

	latest.pressed.emit()
	_check(np._history_index == 4 and np.get_parsed_text() == "Fifth view is written.", "Latest jumps to the newest")
	_check(latest.disabled and newer.disabled, "Latest resumes auto-follow")

	older.pressed.emit()
	_check(np.get_parsed_text() == "Fourth view.", "back one from newest")
	newer.pressed.emit()
	_check(np._history_index == 4 and latest.disabled, "Next to the newest resumes auto-follow")
	main._show_narrative("Sixth view.", false)
	_check(np._history_index == 5 and np.get_parsed_text() == "Sixth view.", "following latest auto-advances")

	# Narrow panel: Latest still fits.
	np.size = Vector2(220, 180)
	np._place_controls()
	_check(latest.position.x >= 0.0 and latest.position.x + latest.size.x <= np.size.x + 1.0, "Latest fits a narrow panel")

	if _failures == 0:
		print("test_player_view_history: OK")
	else:
		printerr("test_player_view_history: %d failure(s)" % _failures)
	quit(1 if _failures > 0 else 0)
