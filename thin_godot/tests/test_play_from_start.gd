extends SceneTree

## Headless test for the editor's "Play from start" pieces (no server needed).
##   godot --headless --path thin_godot --script res://tests/test_play_from_start.gd

const Library := preload("res://scripts/level_library.gd")
# Loaded at run time: the editor script uses the BackendClient autoload, which a preload
# const would need at compile time.
var Editor: GDScript
const SCRATCH := "user://test_play_from_start/"

var _failures := 0
var _emitted: Array = []


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _on_play(entrypoint: String, level_name: String) -> void:
	_emitted.append([entrypoint, level_name])


func _initialize() -> void:
	Editor = load("res://scripts/level_editor_screen.gd")
	# Pure option building.
	var o: Dictionary = Editor.start_options({"entrypoint": "b", "candidates": ["b"], "entrypoints": ["a", "b", "c"]}, ["mine"], "c")
	_check(o["names"] == ["b", "a", "c", "mine"] and o["selected"] == 0, "server match first and selected: %s" % str(o))
	o = Editor.start_options({"entrypoint": null, "candidates": [], "entrypoints": ["a", "c"]}, [], "c")
	_check(o["names"][o["selected"]] == "c", "no match: last entrypoint selected")
	o = Editor.start_options({}, ["x", "y"], "")
	_check(o["names"] == ["x", "y"] and o["selected"] == 0, "offline fallback uses library entrypoints")
	o = Editor.start_options({}, [], "")
	_check(o["names"].is_empty() and o["selected"] == -1, "nothing to choose")

	# Editor flow: save + emit, with the library pointed at a scratch folder.
	for f in ["level_library.json", "level_versions.json", "last_entrypoint.txt"]:
		if FileAccess.file_exists(SCRATCH.path_join(f)):
			DirAccess.remove_absolute(SCRATCH.path_join(f))
	Library.desktop_dir_override = SCRATCH
	var tpl = JSON.parse_string(FileAccess.get_file_as_string("res://data/level_template.json"))
	var room: Dictionary = tpl
	room["level_name"] = "my_room"
	room["Entrypoint"] = false
	var start: Dictionary = room.duplicate(true)
	start["level_name"] = "my_start"
	start["Entrypoint"] = true
	Library.save_level("my_start", start)

	var scene: PackedScene = load("res://scenes/panels/LevelEditorScreen.tscn")
	var editor = scene.instantiate()
	root.add_child(editor)
	await process_frame
	editor.show()  # hidden screens ignore BackendClient answers
	_check(editor._play_from_start_button != null and editor._start_option != null, "play-from-start UI built")
	editor.play_from_start_requested.connect(_on_play)
	# No network in tests: answers from the server are fed in by hand below.
	editor._backend = null
	editor._populate_from_level(room)
	_check(editor._start_option.item_count == 1 and editor._start_option.get_item_text(0) == "my_start", "local entrypoints offered")
	editor._on_play_from_start_resolved({"ok": true, "level": "my_room", "entrypoint": "my_start", "candidates": ["my_start"], "entrypoints": ["00_one_tool", "my_start"]})
	_check(editor._start_option.get_item_text(editor._start_option.selected) == "my_start", "server answer selects the dungeon start")
	_check(editor._start_option.item_count == 2, "other entrypoints listed too")
	editor._on_play_from_start_resolved({"ok": true, "level": "other", "entrypoint": "00_one_tool"})
	_check(editor._start_option.get_item_text(editor._start_option.selected) == "my_start", "stale answer ignored")
	editor._on_play_from_start_pressed()
	_check(_emitted == [["my_start", "my_room"]], "emits entrypoint and edited level: %s" % str(_emitted))
	_check(not Library.get_level("my_room").is_empty(), "edited level saved to the library first")
	_check(Library.list_versions("my_room").size() == 1, "one version saved")
	_check(Library.get_last_entrypoint() == "my_start", "last entrypoint remembered")
	editor._populate_from_level(Library.get_level("my_room"))
	editor._on_play_from_start_resolved({"ok": true, "level": "my_room", "entrypoint": "my_start", "candidates": ["my_start"]})
	editor._on_play_from_start_pressed()
	_check(Library.list_versions("my_room").size() == 1, "unchanged level adds no version")
	editor.queue_free()
	Library.desktop_dir_override = ""
	print("play from start test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)