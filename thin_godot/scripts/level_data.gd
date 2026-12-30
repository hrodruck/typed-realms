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


## Fields the editor writes. Every other top-level key (glossary, rule contracts, and
## anything added later) is copied through unchanged. Lowercase aliases of these fields
## are folded into the canonical key by normalize_level_dict and not kept beside it.
static func _is_owned_level_key(key: String) -> bool:
	return key in [
		"Behaviors", "behaviors",
		"Objects", "objects",
		"Grid", "grid",
		"InitialMessage", "initial_message",
		"PlayerInstructions", "player_instructions",
		"Entrypoint", "entrypoint",
		"level_name", "LevelName",
	]


static func _dup(value):
	if value is Dictionary or value is Array:
		return value.duplicate(true)
	return value


## Keys this client does not edit. `data` is usually an already-normalized level.
static func untouched_keys(data: Dictionary) -> Dictionary:
	var out := {}
	for key in data.keys():
		if _is_owned_level_key(str(key)):
			continue
		out[key] = _dup(data[key])
	return out


## A rule is a string, or an object whose prose lives under Texto, text, or Text.
## Every other key on that object is kept (When, Prescribes, and anything else).
const _RULE_TEXT_KEYS := ["Texto", "text", "Text"]


static func split_rule(value) -> Dictionary:
	if value is Dictionary:
		var text_key := ""
		for candidate in _RULE_TEXT_KEYS:
			if value.has(candidate):
				text_key = candidate
				break
		var extra := {}
		for key in value.keys():
			if str(key) == text_key:
				continue
			extra[key] = _dup(value[key])
		var text := str(value.get(text_key, "")) if text_key != "" else ""
		return {"text": text, "extra": extra, "text_key": text_key}
	if value is String:
		return {"text": value, "extra": {}, "text_key": ""}
	return {"text": str(value), "extra": {}, "text_key": ""}


static func rule_text(value) -> String:
	return str(split_rule(value)["text"])


## String rules stay strings. An object rule keeps its other keys; only its prose changes.
## An object with no prose field stays as it was when `text` is still empty.
static func join_rule(text: String, extra: Dictionary, text_key: String):
	if text_key == "" and extra.is_empty():
		return text
	var out := extra.duplicate(true)
	if text_key == "":
		if text.is_empty():
			return out
		text_key = "Texto"
	out[text_key] = text
	return out


## True when every key of `value` is a rule name. Contracts are stored that way.
## A glossary also names concepts that are not rules, so it is not one of these maps.
static func _is_rule_keyed_map(value: Dictionary, rule_names: Dictionary) -> bool:
	if value.is_empty() or rule_names.is_empty():
		return false
	for key in value.keys():
		if not rule_names.has(str(key)):
			return false
	return true


static func _rule_name_set(behaviors) -> Dictionary:
	var names := {}
	if behaviors is Dictionary:
		for key in behaviors.keys():
			names[str(key)] = true
	return names


## `renames` maps a rule's name at load to the name in the editor now.
## A contract map follows a rename. Anything that is not keyed only by rules is copied as loaded.
static func apply_untouched(level: Dictionary, untouched: Dictionary, original_rules: Array, renames: Dictionary) -> Dictionary:
	var out := level.duplicate(true)
	var original := _rule_name_set_from_list(original_rules)
	for key in untouched.keys():
		if _is_owned_level_key(str(key)):
			continue
		var value = untouched[key]
		if value is Dictionary and _is_rule_keyed_map(value, original):
			out[key] = _retarget_rule_map(value, renames)
		else:
			out[key] = _dup(value)
	return out


static func _rule_name_set_from_list(names: Array) -> Dictionary:
	var out := {}
	for name in names:
		var text := str(name)
		if not text.is_empty():
			out[text] = true
	return out


static func _retarget_rule_map(value: Dictionary, renames: Dictionary) -> Dictionary:
	var mapped := {}
	for old_name in value.keys():
		var old := str(old_name)
		if not renames.has(old):
			continue
		var new_name := str(renames[old])
		if new_name.is_empty() or mapped.has(new_name):
			continue
		mapped[new_name] = _dup(value[old_name])
	return mapped


## Behaviors as the server validates them: rule name -> prose. All-string dicts are returned
## as-is, so a level with no object rules sends the same payload as before.
static func behaviors_as_text(behaviors: Dictionary) -> Dictionary:
	for key in behaviors.keys():
		if not behaviors[key] is String:
			var out := {}
			for k in behaviors.keys():
				out[k] = rule_text(behaviors[k])
			return out
	return behaviors


static func normalize_level_dict(data: Dictionary) -> Dictionary:
	var out := {
		"Behaviors": data.get("Behaviors", data.get("behaviors", {})),
		"Objects": data.get("Objects", data.get("objects", {})),
		"Grid": data.get("Grid", data.get("grid", [])),
		"InitialMessage": str(data.get("InitialMessage", data.get("initial_message", ""))),
		"PlayerInstructions": str(data.get("PlayerInstructions", data.get("player_instructions", ""))),
		"Entrypoint": bool(data.get("Entrypoint", false)),
		"level_name": str(data.get("level_name", "")),
	}
	for key in data.keys():
		if _is_owned_level_key(str(key)):
			continue
		out[key] = _dup(data[key])
	return out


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
const RULE_MAX_CHARS := 4000


## Names of the rules over RULE_MAX_CHARS (trimmed length, like the server).
static func long_rules(behaviors: Variant) -> Array[String]:
	var out: Array[String] = []
	if not (behaviors is Dictionary):
		return out
	for key in (behaviors as Dictionary).keys():
		var value = (behaviors as Dictionary)[key]
		if rule_text(value).strip_edges().length() > RULE_MAX_CHARS:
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

	var models := validate_scene_models(data)
	if not models.get("ok", false):
		return models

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
		for found in pattern.search_all(rule_text(value)):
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
	# Scene-tab model overrides follow the editor, including a clear back to the server default.
	for key in ["LLM", "TickArrival"]:
		out.erase(key)
		if edited.has(key) and edited[key] is Dictionary and not (edited[key] as Dictionary).is_empty():
			out[key] = _dup(edited[key])
	out.erase("TickSpeculate")
	if edited.has("TickSpeculate") and edited["TickSpeculate"] != null:
		var speculate = tick_speculate_value(edited)
		if speculate != null:
			out["TickSpeculate"] = speculate
	# Keys the editor does not show stay on the saved version. A contract map is the
	# exception on a behaviors save: it has to match the rules just saved, including a rename.
	var saved_rules := _rule_name_set(out.get("Behaviors", {}))
	var edited_rules := _rule_name_set(edited.get("Behaviors", {}))
	for key in edited.keys():
		if _is_owned_level_key(str(key)):
			continue
		var value = edited[key]
		var rule_map := value is Dictionary and _is_rule_keyed_map(value, edited_rules)
		if rule_map and part == PART_BEHAVIORS:
			out[key] = _dup(value)
		elif rule_map and not out.has(key) and _is_rule_keyed_map(value, saved_rules):
			out[key] = _dup(value)
		elif not rule_map and not out.has(key):
			out[key] = _dup(value)
	return out


static func part_label(part: String) -> String:
	match part:
		PART_GRID:
			return "grid only"
		PART_BEHAVIORS:
			return "behaviors only"
	return "grid and behaviors"


## Per-scene simulator and arrival-model overrides (python/core/llm/scene_config.py).
const LLM_PROVIDERS := ["anthropic", "xai", "mercury", "openrouter", "celeris", "cerebras"]
const TICK_ARRIVAL_PROVIDERS := ["celeris", "openrouter", "cerebras"]
const CEREBRAS_MAIN_MODEL := "inkling-2-small"
const SCENE_EFFORTS := ["none", "minimal", "instant", "low", "medium", "high", "xhigh", "max"]
const PRESET_DEFAULT := "default"
const PRESET_CEREBRAS_LOW := "cerebras_low"
const PRESET_CEREBRAS_MEDIUM := "cerebras_medium"
const PRESET_CUSTOM := "custom"


static func _scene_field(block: Dictionary, names: Array) -> String:
	for name in names:
		if block.has(name):
			return str(block[name]).strip_edges()
	return ""


static func _thinking_text(block: Dictionary) -> String:
	var raw = null
	for name in ["thinking", "Thinking", "enabled", "Enabled"]:
		if block.has(name):
			raw = block[name]
			break
	if raw == null:
		return ""
	if raw is bool:
		return "on" if raw else "off"
	if raw is int or raw is float:
		if raw == 1:
			return "on"
		if raw == 0:
			return "off"
	var text := str(raw).strip_edges().to_lower()
	if text in ["1", "on", "true", "yes"]:
		return "on"
	if text in ["0", "off", "false", "no"]:
		return "off"
	return text


## Canonical LLM or TickArrival block from a level, or {} when omitted or empty.
static func scene_model_block(data: Dictionary, key: String) -> Dictionary:
	var raw = data.get(key, data.get(key.to_lower(), null))
	if raw == null or not (raw is Dictionary):
		return {}
	var block: Dictionary = raw
	var out := {}
	var provider := _scene_field(block, ["provider", "Provider"]).to_lower()
	var model := _scene_field(block, ["model", "Model"])
	var effort := _scene_field(block, ["reasoning_effort", "ReasoningEffort"])
	if not provider.is_empty():
		out["provider"] = provider
	if not model.is_empty():
		out["model"] = model
	if not effort.is_empty():
		out["reasoning_effort"] = effort
	if key == "TickArrival":
		var thinking := _thinking_text(block)
		if thinking == "on" or thinking == "off":
			out["thinking"] = thinking
	var cap = _max_completion_tokens(block)
	if cap != null:
		out["max_completion_tokens"] = cap
	return out


## Positive int cap from a scene model block, or null when omitted or unreadable.
static func _max_completion_tokens(block: Dictionary):
	var raw = null
	for name in ["max_completion_tokens", "MaxCompletionTokens"]:
		if block.has(name):
			raw = block[name]
			break
	if raw == null:
		return null
	if raw is bool:
		return null
	if raw is int:
		return raw if raw > 0 else null
	if raw is float:
		if raw > 0.0 and raw == floor(raw):
			return int(raw)
		return null
	if raw is String:
		var text := str(raw).strip_edges()
		if text.is_valid_int():
			var value := int(text)
			return value if value > 0 else null
	return null


static func cerebras_preset_block(effort: String, thinking: String = "") -> Dictionary:
	var out := {
		"provider": "cerebras",
		"model": CEREBRAS_MAIN_MODEL,
		"reasoning_effort": effort,
	}
	if thinking == "on" or thinking == "off":
		out["thinking"] = thinking
	return out


## Which Scenes-tab preset a stored block matches.
static func scene_model_preset(block: Dictionary) -> String:
	if block.is_empty():
		return PRESET_DEFAULT
	var provider := str(block.get("provider", "")).to_lower()
	var model := str(block.get("model", ""))
	var effort := str(block.get("reasoning_effort", "")).to_lower()
	if provider == "cerebras" and (model.is_empty() or model == CEREBRAS_MAIN_MODEL):
		if effort == "low":
			return PRESET_CEREBRAS_LOW
		if effort == "medium":
			return PRESET_CEREBRAS_MEDIUM
	return PRESET_CUSTOM


static func compact_llm_block(provider: String, model: String, effort: String) -> Dictionary:
	var out := {}
	var p := provider.strip_edges().to_lower()
	var m := model.strip_edges()
	var e := effort.strip_edges()
	if not p.is_empty():
		out["provider"] = p
	if not m.is_empty():
		out["model"] = m
	if not e.is_empty():
		out["reasoning_effort"] = e
	return out


static func compact_tick_arrival_block(provider: String, model: String, effort: String, thinking: String) -> Dictionary:
	var out := compact_llm_block(provider, model, effort)
	var t := thinking.strip_edges().to_lower()
	if t == "on" or t == "off":
		out["thinking"] = t
	return out


## true, false, or null when TickSpeculate is omitted, empty, or unreadable.
static func tick_speculate_value(data: Dictionary):
	if not data.has("TickSpeculate") and not data.has("tickSpeculate") and not data.has("tick_speculate"):
		return null
	var raw = data.get("TickSpeculate", data.get("tickSpeculate", data.get("tick_speculate", null)))
	if raw == null:
		return null
	if raw is bool:
		return raw
	if raw is int or raw is float:
		if raw == 1:
			return true
		if raw == 0:
			return false
	var text := str(raw).strip_edges().to_lower()
	if text.is_empty():
		return null
	if text in ["1", "on", "true", "yes"]:
		return true
	if text in ["0", "off", "false", "no"]:
		return false
	return null


## "", "on", or "off" for the Scenes-tab TickSpeculate picker.
static func tick_speculate_choice(data: Dictionary) -> String:
	var value = tick_speculate_value(data)
	if value == true:
		return "on"
	if value == false:
		return "off"
	return ""


static func validate_scene_models(data: Dictionary) -> Dictionary:
	for key in ["LLM", "TickArrival"]:
		if not data.has(key) or data[key] == null:
			continue
		if not (data[key] is Dictionary):
			return {"ok": false, "error": "%s must be an object." % key}
		var block := scene_model_block(data, key)
		var allowed: Array = LLM_PROVIDERS if key == "LLM" else TICK_ARRIVAL_PROVIDERS
		var provider := str(block.get("provider", ""))
		if not provider.is_empty() and not allowed.has(provider):
			return {"ok": false, "error": "%s.provider '%s' is not supported. Use one of: %s." % [key, provider, ", ".join(allowed)]}
		if key == "TickArrival" and data[key] is Dictionary:
			var raw_thinking := _thinking_text(data[key])
			if not raw_thinking.is_empty() and raw_thinking != "on" and raw_thinking != "off":
				return {"ok": false, "error": "TickArrival.thinking must be on or off."}
		if data[key] is Dictionary:
			var raw_block: Dictionary = data[key]
			var has_cap := raw_block.has("max_completion_tokens") or raw_block.has("MaxCompletionTokens")
			if has_cap and _max_completion_tokens(raw_block) == null:
				return {"ok": false, "error": "%s.max_completion_tokens must be a positive integer." % key}
	if data.has("TickSpeculate") and data["TickSpeculate"] != null:
		var raw = data["TickSpeculate"]
		var empty_text := raw is String and str(raw).strip_edges().is_empty()
		if not empty_text and tick_speculate_value(data) == null:
			return {"ok": false, "error": "TickSpeculate must be true or false."}
	return {"ok": true}


static func scene_model_summary(data: Dictionary, key: String) -> String:
	var block := scene_model_block(data, key)
	if block.is_empty():
		return "server default"
	var parts: Array[String] = []
	if block.has("provider"):
		parts.append(str(block["provider"]))
	if block.has("model"):
		parts.append(str(block["model"]))
	if block.has("reasoning_effort"):
		parts.append(str(block["reasoning_effort"]))
	if block.has("thinking"):
		parts.append("thinking " + str(block["thinking"]))
	if block.has("max_completion_tokens"):
		parts.append("max_completion_tokens " + str(block["max_completion_tokens"]))
	return ", ".join(parts)
