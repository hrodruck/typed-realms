extends SceneTree

## Headless test for the Smart Assistant screen, its isolation from the Level Editor, and the
## main screen's Smart Assistant button (no network: a fake backend answers by hand).
##   godot --headless --path thin_godot --quit-after 3000 --script res://tests/test_smart_assistant_screen.gd

const Library := preload("res://scripts/level_library.gd")
const SCRATCH := "user://test_smart_assistant_screen/"

# Loaded at run time: these scripts use the BackendClient autoload.
var Screen: GDScript
var Editor: GDScript


class FakeBackend extends Node:
	signal level_snapshot_received(data: Dictionary)
	signal level_validate_approved()
	signal level_validate_rejected(detail: String)
	signal level_applied()
	signal level_apply_rejected(detail: String)
	signal error_occurred(message: String)
	signal play_from_start_resolved(result: Dictionary)
	signal assistant_replied(data: Dictionary)
	signal assistant_failed(message: String, quota_exhausted: bool)
	var session_id := "fake-session"
	var calls: Array = []

	func fetch_level_snapshot() -> void:
		calls.append(["snapshot"])

	func validate_level_behaviors(behaviors: Dictionary) -> void:
		calls.append(["validate", behaviors])

	func apply_level(level: Dictionary) -> void:
		calls.append(["apply", level])

	func resolve_play_from_start(level_name: String, last_entrypoint: String = "") -> void:
		calls.append(["resolve", level_name, last_entrypoint])

	func ask_assistant(message: String, level: Dictionary, history: Array = []) -> void:
		calls.append(["ask", message, level, history])

	func last(kind: String) -> Array:
		for i in range(calls.size() - 1, -1, -1):
			if calls[i][0] == kind:
				return calls[i]
		return []


var _failures := 0
var _reached_end := false
var _saved: Array = []
var _played: Array = []
var _closed := 0
var _editor_saved: Array = []


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _on_saved(data: Dictionary) -> void:
	_saved.append(data)


func _on_played(entrypoint: String, level_name: String) -> void:
	_played.append([entrypoint, level_name])


func _on_closed() -> void:
	_closed += 1


func _on_editor_saved(data: Dictionary) -> void:
	_editor_saved.append(data)


func _initialize() -> void:
	Screen = load("res://scripts/smart_assistant_screen.gd")
	Editor = load("res://scripts/level_editor_screen.gd")
	for f in ["level_library.json", "level_versions.json", "last_entrypoint.txt"]:
		if FileAccess.file_exists(SCRATCH.path_join(f)):
			DirAccess.remove_absolute(SCRATCH.path_join(f))
	Library.desktop_dir_override = SCRATCH
	_test_pure()
	await _test_screen_flow()
	await _test_signal_isolation()
	await _test_main_button()
	Library.desktop_dir_override = ""
	_check(_reached_end, "tests ran to the end (a script error stops them early)")
	print("smart assistant screen test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _template(level_name: String) -> Dictionary:
	var level: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://data/level_template.json"))
	level["level_name"] = level_name
	return level


func _test_pure() -> void:
	var level := {"InitialMessage": "A damp cellar.", "Grid": [["Floor", "Floor;Rat"], ["Floor;Wall", ""]],
		"Objects": {"Floor": {"z_index": 10, "state": "stone"}, "Rat": {"z_index": 60, "state": "hungry"},
			"Wall": {"z_index": 50, "state": "solid"}}, "Behaviors": {"Combat": "x", "Rats": "y"}}
	var summary: String = Screen.level_summary(level)
	_check(summary.contains("Intro: A damp cellar."), "summary intro: " + summary)
	_check(summary.contains("Grid: 2 rows x 2 cols"), "summary grid size")
	_check(summary.contains("Objects (3): Floor (stone), Rat (hungry), Wall (solid)"), "summary objects: " + summary)
	_check(summary.contains("Behaviors (2): Combat, Rats"), "summary behaviors")
	_check(summary.contains("Simulator: server default") and summary.contains("Arrival: server default"), "summary shows default models")
	_check(summary.contains("Speculate: server default"), "summary shows default speculation")
	level["LLM"] = {"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "low"}
	_check(Screen.level_summary(level).contains("inkling-2-small"), "summary shows the scene simulator")
	var pic: String = Screen.grid_overview(level)
	var lines := pic.split("\n")
	_check(lines[0] == "FR" and lines[1] == "W.", "grid picture uses the top object per cell: %s" % pic)
	_check(lines[2].contains("F=Floor") and lines[2].contains("R=Rat") and lines[2].contains("W=Wall"), "legend: " + lines[2])
	var clash := {"Grid": [["Rat", "Rope"]], "Objects": {}}
	_check((Screen.grid_overview(clash) as String).begins_with("Rr"), "clashing initials get distinct codes")


func _test_screen_flow() -> void:
	var screen: Control = Screen.new()
	root.add_child(screen)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	screen.set_backend(fake)
	screen.closed.connect(_on_closed)
	screen.level_saved.connect(_on_saved)
	screen.play_from_start_requested.connect(_on_played)

	# UI built in code.
	_check(not screen.visible, "starts hidden")
	_check(screen.get_node_or_null("Dimmer") is ColorRect, "dimmer")
	_check(screen.get_node_or_null("Panel") is PanelContainer, "panel")
	var left: Control = screen.find_child("LeftPane", true, false)
	_check(left != null and left.custom_minimum_size.x == 400, "left pane ~400px")
	_check(screen.assistant_panel != null and screen.assistant_panel.size_flags_horizontal == Control.SIZE_EXPAND_FILL, "assistant panel expands on the right")
	for b in [screen.load_current_button, screen.load_template_button, screen.upload_button, screen.download_button,
			screen.load_library_button, screen.delete_library_button, screen.restore_version_button,
			screen.apply_button, screen.play_from_start_button, screen.close_button]:
		_check(b is Button and b.is_inside_tree(), "button built: %s" % (b.text if b else "null"))
	_check(screen.apply_button.text == "Apply & Play Scene" and screen.play_from_start_button.text == "Play from start", "action labels")
	var panel = screen.assistant_panel
	var panel_buttons: Array = []
	for n in panel.find_children("*", "Button", true, false):
		panel_buttons.append(n.text)
	_check(not panel_buttons.has("Close"), "embedded chat has no Close button of its own: %s" % str(panel_buttons))

	# open(): loads the session level (snapshot, then the safety check).
	var room := _template("cellar")
	screen.open()
	await process_frame
	_check(screen.visible, "open shows the screen")
	_check(fake.last("snapshot").size() == 1 and screen.is_busy(), "asks the server for the current level")
	fake.level_snapshot_received.emit(room)
	_check(fake.last("validate").size() == 2, "runs the content-safety check")
	fake.level_validate_approved.emit()
	_check(not screen.is_busy(), "not busy after load")
	_check(screen.level_name_edit.text == "cellar" and screen.title_label.text.ends_with("cellar"), "name and title")
	_check(screen.summary_label.text.contains("Grid: ") and not screen.grid_label.text.is_empty(), "summary shown")
	_check(fake.last("resolve").size() == 3 and fake.last("resolve")[1] == "cellar", "start rooms requested")

	# Accept saves a version and updates the summary; Undo reverts as a new version.
	panel.send("Add a lantern")
	var sent: Dictionary = fake.last("ask")[2]
	_check(sent["level_name"] == "cellar", "chat sends the working level")
	var patched: Dictionary = sent.duplicate(true)
	patched["Behaviors"]["LanternRule"] = "The lantern lights the room."
	patched["Objects"]["Lantern"] = {"z_index": 80, "in_grid": true, "state": "lit", "sprite_description": "a brass lantern"}
	fake.assistant_replied.emit({"reply": "Added.", "patch": {"ops": []}, "level": patched, "summary": "add Lantern"})
	_check(panel.diff_row_count() == 2, "diff rows (got %d)" % panel.diff_row_count())
	panel._on_accept_pressed()
	_check(Library.get_level("cellar").get("Behaviors", {}).has("LanternRule"), "Accept saved to the library")
	_check(Library.list_versions("cellar").size() == 1 and Library.list_versions("cellar")[0]["summary"] == "add Lantern", "version with summary")
	_check(screen.summary_label.text.contains("LanternRule") and screen.summary_label.text.contains("Lantern (lit)"), "summary updated after Accept")
	_check(screen.visible, "Accept keeps the screen open")
	_check(screen.version_list.item_count == 1, "versions listed")
	panel._on_undo_pressed()
	_check(not screen.summary_label.text.contains("LanternRule"), "summary updated after Undo")
	_check(Library.list_versions("cellar").size() == 2, "Undo saved a new version")

	# Accept refuses when the level changed while waiting.
	panel.send("Spooky intro")
	screen.entrypoint_check.button_pressed = not screen.entrypoint_check.button_pressed
	var spooky: Dictionary = fake.last("ask")[2].duplicate(true)
	spooky["InitialMessage"] = "A cold draft..."
	fake.assistant_replied.emit({"reply": "Done.", "patch": {"ops": []}, "level": spooky, "summary": "set intro"})
	panel._on_accept_pressed()
	_check(not panel.pending.is_empty() and Library.list_versions("cellar").size() == 2, "refused Accept saves nothing")
	panel._on_undo_pressed()
	screen.entrypoint_check.button_pressed = not screen.entrypoint_check.button_pressed

	# Restore version 1 (with the lantern): loads it after the safety check.
	screen._refresh_library_list("cellar")
	var idx := -1
	for i in range(screen.version_list.item_count):
		if int(screen.version_list.get_item_metadata(i)) == 1:
			idx = i
	screen.version_list.select(idx)
	screen._on_restore_version_pressed()
	_check(Library.list_versions("cellar").size() == 3, "restore adds a version")
	fake.level_validate_approved.emit()
	_check(screen.summary_label.text.contains("LanternRule"), "summary updated after Restore")
	_check(screen.version_list.item_count == 3, "version list refreshed")

	# Apply & Play Room: saves, applies, closes on level_applied and emits level_saved.
	screen.level_name_edit.text = "cellar_two"
	screen._on_apply_pressed()
	_check(fake.last("apply").size() == 2 and fake.last("apply")[1]["level_name"] == "cellar_two", "apply_level called")
	_check(not Library.get_level("cellar_two").is_empty(), "saved to the library before applying")
	_check(screen.visible and screen.is_busy(), "waits for the server")
	fake.level_applied.emit()
	_check(_saved.size() == 1 and _saved[0]["level_name"] == "cellar_two", "level_saved emitted")
	_check(not screen.visible and _closed == 1, "closed after apply")

	# Reopen on a library level (as after Play from start), then Play from start.
	var start := _template("first_room")
	start["Entrypoint"] = true
	Library.save_level("first_room", start)
	screen.open("cellar")
	await process_frame
	_check(screen.selected_library_name() == "cellar" and fake.last("validate").size() == 2, "reopen loads the library level")
	fake.level_validate_approved.emit()
	_check(screen.level_name_edit.text == "cellar", "reopened level shown")
	fake.play_from_start_resolved.emit({"ok": true, "level": "cellar", "entrypoint": "first_room", "candidates": ["first_room"]})
	_check(screen.start_option.get_item_text(screen.start_option.selected) == "first_room", "start room chosen")
	screen._on_play_from_start_pressed()
	_check(_played == [["first_room", "cellar"]], "play_from_start_requested: %s" % str(_played))
	_check(not screen.visible and _closed == 2, "closed for play from start")
	_check(Library.get_last_entrypoint() == "first_room", "last entrypoint remembered")

	# Errors and rejections while open; nothing while closed.
	screen.open("cellar")
	await process_frame
	fake.level_validate_rejected.emit("Rule 'Evil' is a prompt injection.")
	_check(screen.error_label.visible and screen.error_label.text.contains("prompt injection"), "rejection shown")
	screen.close()
	fake.error_occurred.emit("ignored")
	_check(not screen.error_label.text.contains("ignored"), "errors ignored while hidden")

	screen.queue_free()
	fake.queue_free()
	await process_frame


func _test_signal_isolation() -> void:
	var bc: Node = root.get_node_or_null("BackendClient")
	_check(bc != null, "BackendClient autoload present")
	if bc == null:
		return
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	var screen: Control = Screen.new()
	root.add_child(screen)
	await process_frame
	_check(not ("_assistant_panel" in editor) and not ("_assistant_button" in editor), "Level Editor has no assistant")
	_check(screen.backend == bc, "screen listens to BackendClient")
	_saved.clear()
	_editor_saved.clear()
	screen.level_saved.connect(_on_saved)
	editor.level_saved.connect(_on_editor_saved)
	var level := _template("iso_room")

	# Both hidden: every backend signal is ignored.
	screen._pending = Screen.Pending.APPLY
	screen._pending_level = level
	editor._pending_action = Editor.PendingAction.SAVE
	editor._pending_level_data = level
	bc.level_applied.emit()
	bc.level_validate_approved.emit()
	bc.level_validate_rejected.emit("x")
	bc.level_apply_rejected.emit("x")
	bc.error_occurred.emit("x")
	bc.play_from_start_resolved.emit({"ok": true, "level": "", "entrypoint": "zzz"})
	bc.level_snapshot_received.emit(level)
	_check(_saved.is_empty() and _editor_saved.is_empty(), "hidden screens ignore level_applied")
	_check(screen._pending == Screen.Pending.APPLY and editor._pending_action == Editor.PendingAction.SAVE, "hidden screens keep their state")
	_check(not screen.error_label.visible and not editor.error_label.visible, "hidden screens ignore errors")

	# Only the Smart Assistant is open: it handles level_applied, the editor does not.
	screen.show()
	bc.level_applied.emit()
	_check(_saved.size() == 1 and _editor_saved.is_empty(), "only the visible screen applies")
	_check(editor._pending_action == Editor.PendingAction.SAVE, "editor untouched")

	# Only the editor is open.
	editor.show()
	bc.level_applied.emit()
	_check(_editor_saved.size() == 1 and _saved.size() == 1, "editor handles it when it is the visible one")
	editor.queue_free()
	screen.queue_free()
	await process_frame


func _test_main_button() -> void:
	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	var button: Button = main.get_node_or_null("UICanvas/SmartAssistantButton")
	_check(button != null and button == main.smart_assistant_button, "Smart Assistant button in UICanvas")
	if button:
		_check(button.text == "Smart Assistant", "button label")
		_check(button.anchor_left == 1.0 and button.anchor_right == 1.0 and button.offset_left == -150.0
			and button.offset_top == 10.0 and button.offset_right == -10.0 and button.offset_bottom == 40.0, "Cheat Mode's slot")
	var screen = main.get_node_or_null("UICanvas/SmartAssistantScreen")
	_check(screen != null and screen == main.smart_assistant_screen, "screen attached in UICanvas")
	main._show_game_ui()
	_check(button.visible and not main.cheat_mode_button.visible, "button visible with the game UI; Cheat Mode hidden")
	_check(main.debug_button.visible and main.level_editor_button.visible, "Debug and Level Editor buttons kept")
	main._hide_game_ui()
	_check(not button.visible, "button hidden with the game UI")
	main._show_game_ui()
	main._editor_return_level = "cellar"
	main._on_smart_assistant_button_pressed()
	_check(screen.visible and screen._reopen_level == "cellar", "button opens the screen on the return level")
	_check(not button.visible, "game UI hidden while open")
	screen.close()
	_check(button.visible and not main.cheat_mode_button.visible, "closing restores the game UI")
	main.queue_free()
	await process_frame
	_reached_end = true