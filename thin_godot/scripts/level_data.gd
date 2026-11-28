extends RefCounted

## Pure level helpers shared by the Level Editor and the Smart Assistant screens, so the
## checks, normalization and file import/export behave the same in both.

const TEMPLATE_PATH := "res://data/level_template.json"
const MAX_NAME_LENGTH := 64
## Partial saves (Rodrigo, Nov 27, 2026): "grid" is the room as built (cells, object definitions
## with their starting state and sprite, and the arrival text); "behaviors" is the logic (rules and
## how-to-play hints). Entrypoint and the name always come from what is being saved.
const PART_ALL := "all"
const PART_GRID := "grid"
const PART_BEHAVIORS := "behaviors"
const GRID_KEYS := ["Grid", "Objects", "InitialMessage"]
const BEHAVIOR_KEYS := ["Behaviors", "PlayerInstructions"]


static func normalize_level_dict(data: Dictionary) -> Dictionary:
	return {
		"Behaviors": data.get("Behaviors", data.get("behaviors", {})),
		"Objects": data.get("Objects", data.get("objects", {})),
		"Grid": data.get("Grid", data.get("grid", [])),
		"InitialMessage": str(data.get("InitialMessage", data.get("initial_message", ""))),
		"PlayerInstructions": str(data.get("PlayerInstructions", data.get("player_instructions", ""))),
		"Entrypoint": bool(data.get("Entrypoint", false)),
		"level_name": str(data.get("level_name", "")),
	}


## Alphanumeric + underscore only (ASCII), non-empty. Callers enforce the length limit.
static func is_valid_name(value: String) -> bool:
	if value.is_empty():
		return false
	for i in range(value.length()):
		var code := value.unicode_at(i)
		var is_alnum := (code >= 48 and code <= 57) or (code >= 65 and code <= 90) or (code >= 97 and code <= 122)
		if not (is_alnum or code == 95):
			return false
	return true


## The server caps each rule at this many characters when a level is saved or applied (a cost
## guard; python/core/api/behaviors_validation.py VALUE_MAX_LEN). Longer rules are never blocked
## from opening, only warned about.
const RULE_MAX_CHARS := 2000


## Names of the rules over RULE_MAX_CHARS (trimmed length, like the server).
static func long_rules(behaviors: Variant) -> Array[String]:
	var out: Array[String] = []
	if not (behaviors is Dictionary):
		return out
	for key in (behaviors as Dictionary).keys():
		var value = (behaviors as Dictionary)[key]
		if value is String and (value as String).strip_edges().length() > RULE_MAX_CHARS:
			out.append(str(key).strip_edges())
	return out


## "" when every rule fits, else a clear warning naming the rules over the limit.
static func long_rules_warning(behaviors: Variant) -> String:
	var names := long_rules(behaviors)
	if names.is_empty():
		return ""
	return "Warning: rules over %d characters: %s. The scene opens and can be edited, but the server only saves a rule of %d characters or fewer when you change it." % [RULE_MAX_CHARS, ", ".join(names), RULE_MAX_CHARS]


## Text for a refused apply. A level that is already in the library stays saved there.
static func apply_rejection_message(detail: String) -> String:
	if detail.contains("exceeds maximum length"):
		return "Saved to your library, but not applied: rules over %d characters. %s Shorten that rule to apply it." % [RULE_MAX_CHARS, detail]
	return "Apply rejected: %s" % detail


## The client's cheap structural checks (the server repeats them and adds moderation).
static func structural_validate(data: Dictionary) -> Dictionary:
	var level_name: String = str(data.get("level_name", "")).strip_edges()
	if level_name.is_empty():
		return {"ok": false, "error": "Level name is required."}
	if level_name.length() > MAX_NAME_LENGTH:
		return {"ok": false, "error": "Level name is too long (max 64 characters)."}
	if not is_valid_name(level_name):
		return {"ok": false, "error": "Level name must contain only letters, numbers and underscores."}

	var behaviors = data.get("Behaviors", {})
	if not behaviors is Dictionary or (behaviors as Dictionary).is_empty():
		return {"ok": false, "error": "Behaviors must be a non-empty dictionary."}

	var objects = data.get("Objects", {})
	if not objects is Dictionary:
		return {"ok": false, "error": "Objects must be a dictionary."}

	var seen_objects: Dictionary = {}
	for obj_name in objects.keys():
		var key := str(obj_name).strip_edges()
		if key.is_empty():
			return {"ok": false, "error": "Object names cannot be empty."}
		if not is_valid_name(key):
			return {"ok": false, "error": "Object name '%s' must contain only letters, numbers and underscores." % key}
		if key.length() > MAX_NAME_LENGTH:
			return {"ok": false, "error": "Object name '%s' is too long (max 64 characters)." % key}
		if seen_objects.has(key):
			return {"ok": false, "error": "Duplicate object name '%s'." % key}
		seen_objects[key] = true
		var obj = objects[obj_name]
		if not obj is Dictionary:
			return {"ok": false, "error": "Object '%s' must be a dictionary." % key}
		for field in ["z_index", "in_grid", "state", "sprite_description"]:
			if not field in obj:
				return {"ok": false, "error": "Object '%s' missing field '%s'." % [key, field]}
			var val: String = str(obj.get(field, ""))
			if field in ["state", "sprite_description"] and val.length() > 1024:
				return {"ok": false, "error": "Field '%s' in object '%s' is too long (max 1024 characters)." % [field, key]}

	var grid = data.get("Grid", [])
	if not grid is Array or (grid as Array).is_empty():
		return {"ok": false, "error": "Grid cannot be empty."}
	if grid.size() > 30:
		return {"ok": false, "error": "Grid is too large (max 30 rows)."}
	var cols := -1
	for row in grid:
		if not row is Array:
			return {"ok": false, "error": "Grid must be a 2D array."}
		if cols < 0:
			cols = row.size()
		elif row.size() != cols:
			return {"ok": false, "error": "Grid rows must have equal column count."}
		if cols > 30:
			return {"ok": false, "error": "Grid is too large (max 30 columns)."}
		for cell in row:
			if not (cell is String or cell is StringName):
				return {"ok": false, "error": "Grid cells must be strings."}
			if str(cell).length() > 256:
				return {"ok": false, "error": "A grid cell is too long (max 256 characters per cell)."}

	if not data.get("InitialMessage", "") is String:
		return {"ok": false, "error": "InitialMessage must be a string."}
	if str(data.get("InitialMessage", "")).length() > 2048:
		return {"ok": false, "error": "InitialMessage is too long (max 2048 characters)."}

	if not data.get("PlayerInstructions", "") is String:
		return {"ok": false, "error": "PlayerInstructions must be a string."}
	if str(data.get("PlayerInstructions", "")).length() > 2048:
		return {"ok": false, "error": "PlayerInstructions is too long (max 2048 characters)."}

	return {"ok": true}


static func filename_stem(filename: String) -> String:
	var stem := filename.get_file().get_basename().strip_edges()
	var cleaned := ""
	for i in range(stem.length()):
		var code := stem.unicode_at(i)
		var is_alnum := (code >= 48 and code <= 57) or (code >= 65 and code <= 90) or (code >= 97 and code <= 122)
		if is_alnum or code == 95:
			cleaned += stem[i]
		elif not cleaned.ends_with("_"):
			cleaned += "_"
	return cleaned.trim_prefix("_").trim_suffix("_")


static func level_name_for_upload(parsed: Dictionary, filename: String) -> String:
	var from_json := str(parsed.get("level_name", "")).strip_edges()
	if not from_json.is_empty():
		return from_json
	var from_file := filename_stem(filename)
	if not from_file.is_empty():
		return from_file
	return "uploaded_level"


## Parses uploaded JSON text into a normalized level, or {"_error": message}.
static func level_from_json_text(text: String, filename: String = "") -> Dictionary:
	var parsed = JSON.parse_string(text)
	if not parsed is Dictionary:
		return {"_error": "Uploaded file is not valid JSON."}
	var normalized := normalize_level_dict(parsed)
	normalized["level_name"] = level_name_for_upload(parsed, filename)
	return normalized


## The bundled template as a normalized level named "level_template", or {"_error": message}.
static func load_template() -> Dictionary:
	if not FileAccess.file_exists(TEMPLATE_PATH):
		return {"_error": "Template file missing: %s" % TEMPLATE_PATH}
	var parsed = JSON.parse_string(FileAccess.get_file_as_string(TEMPLATE_PATH))
	if not parsed is Dictionary:
		return {"_error": "Template JSON is invalid."}
	var normalized := normalize_level_dict(parsed)
	normalized["level_name"] = "level_template"
	return normalized


static func export_file_name(data: Dictionary) -> String:
	var file_name := str(data.get("level_name", "level_export")).strip_edges()
	if file_name.is_empty():
		file_name = "level_export"
	return file_name + ".json"


## Web build: hands the JSON to the browser as a file download.
static func web_download(file_name: String, json_text: String) -> void:
	var win := JavaScriptBridge.get_interface("window")
	win._pw_download_name = file_name
	win._pw_download_text = json_text
	JavaScriptBridge.eval(
		"(function() {" +
		"var name = window._pw_download_name || 'level.json';" +
		"var text = window._pw_download_text || '';" +
		"var b=new Blob([text],{type:'application/json'});" +
		"var u=URL.createObjectURL(b);var a=document.createElement('a');" +
		"a.href=u;a.download=name;a.click();URL.revokeObjectURL(u);" +
		"})();"
	)


## Web build: opens the browser's file picker; `callback` gets [text, filename].
## Keep the returned object alive until the callback runs.
static func web_upload(callback: Callable) -> JavaScriptObject:
	var cb := JavaScriptBridge.create_callback(callback)
	var win := JavaScriptBridge.get_interface("window")
	win._pw_upload_cb = cb
	JavaScriptBridge.eval(
		"(function() {" +
		"var i=document.createElement('input');i.type='file';i.accept='.json,application/json';" +
		"i.onchange=function(e){var f=e.target.files[0];if(!f)return;" +
		"var r=new FileReader();r.onload=function(ev){window._pw_upload_cb(ev.target.result, f.name);};r.readAsText(f);};i.click();" +
		"})();"
	)
	return cb


## Level names after "transition to X" in the behaviors that are not in `known`.
static func missing_transition_targets(data: Dictionary, known: Array) -> Array[String]:
	var behaviors = data.get("Behaviors", {})
	var missing: Array[String] = []
	if not behaviors is Dictionary:
		return missing
	var pattern := RegEx.new()
	pattern.compile("(?i)transition to\\s+([A-Za-z0-9_]+)")
	for value in behaviors.values():
		for found in pattern.search_all(str(value)):
			var target := found.get_string(1)
			if target != "" and not known.has(target) and not missing.has(target):
				missing.append(target)
	return missing


## "Play from start" dropdown choices: the server's matches first, then every other entrypoint
## (server list, or the library's when the server could not answer), then the last one used.
static func start_options(result: Dictionary, local_entrypoints: Array, last_entrypoint: String) -> Dictionary:
	var names: Array[String] = []
	for source in [result.get("candidates", []), result.get("entrypoints", []), local_entrypoints, [last_entrypoint]]:
		for item in source:
			var n := str(item).strip_edges()
			if not n.is_empty() and not names.has(n):
				names.append(n)
	var chosen := str(result.get("entrypoint", "")) if result.get("entrypoint") != null else ""
	if chosen.is_empty() and names.has(last_entrypoint):
		chosen = last_entrypoint
	if chosen.is_empty() and not names.is_empty():
		chosen = names[0]
	return {"names": names, "selected": names.find(chosen)}


## Message when ticking Entrypoint would give a dungeon a second entry level, else "".
## `result` is the last play-from-start answer for `level_name` (its candidates are the entry
## levels that reach it). A dungeon has at most one entry level (server: core/levels/dungeon.py).
static func entry_conflict(level_name: String, result: Dictionary) -> String:
	if level_name.is_empty() or str(result.get("level", "")) != level_name:
		return ""
	var others: Array[String] = []
	var candidates = result.get("candidates", [])
	if candidates is Array:
		for n in candidates:
			if str(n) != level_name:
				others.append(str(n))
	if others.is_empty():
		return ""
	return "This realm already has an entry scene (%s). A realm has only one: unmark it there first." % ", ".join(others)


## `edited`'s grid part, behaviors part, or all of it, on top of `base` (the latest saved version).
## With no base, or part "all", the whole `edited` level. Pure, for tests.
static func merge_parts(base: Dictionary, edited: Dictionary, part: String) -> Dictionary:
	if part == PART_ALL or base.is_empty():
		return edited.duplicate(true)
	var out := base.duplicate(true)
	for key in (GRID_KEYS if part == PART_GRID else BEHAVIOR_KEYS):
		if edited.has(key):
			var value = edited[key]
			out[key] = value.duplicate(true) if (value is Dictionary or value is Array) else value
	out["Entrypoint"] = bool(edited.get("Entrypoint", base.get("Entrypoint", false)))
	if edited.has("level_name"):
		out["level_name"] = edited["level_name"]
	return out


static func part_label(part: String) -> String:
	match part:
		PART_GRID:
			return "grid only"
		PART_BEHAVIORS:
			return "behaviors only"
	return "grid and behaviors"
