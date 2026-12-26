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
## Same cap as POST /sessions language and the custom language field.
const MAX_LANGUAGE_LENGTH := 64
const LANG_PARAM := "lang"
const LANGUAGE_PARAM := "language"
const RESUME_PARAM := "resume"

## Case-insensitive codes and names mapped onto PRESET_LANGUAGES (or a custom label).
const LANGUAGE_ALIASES := {
	"en": "English",
	"en-us": "English",
	"en-gb": "English",
	"eng": "English",
	"english": "English",
	"pt": "Português (BR)",
	"pt-br": "Português (BR)",
	"pt-pt": "Português (BR)",
	"portuguese": "Português (BR)",
	"portugues": "Português (BR)",
	"português": "Português (BR)",
	"português (br)": "Português (BR)",
	"portugues (br)": "Português (BR)",
	"es": "Español",
	"es-es": "Español",
	"es-mx": "Español",
	"spanish": "Español",
	"espanol": "Español",
	"español": "Español",
	"fr": "Français",
	"fr-fr": "Français",
	"french": "Français",
	"francais": "Français",
	"français": "Français",
	"de": "Deutsch",
	"de-de": "Deutsch",
	"german": "Deutsch",
	"deutsch": "Deutsch",
	"it": "Italian",
	"it-it": "Italian",
	"italian": "Italian",
	"italiano": "Italian",
	"ja": "日本語",
	"jp": "日本語",
	"japanese": "日本語",
	"日本語": "日本語",
	"ko": "Korean",
	"kr": "Korean",
	"korean": "Korean",
	"zh": "Chinese",
	"zh-cn": "Chinese",
	"zh-tw": "Chinese",
	"chinese": "Chinese",
}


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


static func clear_resume_code() -> void:
	set_value(RESUME_KEY, "")


static func language() -> String:
	var lang := get_value(LANGUAGE_KEY).strip_edges()
	return lang if not lang.is_empty() else "English"


static func save_language(language: String) -> void:
	var lang := language.strip_edges()
	set_value(LANGUAGE_KEY, lang if not lang.is_empty() else "English")


## Decode one application/x-www-form-urlencoded token: '+' is a space, then percent-decoding.
static func decode_query_value(raw: String) -> String:
	return raw.replace("+", " ").uri_decode()


## Map a URL or typed language onto a preset name, or a trimmed custom value (max 64).
static func normalize_language(value: String) -> String:
	var text := value.strip_edges()
	if text.is_empty():
		return ""
	var key := text.to_lower().replace("_", "-")
	if LANGUAGE_ALIASES.has(key):
		return str(LANGUAGE_ALIASES[key])
	for preset in PRESET_LANGUAGES:
		if str(preset).to_lower() == text.to_lower():
			return str(preset)
	if text.length() > MAX_LANGUAGE_LENGTH:
		text = text.substr(0, MAX_LANGUAGE_LENGTH).strip_edges()
	return text


## Language in a query such as "?lang=pt-BR" or "?language=French".
## `lang` wins when both are present and `lang` is non-empty. Empty when neither is set.
static func language_from_search(search: String) -> String:
	var lang_value := ""
	var language_value := ""
	var saw_lang := false
	var saw_language := false
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return ""
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		var key := decode_query_value(kv[0]).strip_edges()
		var value := decode_query_value(kv[1] if kv.size() == 2 else "").strip_edges()
		if key == LANG_PARAM and not saw_lang:
			saw_lang = true
			lang_value = value
		elif key == LANGUAGE_PARAM and not saw_language:
			saw_language = true
			language_value = value
	var raw := lang_value if not lang_value.is_empty() else language_value
	return normalize_language(raw)


## Save `?lang=` / `?language=` when present. Returns the saved language, or "" when absent.
static func apply_language_from_search(search: String) -> String:
	var lang := language_from_search(search)
	if lang.is_empty():
		return ""
	save_language(lang)
	return lang


## Resume code in a query such as "?resume=OAK-TEST". Empty when missing or blank.
static func resume_from_search(search: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return ""
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		var key := decode_query_value(kv[0]).strip_edges()
		if key == RESUME_PARAM:
			return decode_query_value(kv[1] if kv.size() == 2 else "").strip_edges().to_upper()
	return ""


## Read `?resume=` when present. Does not persist: /start must accept the code first.
static func apply_resume_from_search(search: String) -> String:
	return resume_from_search(search)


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
