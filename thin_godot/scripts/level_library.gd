extends RefCounted
class_name LevelLibrary

## Name-keyed level library in browser localStorage (or user:// on desktop).
##
## The library key keeps its original shape (level name -> current level), so older builds,
## Download, and export_for_sync keep working. Version history lives under its own key:
## level name -> Array of versions (see level_versions.gd), newest last, at most 30.

const Versions := preload("res://scripts/level_versions.gd")

const LIBRARY_KEY := "prompt_warrior_level_library"
const VERSIONS_KEY := "prompt_warrior_level_versions"
const LEGACY_DRAFT_KEY := "prompt_warrior_level_editor_draft"
const LAST_ENTRYPOINT_KEY := "prompt_warrior_last_entrypoint"
const DESKTOP_PATH := "user://level_library.json"
const DESKTOP_VERSIONS_PATH := "user://level_versions.json"

## Tests point desktop storage at a scratch folder (e.g. "user://test_library/").
static var desktop_dir_override := ""


static func migrate_from_legacy_draft() -> void:
	var lib := _load_library()
	if not lib.is_empty():
		return
	var legacy := LevelEditorStorage.load_draft()
	if legacy.is_empty():
		return
	var name := str(legacy.get("level_name", "")).strip_edges()
	if name.is_empty():
		name = "imported_draft"
	legacy["level_name"] = name
	lib[name] = legacy
	_save_library(lib)
	LevelEditorStorage.clear_draft()


## Saves `data` as the current version of `level_name` and records it in the history.
## `summary` is a one-line note for the version list ("manual save", or the assistant's
## description of a patch). Saving an unchanged level does not add a version.
static func save_level(level_name: String, data: Dictionary, summary: String = Versions.MANUAL_SAVE) -> bool:
	var name := level_name.strip_edges()
	if name.is_empty():
		return false
	var lib := _load_library()
	var copy := data.duplicate(true)
	copy["level_name"] = name
	var versions := _load_versions()
	var history: Array = _history_for(versions, lib, name)
	lib[name] = copy
	if not _save_library(lib):
		return false
	versions[name] = Versions.append(history, copy, summary, _now())
	_save_versions(versions)
	return true


static func get_level(level_name: String) -> Dictionary:
	var lib := _load_library()
	var entry = lib.get(level_name.strip_edges(), {})
	if entry is Dictionary:
		return entry.duplicate(true)
	return {}


## Versions of a level, newest first: [{version, saved_at, summary, current}].
static func list_versions(level_name: String) -> Array:
	var name := level_name.strip_edges()
	var history := _history_for(_load_versions(), _load_library(), name)
	return Versions.describe(history)


static func get_version(level_name: String, version: int) -> Dictionary:
	var name := level_name.strip_edges()
	var history := _history_for(_load_versions(), _load_library(), name)
	var entry: Dictionary = Versions.find(history, version)
	var level = entry.get("level", {})
	if level is Dictionary and not level.is_empty():
		var copy: Dictionary = level.duplicate(true)
		copy["level_name"] = name
		return copy
	return {}


## Restoring saves the old version as a new current version, so nothing is lost.
static func restore_version(level_name: String, version: int) -> bool:
	var data := get_version(level_name, version)
	if data.is_empty():
		return false
	return save_level(level_name, data, "restored version %d" % version)


static func delete_level(level_name: String) -> bool:
	var name := level_name.strip_edges()
	if name.is_empty():
		return false
	var lib := _load_library()
	if not lib.has(name):
		return false
	lib.erase(name)
	if not _save_library(lib):
		return false
	var versions := _load_versions()
	if versions.has(name):
		versions.erase(name)
		_save_versions(versions)
	return true


static func list_level_names() -> Array[String]:
	var lib := _load_library()
	var names: Array[String] = []
	for key in lib.keys():
		names.append(str(key))
	names.sort()
	return names


static func list_entrypoints() -> Array[String]:
	var out: Array[String] = []
	for name in list_level_names():
		var data := get_level(name)
		if bool(data.get("Entrypoint", false)):
			out.append(name)
	return out


## Current versions only (no history), for POST /sessions/{id}/levels/sync.
static func export_for_sync() -> Dictionary:
	return _load_library().duplicate(true)


static func get_last_entrypoint() -> String:
	if OS.has_feature("web"):
		var result = JavaScriptBridge.eval("localStorage.getItem(%s)" % JSON.stringify(LAST_ENTRYPOINT_KEY))
		if result == null:
			return ""
		return str(result)
	var path := _desktop_path("user://last_entrypoint.txt")
	if FileAccess.file_exists(path):
		return FileAccess.get_file_as_string(path).strip_edges()
	return ""


static func set_last_entrypoint(level_name: String) -> void:
	var name := level_name.strip_edges()
	if OS.has_feature("web"):
		JavaScriptBridge.eval(
			"localStorage.setItem(%s, %s)" % [JSON.stringify(LAST_ENTRYPOINT_KEY), JSON.stringify(name)]
		)
		return
	var file := FileAccess.open(_desktop_path("user://last_entrypoint.txt"), FileAccess.WRITE)
	if file:
		file.store_string(name)
		file.close()


static func _now() -> int:
	return int(Time.get_unix_time_from_system())


static func _history_for(versions: Dictionary, lib: Dictionary, name: String) -> Array:
	var history = versions.get(name, [])
	if not history is Array:
		history = []
	var current = lib.get(name, {})
	if current is Dictionary:
		return Versions.reconcile(history, current, _now())
	return history


static func _desktop_path(default_path: String) -> String:
	if desktop_dir_override.is_empty():
		return default_path
	return desktop_dir_override.path_join(default_path.get_file())


static func _load_library() -> Dictionary:
	return _load_dict(LIBRARY_KEY, _desktop_path(DESKTOP_PATH))


static func _save_library(lib: Dictionary) -> bool:
	return _save_text(LIBRARY_KEY, _desktop_path(DESKTOP_PATH), JSON.stringify(lib, "\t"))


static func _load_versions() -> Dictionary:
	return _load_dict(VERSIONS_KEY, _desktop_path(DESKTOP_VERSIONS_PATH))


## Version history is a convenience: if storage is full, older versions are dropped
## (keep 15, then 5, then only the current one) rather than failing the save.
static func _save_versions(versions: Dictionary) -> bool:
	var path := _desktop_path(DESKTOP_VERSIONS_PATH)
	if _save_text(VERSIONS_KEY, path, JSON.stringify(versions)):
		return true
	for keep in [15, 5, 1]:
		var trimmed := {}
		for name in versions.keys():
			trimmed[name] = Versions.trim(versions[name], keep)
		if _save_text(VERSIONS_KEY, path, JSON.stringify(trimmed)):
			push_warning("LevelLibrary: storage is full; kept only the last %d versions per level." % keep)
			return true
	push_error("LevelLibrary: could not save version history.")
	return false


static func _load_dict(web_key: String, desktop_path: String) -> Dictionary:
	var json_text := ""
	if OS.has_feature("web"):
		var result = JavaScriptBridge.eval("localStorage.getItem(%s)" % JSON.stringify(web_key))
		if result != null:
			json_text = str(result)
	else:
		if FileAccess.file_exists(desktop_path):
			var file := FileAccess.open(desktop_path, FileAccess.READ)
			if file:
				json_text = file.get_as_text()
				file.close()
	if json_text.is_empty():
		return {}
	var parsed = JSON.parse_string(json_text)
	if parsed is Dictionary:
		return parsed
	return {}


static func _save_text(web_key: String, desktop_path: String, json_text: String) -> bool:
	if OS.has_feature("web"):
		var key_js := JSON.stringify(web_key)
		var val_js := JSON.stringify(json_text)
		# JavaScriptBridge.eval may not return a GDScript bool, so a successful
		# setItem used to look like a failure when checked with ok == true.
		# Read the value back and compare strings; that is the source of truth.
		var result = JavaScriptBridge.eval(
			"(function(){try{localStorage.setItem(%s, %s);var got=localStorage.getItem(%s);return got===%s?'ok':'mismatch';}catch(e){return String(e);}})()"
			% [key_js, val_js, key_js, val_js]
		)
		var status := str(result)
		if status == "ok":
			return true
		push_error("LevelLibrary: failed to write %s to localStorage: %s" % [web_key, status])
		return false
	var dir := desktop_path.get_base_dir()
	if not dir.is_empty() and not DirAccess.dir_exists_absolute(dir):
		DirAccess.make_dir_recursive_absolute(dir)
	var file := FileAccess.open(desktop_path, FileAccess.WRITE)
	if file == null:
		push_error("LevelLibrary: cannot write %s" % desktop_path)
		return false
	file.store_string(json_text)
	file.close()
	return true