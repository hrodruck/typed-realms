extends SceneTree

## Smoke test: the level editor scene loads, builds the version UI, and lists/restores versions.
##   godot --headless --path thin_godot --script res://tests/test_level_editor_versions.gd

const Library := preload("res://scripts/level_library.gd")
const SCRATCH := "user://test_level_editor_versions/"

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	for f in ["level_library.json", "level_versions.json"]:
		if FileAccess.file_exists(SCRATCH.path_join(f)):
			DirAccess.remove_absolute(SCRATCH.path_join(f))
	Library.desktop_dir_override = SCRATCH
	Library.save_level("vtest", {"Entrypoint": false, "objects": [{"x": 1}]})
	Library.save_level("vtest", {"Entrypoint": false, "objects": [{"x": 2}]}, "moved it")
	var scene: PackedScene = load("res://scenes/panels/LevelEditorScreen.tscn")
	_check(scene != null, "scene loads")
	var editor = scene.instantiate()
	root.add_child(editor)
	await process_frame
	_check(editor._version_list != null and editor._restore_version_button != null, "version UI built")
	editor._refresh_library_list("vtest")
	_check(editor._selected_library_name() == "vtest", "library selection")
	_check(editor._version_list.item_count == 2, "two versions shown (got %d)" % editor._version_list.item_count)
	_check(str(editor._version_list.get_item_text(0)).begins_with("v2 - "), "newest first: " + editor._version_list.get_item_text(0))
	_check(int(editor._version_list.get_item_metadata(1)) == 1, "metadata holds version number")
	editor._set_busy(true, "x")
	_check(editor._restore_version_button.disabled, "restore disabled while busy")
	editor._set_busy(false)
	editor._version_list.select(1)
	editor._on_restore_version_pressed()
	_check(Library.list_versions("vtest").size() == 3, "restore from UI adds a version")
	_check(editor._version_list.item_count == 3, "list refreshed after restore")
	_check(int(Library.get_level("vtest")["objects"][0]["x"]) == 1, "restored body is current")
	editor.queue_free()
	Library.desktop_dir_override = ""
	print("level editor version UI test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)