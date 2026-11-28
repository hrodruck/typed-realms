extends SceneTree

## Headless test for level library versioning. Run from the repo root:
##   godot --headless --path thin_godot --script res://tests/test_level_library.gd
## Exits with code 1 if any check fails. Uses a scratch folder under user://, never the real library.

const Library := preload("res://scripts/level_library.gd")
const Versions := preload("res://scripts/level_versions.gd")
const SCRATCH := "user://test_level_library/"

var _failures := 0
var _checks := 0


func _init() -> void:
	_clean()
	Library.desktop_dir_override = SCRATCH
	_test_pure_append_and_trim()
	_test_save_creates_versions()
	_test_unchanged_save_is_not_a_version()
	_test_keeps_last_30()
	_test_restore_saves_new_version()
	_test_migration_of_existing_library()
	_test_old_build_save_is_reconciled()
	_test_export_for_sync_is_current_only()
	_test_delete_removes_history()
	_test_summary_cleanup()
	_test_labels()
	Library.desktop_dir_override = ""
	_clean()
	print("level library tests: %d checks, %d failures" % [_checks, _failures])
	quit(1 if _failures > 0 else 0)


func _check(cond: bool, what: String) -> void:
	_checks += 1
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _clean() -> void:
	for f in ["level_library.json", "level_versions.json", "last_entrypoint.txt"]:
		var p := SCRATCH.path_join(f)
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(p)


func _level(marker: int) -> Dictionary:
	return {"level_name": "x", "Entrypoint": false, "objects": [{"type": "Rat", "x": marker, "y": 1}]}


func _test_pure_append_and_trim() -> void:
	var h: Array = []
	h = Versions.append(h, _level(1), "first", 100)
	h = Versions.append(h, _level(1), "same", 101)
	_check(h.size() == 1, "pure: identical level not appended")
	h = Versions.append(h, _level(2), "second", 102)
	_check(h.size() == 2 and int(h[1]["version"]) == 2, "pure: second version numbered 2")
	var t := Versions.trim(h, 1)
	_check(t.size() == 1 and int(t[0]["version"]) == 2, "pure: trim keeps newest")
	_check(Versions.same_level({"a": 1, "b": 2, "level_name": "p"}, {"b": 2, "a": 1, "level_name": "q"}), "pure: key order and name ignored")


func _test_save_creates_versions() -> void:
	_clean()
	_check(Library.save_level("alpha", _level(1)), "save alpha v1")
	_check(Library.save_level("alpha", _level(2), "added a rat"), "save alpha v2")
	var v := Library.list_versions("alpha")
	_check(v.size() == 2, "two versions listed (got %d)" % v.size())
	_check(int(v[0]["version"]) == 2 and bool(v[0]["current"]), "newest first and marked current")
	_check(str(v[0]["summary"]) == "added a rat", "summary kept")
	_check(str(v[1]["summary"]) == "manual save", "default summary")
	_check(int(v[0]["saved_at"]) > 1600000000, "timestamp recorded")
	_check(not v[0].has("level"), "list_versions has no level bodies")
	_check(int(Library.get_version("alpha", 1)["objects"][0]["x"]) == 1, "get_version returns old body")
	_check(Library.get_version("alpha", 99).is_empty(), "missing version is empty")


func _test_unchanged_save_is_not_a_version() -> void:
	_clean()
	Library.save_level("beta", _level(1))
	Library.save_level("beta", _level(1))
	_check(Library.list_versions("beta").size() == 1, "unchanged save adds no version")


func _test_keeps_last_30() -> void:
	_clean()
	for i in range(35):
		Library.save_level("gamma", _level(i))
	var v := Library.list_versions("gamma")
	_check(v.size() == 30, "keeps 30 versions (got %d)" % v.size())
	_check(int(v[0]["version"]) == 35 and int(v[29]["version"]) == 6, "oldest five dropped, numbering kept")
	_check(int(Library.get_level("gamma")["objects"][0]["x"]) == 34, "current level is the last save")


func _test_restore_saves_new_version() -> void:
	_clean()
	Library.save_level("delta", _level(1))
	Library.save_level("delta", _level(2))
	_check(Library.restore_version("delta", 1), "restore v1")
	var v := Library.list_versions("delta")
	_check(v.size() == 3, "restore adds a version (got %d)" % v.size())
	_check(str(v[0]["summary"]) == "restored version 1", "restore summary")
	_check(int(Library.get_level("delta")["objects"][0]["x"]) == 1, "current is restored body")
	_check(int(Library.get_version("delta", 2)["objects"][0]["x"]) == 2, "v2 still available after restore")
	_check(not Library.restore_version("delta", 42), "restore of missing version fails")


func _write_raw(file_name: String, data: Dictionary) -> void:
	DirAccess.make_dir_recursive_absolute(SCRATCH)
	var f := FileAccess.open(SCRATCH.path_join(file_name), FileAccess.WRITE)
	f.store_string(JSON.stringify(data, "\t"))
	f.close()


func _test_migration_of_existing_library() -> void:
	_clean()
	var old := _level(7)
	old["level_name"] = "legacy"
	_write_raw("level_library.json", {"legacy": old})
	var v := Library.list_versions("legacy")
	_check(v.size() == 1 and int(v[0]["version"]) == 1, "existing save shows as version 1")
	_check(str(v[0]["summary"]) == "saved before versioning" and int(v[0]["saved_at"]) == 0, "migrated metadata")
	Library.save_level("legacy", _level(8))
	v = Library.list_versions("legacy")
	_check(v.size() == 2 and int(Library.get_version("legacy", 1)["objects"][0]["x"]) == 7, "first save after migration keeps v1")


func _test_old_build_save_is_reconciled() -> void:
	_clean()
	Library.save_level("eps", _level(1))
	# An older build rewrites the library without touching the history.
	var newer := _level(5)
	newer["level_name"] = "eps"
	_write_raw("level_library.json", {"eps": newer})
	var v := Library.list_versions("eps")
	_check(v.size() == 2 and bool(v[0]["current"]), "out-of-band save appears as newest version")
	_check(int(Library.get_version("eps", 2)["objects"][0]["x"]) == 5, "reconciled body is library body")


func _test_export_for_sync_is_current_only() -> void:
	_clean()
	Library.save_level("zeta", _level(1))
	Library.save_level("zeta", _level(2))
	var exported := Library.export_for_sync()
	_check(exported.keys() == ["zeta"], "sync exports level names only")
	_check(int(exported["zeta"]["objects"][0]["x"]) == 2, "sync exports current version")
	_check(not JSON.stringify(exported).contains("saved_at"), "sync has no history")
	var raw := FileAccess.get_file_as_string(SCRATCH.path_join("level_library.json"))
	var parsed = JSON.parse_string(raw)
	_check(parsed is Dictionary and parsed["zeta"]["level_name"] == "zeta", "library file keeps old shape")


func _test_delete_removes_history() -> void:
	_clean()
	Library.save_level("eta", _level(1))
	Library.save_level("eta", _level(2))
	_check(Library.delete_level("eta"), "delete")
	_check(Library.list_versions("eta").is_empty(), "history gone after delete")
	Library.save_level("eta", _level(3))
	var v := Library.list_versions("eta")
	_check(v.size() == 1 and int(v[0]["version"]) == 1, "recreated level starts at v1")


func _test_summary_cleanup() -> void:
	_check(Versions.clean_summary("  ") == "manual save", "blank summary")
	_check(Versions.clean_summary("a\nb") == "a b", "newlines flattened")
	_check(Versions.clean_summary("x".repeat(500)).length() == Versions.SUMMARY_MAX_CHARS, "long summary capped")


func _test_labels() -> void:
	var text := Versions.label({"version": 3, "saved_at": 0, "summary": "s", "current": true})
	_check(text == "v3 - before versioning - s (current)", "label: " + text)