extends RefCounted
class_name LevelEditorStorage

## Persists a single level-editor draft locally (not on the server).

const STORAGE_KEY := "prompt_warrior_level_editor_draft"
const DESKTOP_PATH := "user://level_editor_draft.json"


static func save_draft(data: Dictionary) -> bool:
	var json_text := JSON.stringify(data, "\t")
	if json_text.is_empty() and not data.is_empty():
		return false

	if OS.has_feature("web"):
		if not _web_set_item(STORAGE_KEY, json_text):
			return false
		return true

	var file := FileAccess.open(DESKTOP_PATH, FileAccess.WRITE)
	if file == null:
		push_error("LevelEditorStorage: cannot write %s" % DESKTOP_PATH)
		return false
	file.store_string(json_text)
	file.close()
	return true


static func load_draft() -> Dictionary:
	var json_text := ""

	if OS.has_feature("web"):
		json_text = _web_get_item(STORAGE_KEY)
	else:
		if not FileAccess.file_exists(DESKTOP_PATH):
			return {}
		var file := FileAccess.open(DESKTOP_PATH, FileAccess.READ)
		if file == null:
			return {}
		json_text = file.get_as_text()
		file.close()

	if json_text.is_empty():
		return {}

	var parsed = JSON.parse_string(json_text)
	if parsed is Dictionary:
		return parsed
	return {}


static func clear_draft() -> void:
	if OS.has_feature("web"):
		_web_remove_item(STORAGE_KEY)
		return
	if FileAccess.file_exists(DESKTOP_PATH):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(DESKTOP_PATH))


static func _web_set_item(key: String, value: String) -> bool:
	if not OS.has_feature("web"):
		return false
	var escaped_key := JSON.stringify(key)
	var escaped_val := JSON.stringify(value)
	JavaScriptBridge.eval("localStorage.setItem(%s, %s)" % [escaped_key, escaped_val])
	return true


static func _web_get_item(key: String) -> String:
	if not OS.has_feature("web"):
		return ""
	var escaped_key := JSON.stringify(key)
	var result = JavaScriptBridge.eval("localStorage.getItem(%s)" % escaped_key)
	if result == null:
		return ""
	return str(result)


static func _web_remove_item(key: String) -> void:
	if not OS.has_feature("web"):
		return
	var escaped_key := JSON.stringify(key)
	JavaScriptBridge.eval("localStorage.removeItem(%s)" % escaped_key)