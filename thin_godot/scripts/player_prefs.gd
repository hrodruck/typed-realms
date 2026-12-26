extends RefCounted
class_name PlayerPrefs

## Player identity and language: browser localStorage on web, user:// on desktop.

const TOKEN_KEY := "prompt_warrior_player_token"
const RESUME_KEY := "prompt_warrior_resume_code"
const LANGUAGE_KEY := "prompt_warrior_language"
const DESKTOP_PATH := "user://player_prefs.cfg"

const PRESET_LANGUAGES := [
	"English",
	"Português (BR)",
	"Español",
	"Français",
	"Deutsch",
	"日本語",
]


static func _web_set(key: String, value: String) -> bool:
	if not OS.has_feature("web"):
		return false
	JavaScriptBridge.eval("localStorage.setItem(%s, %s)" % [JSON.stringify(key), JSON.stringify(value)])
	return true


static func _web_get(key: String) -> String:
	if not OS.has_feature("web"):
		return ""
	var result = JavaScriptBridge.eval("localStorage.getItem(%s)" % JSON.stringify(key))
	if result == null:
		return ""
	return str(result)


static func _desktop_get(key: String) -> String:
	var cfg := ConfigFile.new()
	if cfg.load(DESKTOP_PATH) != OK:
		return ""
	return str(cfg.get_value("player", key, ""))


static func _desktop_set(key: String, value: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(DESKTOP_PATH)
	cfg.set_value("player", key, value)
	cfg.save(DESKTOP_PATH)


static func get_value(key: String) -> String:
	if OS.has_feature("web"):
		return _web_get(key)
	return _desktop_get(key)


static func set_value(key: String, value: String) -> void:
	if OS.has_feature("web"):
		_web_set(key, value)
		return
	_desktop_set(key, value)


static func player_token() -> String:
	var token := get_value(TOKEN_KEY).strip_edges()
	if token.is_empty():
		token = _new_token()
		set_value(TOKEN_KEY, token)
	return token


static func save_player_token(token: String) -> void:
	if not token.strip_edges().is_empty():
		set_value(TOKEN_KEY, token.strip_edges())


static func resume_code() -> String:
	return get_value(RESUME_KEY).strip_edges().to_upper()


static func save_resume_code(code: String) -> void:
	set_value(RESUME_KEY, code.strip_edges().to_upper())


static func language() -> String:
	var lang := get_value(LANGUAGE_KEY).strip_edges()
	return lang if not lang.is_empty() else "English"


static func save_language(language: String) -> void:
	var lang := language.strip_edges()
	set_value(LANGUAGE_KEY, lang if not lang.is_empty() else "English")


static func identity_payload() -> Dictionary:
	return {
		"player_token": player_token(),
		"resume_code": resume_code(),
		"language": language(),
	}


static func _new_token() -> String:
	var chars := "0123456789abcdef"
	var out := ""
	for i in range(32):
		out += chars[randi() % chars.length()]
	return out
