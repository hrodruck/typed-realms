extends SceneTree

## Headless test: a scene opened with Load Current is saved as a live edit (mode "live" with its
## base_id); a library or template copy keeps the replace path; a live answer reaches level_saved.
##   godot --headless --path thin_godot --script res://tests/test_live_edit_ui.gd

const Library := preload("res://scripts/level_library.gd")
const LevelData := preload("res://scripts/level_data.gd")
const SCRATCH := "user://test_live_edit_ui/"


class FakeBackend extends Node:
	signal error_occurred(message: String)
	signal level_applied
	signal level_apply_rejected(detail: String)
	signal level_validate_approved
	signal level_validate_rejected(detail: String)
	signal level_snapshot_received(data: Dictionary)
	var session_id := "fake-session"
	var calls: Array = []
	var last_apply_result: Dictionary = {}

	func apply_level(level: Dictionary) -> void:
		calls.append({"type": "apply", "level": level})

	func validate_level_behaviors(_behaviors: Dictionary) -> void:
		calls.append({"type": "validate"})

	func fetch_level_snapshot() -> void:
		calls.append({"type": "snapshot"})

	func last_apply() -> Dictionary:
		for i in range(calls.size() - 1, -1, -1):
			if calls[i]["type"] == "apply":
				return calls[i]["level"]
		return {}


var _failures := 0
var _saved: Array = []


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _on_saved(data: Dictionary) -> void:
	_saved.append(data)


func _initialize() -> void:
	Library.desktop_dir_override = SCRATCH
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	editor._backend = fake
	fake.level_applied.connect(editor._on_level_applied)
	fake.level_validate_approved.connect(editor._on_level_validate_approved)
	fake.level_snapshot_received.connect(editor._on_level_snapshot_received)
	editor.level_saved.connect(_on_saved)
	editor.show()

	# Load Current: the snapshot carries base_id and edit_version.
	var snap := LevelData.load_template()
	snap["level_name"] = "live_room"
	snap["base_id"] = "abc123"
	snap["edit_version"] = 2
	editor._on_load_current_pressed()
	fake.level_snapshot_received.emit(snap)
	fake.level_validate_approved.emit()
	_check(editor.status_label.text.contains("updates it live"), "status says the save is live: " + editor.status_label.text)
	editor._on_save_pressed()
	var sent := fake.last_apply()
	_check(sent.get("mode", "") == "live" and sent.get("base_id", "") == "abc123" and int(sent.get("edit_version", -1)) == 2, "live apply sent: %s" % [sent.get("mode", "")])
	fake.last_apply_result = {"mode": "live", "applied": ["changed Floor (state)"], "conflicts": [], "state": {"grid": []}}
	fake.level_applied.emit()
	_check(_saved.size() == 1 and _saved[0].get("live_result", {}).get("mode", "") == "live", "level_saved carries the live result")

	# A partial save ("Save grid only") of a Load Current scene is live too (it used to replace the
	# room, the playtest's 'replaced the scene' bug): the grid part on top of the loaded copy.
	editor.open()
	editor._on_load_current_pressed()
	snap["base_id"] = "def456"
	fake.level_snapshot_received.emit(snap)
	fake.level_validate_approved.emit()
	editor._on_save_pressed()  # a library version must exist for a partial save
	fake.last_apply_result = {"mode": "live", "state": {"grid": []}}
	fake.level_applied.emit()
	editor.open()
	editor._on_load_current_pressed()
	snap["base_id"] = "ghi789"
	fake.level_snapshot_received.emit(snap)
	fake.level_validate_approved.emit()
	editor._on_save_pressed(LevelData.PART_GRID)
	sent = fake.last_apply()
	_check(sent.get("mode", "") == "live" and sent.get("base_id", "") == "ghi789", "grid-only save of the played scene is live: %s" % [sent.get("mode", "")])
	_check(sent.get("Behaviors", {}).size() == (snap.get("Behaviors", {}) as Dictionary).size(), "the other part comes from the loaded copy")
	fake.last_apply_result = {"mode": "live", "state": {"grid": []}}
	fake.level_applied.emit()
	_saved.clear()
	_saved.append({})

	# A template copy: replace path, and the status says so.
	editor.open()
	editor._on_load_template_pressed()
	fake.level_validate_approved.emit()
	_check(editor.status_label.text.contains("restarts the room"), "status says the save replaces: " + editor.status_label.text)
	editor.level_name_edit.text = "live_room"
	editor._on_save_pressed()
	sent = fake.last_apply()
	_check(not sent.has("mode") and not sent.has("base_id"), "template copy keeps the replace path")
	fake.last_apply_result = {"mode": "replace"}
	fake.level_applied.emit()
	_check(_saved.size() == 2 and not _saved[1].has("live_result"), "replace answer has no live result")

	editor.queue_free()
	fake.queue_free()
	await process_frame
	print("live edit ui test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)
