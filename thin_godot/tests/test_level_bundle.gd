extends SceneTree

## Headless test for multi-level import and dungeon zips. Run from the repo root:
##   godot --headless --path thin_godot --script res://tests/test_level_bundle.gd
## Uses a scratch library folder under user://, never the real library.

const Bundle := preload("res://scripts/level_bundle.gd")
const LevelData := preload("res://scripts/level_data.gd")
const Library := preload("res://scripts/level_library.gd")
const SCRATCH := "user://test_level_bundle/"

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _level(level_name: String, exit_text: String = "", entry := false) -> Dictionary:
	var tpl := LevelData.load_template()
	tpl["level_name"] = level_name
	tpl["Entrypoint"] = entry
	if not exit_text.is_empty():
		var beh: Dictionary = tpl["Behaviors"]
		beh["Exit"] = exit_text
	return tpl


func _json_file(level: Dictionary, file_name: String) -> Dictionary:
	return {"name": file_name, "bytes": JSON.stringify(level).to_utf8_buffer()}


func _initialize() -> void:
	_test_mentions_and_dungeon()
	_test_zip_roundtrip()
	_test_mixed_files_and_errors()
	_test_conflict_plan_and_apply()
	await _test_editor_import_asks_on_conflict()
	print("level bundle test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_mentions_and_dungeon() -> void:
	_check(Bundle.mentions("Set NewLevel to cave_2.", "cave_2"), "whole-word mention")
	_check(not Bundle.mentions("Set NewLevel to cave_20.", "cave_2"), "no partial mention")
	var levels := {
		"cave_1": _level("cave_1", "The stairs lead to cave_2.", true),
		"cave_2": _level("cave_2", "The pit drops into cave_3."),
		"cave_3": _level("cave_3"),
		"lone_room": _level("lone_room", "", true),
	}
	var d := Bundle.dungeon_of("cave_3", levels)
	_check(Array(d) == ["cave_1", "cave_2", "cave_3"], "dungeon follows links both ways (got %s)" % str(d))
	_check(Array(Bundle.dungeon_of("lone_room", levels)) == ["lone_room"], "lone level is its own dungeon")
	_check(Bundle.dungeon_of("missing", levels).is_empty(), "unknown start gives nothing")


func _test_zip_roundtrip() -> void:
	var levels := {"cave_1": _level("cave_1", "to cave_2", true), "cave_2": _level("cave_2")}
	var bytes := Bundle.zip_bytes(levels)
	_check(bytes.size() > 0, "zip has bytes")
	var parsed := Bundle.levels_from_files([{"name": "caves_dungeon.zip", "bytes": bytes}])
	var names: Array = []
	for l in parsed["levels"]:
		names.append(l["level_name"])
	names.sort()
	_check(names == ["cave_1", "cave_2"], "zip round trip keeps both levels (got %s)" % str(names))
	_check((parsed["errors"] as Array).is_empty(), "no errors on clean zip (got %s)" % str(parsed["errors"]))
	_check(Bundle.dungeon_zip_name("cave_1") == "cave_1_dungeon.zip", "zip name")


func _test_mixed_files_and_errors() -> void:
	var a := _level("alpha")
	var files := [
		_json_file(a, "alpha.json"),
		{"name": "notes.txt", "bytes": "hi".to_utf8_buffer()},
		{"name": "broken.json", "bytes": "{nope".to_utf8_buffer()},
		{"name": "bad.zip", "bytes": "not a zip".to_utf8_buffer()},
		_json_file(a, "alpha_copy.json"),
	]
	var parsed := Bundle.levels_from_files(files)
	_check((parsed["levels"] as Array).size() == 1, "one level from mixed files")
	_check((parsed["errors"] as Array).size() == 4, "txt, broken json, bad zip and duplicate reported (got %s)" % str(parsed["errors"]))
	var nameless := _level("")
	nameless.erase("level_name")
	var p2 := Bundle.levels_from_files([_json_file(nameless, "from file name.json")])
	_check(str(p2["levels"][0]["level_name"]) == "from_file_name", "name falls back to file name")


func _test_conflict_plan_and_apply() -> void:
	var levels := [_level("old_one"), _level("new_one"), _level("old_two")]
	var existing := ["old_one", "old_two"]
	var plan := Bundle.plan_import(levels, existing)
	_check(Array(Bundle.conflicts(plan)) == ["old_one", "old_two"], "conflicts found")
	var saved: Array = []
	var save_fn := func(n: String, _d: Dictionary) -> bool:
		saved.append(n)
		return true
	var result := Bundle.apply_import(levels, existing, {"old_one": Bundle.DECISION_OVERWRITE}, save_fn)
	_check(saved == ["old_one", "new_one"], "overwrite + new saved, undecided conflict skipped (got %s)" % str(saved))
	_check(Array(result["skipped"]) == ["old_two"], "skip reported")
	_check(Bundle.import_summary(result, []).begins_with("Imported 2 levels"), "summary text")


func _test_editor_import_asks_on_conflict() -> void:
	_clean()
	Library.desktop_dir_override = SCRATCH
	Library.save_level("cave_1", _level("cave_1", "to cave_2", true))
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	_check(editor._import_button != null and editor._download_dungeon_button != null, "import/download buttons built")
	var changed := _level("cave_1", "to cave_2 (changed)", true)
	editor.import_files([_json_file(changed, "cave_1.json"), _json_file(_level("cave_2"), "cave_2.json")])
	_check(editor._conflict_dialog != null, "conflict dialog shown")
	_check(Library.get_level("cave_2").is_empty(), "nothing saved before the answer")
	editor._set_all_import_choices(0)
	editor._on_import_conflicts_confirmed()
	_check(not Library.get_level("cave_2").is_empty(), "new level imported")
	_check(str(Library.get_level("cave_1")["Behaviors"]["Exit"]).contains("changed"), "conflict overwritten")
	_check(Library.list_versions("cave_1").size() == 2, "overwrite kept the old version")
	editor.queue_free()
	Library.desktop_dir_override = ""
	_clean()


func _clean() -> void:
	var dir := DirAccess.open("user://")
	if dir and dir.dir_exists("test_level_bundle"):
		for f in DirAccess.get_files_at(SCRATCH):
			DirAccess.remove_absolute(SCRATCH.path_join(f))
		DirAccess.remove_absolute(SCRATCH)
