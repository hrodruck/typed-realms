extends SceneTree

## Headless test for the tabbed Level Editor and the Smart Assistant feedback fixes:
## tabs + help, rules added at the top with focus, the obvious "thinking" state, the
## "not applied yet" guard, and the next-step hint after Accept.
##   godot --headless --path thin_godot --script res://tests/test_editor_tabs_and_assistant_feedback.gd

const Library := preload("res://scripts/level_library.gd")
const LevelData := preload("res://scripts/level_data.gd")
const AssistantPanel := preload("res://scripts/level_assistant_panel.gd")
const SCRATCH := "user://test_editor_tabs/"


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

	func validate_level_behaviors(_b: Dictionary) -> void:
		calls.append(["validate"])

	func apply_level(level: Dictionary) -> void:
		calls.append(["apply", level])

	func resolve_play_from_start(_n: String, _l: String = "") -> void:
		pass

	func ask_assistant(message: String, level: Dictionary, _h: Array = []) -> void:
		calls.append(["ask", message, level])


var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	Library.desktop_dir_override = SCRATCH
	await _test_editor_tabs()
	await _test_assistant_feedback()
	await _test_auto_load_current()
	await _test_reopen_note()
	await _test_renderer_keeps_old_sprite()
	_check(AssistantPanel.claims_change("Done! The room is now a meadow."), "claim detected")
	_check(not AssistantPanel.claims_change("Here are three ideas for a trap."), "ideas are not a claim")
	Library.desktop_dir_override = ""
	print("editor tabs and assistant feedback test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_editor_tabs() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	editor.show()
	var tabs: TabContainer = editor.tabs
	_check(tabs != null and tabs.get_tab_count() == 4, "four tabs")
	if tabs == null:
		return
	var titles: Array = []
	for i in tabs.get_tab_count():
		titles.append(tabs.get_tab_title(i))
	_check(titles == ["Grid", "Objects", "Behaviors", "Scenes"], "tab titles (got %s)" % str(titles))
	_check(tabs.current_tab == 0, "opens on the Grid tab")
	for i in 4:
		var page: Node = editor._tab_pages[i]
		_check(page.get_child(0).name == "PlainWordsBanner" and page.get_child(0).text == "Describe anything in plain words. The game will try to make it real.", "tab %d starts with the plain-words banner" % i)
		_check(page.get_child(1).name == "Help", "tab %d has help bullets under the banner" % i)
	var levels_page: Node = editor._tab_pages[3]
	_check(levels_page.is_ancestor_of(editor.library_list), "library lives in the Levels tab")
	_check(levels_page.is_ancestor_of(editor.level_name_edit), "level name lives in the Levels tab")
	_check(editor.library_list.get_parent().get_index() > editor.level_name_edit.get_index(), "library comes after the level section")
	_check(editor._tab_pages[2].is_ancestor_of(editor.behaviors_container), "behaviors in the Behaviors tab")
	_check(editor._tab_pages[1].is_ancestor_of(editor.objects_container), "objects in the Objects tab")
	_check(editor._tab_pages[0].is_ancestor_of(editor.grid_container), "grid in the Grid tab")
	var grid_page: Node = editor._tab_pages[0]
	_check(grid_page.find_child("GridLoadTemplateButton", true, false) != null, "Load template on the Grid tab")
	var link: LinkButton = grid_page.find_child("GoToLevelsLink", true, false)
	_check(link != null and link.text.begins_with("Save, upload, download and manage scenes in the Scenes tab"), "pointer to the Scenes tab")
	if link:
		link.pressed.emit()
		_check(tabs.current_tab == 3, "the pointer switches to Levels")
	var asked: Array = []
	editor.smart_assistant_requested.connect(func(l: Dictionary) -> void: asked.append(l))
	var ask_btn: Button = grid_page.find_child("AskAssistantButton", true, false)
	_check(ask_btn != null and ask_btn.text.begins_with("Or just tell the assistant what you want"), "assistant entry point on the Grid tab")

	var tpl := LevelData.load_template()
	editor._populate_from_level(tpl)
	if ask_btn:
		ask_btn.pressed.emit()
		_check(asked.size() == 1 and asked[0].get("Grid", []).size() == tpl["Grid"].size(), "assistant gets the level as edited")
	tabs.current_tab = 0
	var row: HBoxContainer = editor.add_rule_at_top()
	await process_frame
	await process_frame
	_check(editor.behaviors_container.get_child(0) == row, "new rule is first")
	_check(tabs.current_tab == 2, "switches to Behaviors")
	_check((row.get_node("ValueEdit") as TextEdit).has_focus(), "rule text box focused")
	_check((row.get_node("KeyEdit") as LineEdit).text == "NewRule", "unique default name")
	var row2: HBoxContainer = editor.add_rule_at_top()
	_check((row2.get_node("KeyEdit") as LineEdit).text == "NewRule2", "second default name is unique")
	editor.queue_free()


func _test_assistant_feedback() -> void:
	var screen = load("res://scripts/smart_assistant_screen.gd").new()
	root.add_child(screen)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	screen.set_backend(fake)
	screen.show()
	var level := LevelData.load_template()
	level["level_name"] = "meadow_test"
	screen.set_level(level)
	var panel = screen.assistant_panel

	panel.send("Turn the room into a meadow")
	_check(panel._send_button.disabled and panel._send_button.text == "Thinking...", "Send shows Thinking")
	_check(panel._status.text.begins_with("The assistant is thinking"), "prominent thinking message")
	_check(panel._pulse != null, "thinking message pulses")

	# The model claims a change without a patch: say the scene is unchanged.
	fake.assistant_replied.emit({"reply": "Done! The room is now a meadow.", "patch": null, "level": null, "summary": "", "patch_error": ""})
	_check(panel._send_button.text == "Send" and not panel._send_button.disabled, "Send restored")
	_check(panel._pulse == null and panel._status.text.is_empty(), "thinking cleared")
	_check(panel.log_text().contains("scene is unchanged"), "unbacked claim flagged")

	# A real proposal: Apply is refused until Accept; Accept points at Apply & Play Room.
	panel.send("Make the floor grass")
	var patched: Dictionary = fake.calls[-1][2].duplicate(true)
	patched["Objects"]["Floor"]["sprite_description"] = "lush meadow grass"
	fake.assistant_replied.emit({"reply": "This patch makes the floor grass.", "patch": {"ops": [{"op": "set_object", "name": "Floor", "value": patched["Objects"]["Floor"]}]}, "level": patched, "summary": "set Floor", "patch_error": ""})
	_check(panel.log_text().contains("Nothing changes until you accept"), "proposal explained in chat")
	_check(screen.next_step_label.visible and screen.next_step_label.text.contains("Accept change"), "next step: accept")
	var applies_before := fake.calls.filter(func(c): return c[0] == "apply").size()
	screen._on_apply_pressed()
	_check(fake.calls.filter(func(c): return c[0] == "apply").size() == applies_before, "apply blocked while a proposal waits")
	_check(screen.error_label.text.contains("not applied yet"), "explains why apply did nothing")
	panel._on_accept_pressed()
	_check(screen.next_step_label.text.contains("Apply & Play Scene"), "next step after accept")
	_check(str(screen.current_level()["Objects"]["Floor"]["sprite_description"]) == "lush meadow grass", "accepted change is the working level")
	screen._on_apply_pressed()
	_check(fake.calls[-1][0] == "apply", "apply goes through after accept")
	screen.queue_free()
	fake.queue_free()
	Library.delete_level("meadow_test")


class SnapshotBackend extends Node:
	signal level_snapshot_received(data: Dictionary)
	signal error_occurred(message: String)
	var session_id := ""
	var snapshots := 0

	func fetch_level_snapshot() -> void:
		snapshots += 1


func _test_auto_load_current() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	var fake := SnapshotBackend.new()
	root.add_child(fake)
	editor._backend = fake
	editor.open()
	await process_frame
	await process_frame
	_check(fake.snapshots == 0, "waits for the session before loading")
	fake.session_id = "s1"
	await create_timer(1.2).timeout
	_check(fake.snapshots == 1, "opening with nothing loaded loads the current level")
	editor.queue_free()
	fake.queue_free()
	await process_frame


class ValidateBackend extends Node:
	signal level_snapshot_received(data: Dictionary)
	signal error_occurred(message: String)
	var session_id := "s1"
	var snapshots := 0
	var validates := 0

	func fetch_level_snapshot() -> void:
		snapshots += 1

	func validate_level_behaviors(_b: Dictionary) -> void:
		validates += 1


## Reopening after a test run shows the saved design (by design) and says so.
func _test_reopen_note() -> void:
	var Library := preload("res://scripts/level_library.gd")
	Library.desktop_dir_override = "user://test_editor_reopen/"
	var tpl := LevelData.load_template()
	Library.save_level("meadow_note", tpl)
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	var fake := ValidateBackend.new()
	root.add_child(fake)
	editor._backend = fake
	editor.open("meadow_note")
	await process_frame
	await process_frame
	_check(fake.validates == 1 and fake.snapshots == 0, "reopen loads the saved design, not the live game")
	editor._on_level_validate_approved()
	_check(editor.status_label.visible and editor.status_label.text.contains("saved design of meadow_note") and editor.status_label.text.contains("Load Current"), "editor says it shows the saved design: " + editor.status_label.text)
	editor._on_load_current_pressed()
	_check(fake.snapshots == 1, "Load Current asks for the live game")
	editor._on_level_snapshot_received(tpl)
	editor._on_level_validate_approved()
	_check(not editor.status_label.text.contains("saved design"), "no saved-design note after Load Current")
	editor.queue_free()
	fake.queue_free()
	await process_frame


class SpriteBackend extends Node:
	signal sprite_loaded(object_name: String, size: int, image: Image)
	signal sprite_failed(object_name: String, size: int, retry_in_sec: float)
	var session_id := "s1"
	var fetches: Array = []

	func fetch_sprite(url: String, obj: String, size: int) -> void:
		fetches.append(obj)


## A changed sprite_description keeps the old picture until the new one arrives, and a failed
## fetch is retried without waiting for another turn.
func _test_renderer_keeps_old_sprite() -> void:
	var fake := SpriteBackend.new()
	root.add_child(fake)
	var renderer := GridRenderer.new()
	root.add_child(renderer)
	var rect := TextureRect.new()
	root.add_child(rect)
	renderer.setup(rect, fake)
	var grid := [["Sheep"]]
	var objs := {"Sheep": {"z_index": 1, "in_grid": true, "state": "grazing", "sprite_description": "white sheep grazing"}}
	renderer.render_grid(grid, objs)
	_check(fake.fetches == ["Sheep"], "first sprite requested")
	var old_img := Image.create(64, 64, false, Image.FORMAT_RGBA8)
	fake.sprite_loaded.emit("Sheep", 64, old_img)
	var objs2 := {"Sheep": {"z_index": 1, "in_grid": true, "state": "happy", "sprite_description": "white sheep nuzzling"}}
	renderer.render_grid(grid, objs2)
	_check(fake.fetches.size() == 2, "new look requested")
	_check(renderer._sprite_cache.get("Sheep") == old_img, "old picture kept while the new one loads")
	fake.sprite_failed.emit("Sheep", 64, 0.0)
	await create_timer(0.2).timeout
	_check(fake.fetches.size() == 3, "failed sprite retried without a new turn")
	var new_img := Image.create(64, 64, false, Image.FORMAT_RGBA8)
	fake.sprite_loaded.emit("Sheep", 64, new_img)
	renderer.render_grid(grid, objs2)
	_check(renderer._sprite_cache.get("Sheep") == new_img and fake.fetches.size() == 3, "new picture shown, no extra fetch")
	renderer.queue_free()
	rect.queue_free()
	fake.queue_free()
	await process_frame
