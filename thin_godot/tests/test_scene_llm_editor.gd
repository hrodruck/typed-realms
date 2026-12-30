extends SceneTree

## Headless: the Scenes tab round-trips LLM and TickArrival, including Cerebras presets
## and a clear back to the server default.
##   godot --headless --path thin_godot --script res://tests/test_scene_llm_editor.gd

const LevelData := preload("res://scripts/level_data.gd")
const LevelDiff := preload("res://scripts/level_diff.gd")
# Loaded at run time: this script uses the BackendClient autoload.
var Screen: GDScript

var _failures := 0
var _reached_end := false


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	Screen = load("res://scripts/smart_assistant_screen.gd")
	_check(Screen != null, "smart assistant screen script loads")
	_test_helpers()
	await _test_editor_round_trip()
	_reached_end = true
	_check(_reached_end, "tests ran to the end (a script error stops them early)")
	print("scene llm editor test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _plain() -> Dictionary:
	return {
		"level_name": "room",
		"Entrypoint": false,
		"InitialMessage": "hi",
		"PlayerInstructions": "hint",
		"Grid": [["Floor"]],
		"Objects": {"Floor": {"z_index": 10, "in_grid": true, "state": "stone", "sprite_description": "floor"}},
		"Behaviors": {"ActionValidity": "Allow it."},
	}


func _test_helpers() -> void:
	var low := LevelData.cerebras_preset_block("low")
	_check(LevelData.scene_model_preset(low) == LevelData.PRESET_CEREBRAS_LOW, "low preset recognized")
	_check(LevelData.scene_model_preset(LevelData.cerebras_preset_block("medium")) == LevelData.PRESET_CEREBRAS_MEDIUM, "medium preset recognized")
	_check(LevelData.scene_model_preset({}) == LevelData.PRESET_DEFAULT, "empty block is server default")
	_check(LevelData.scene_model_preset({"provider": "celeris", "model": "celeris-1-magnus"}) == LevelData.PRESET_CUSTOM, "other providers are custom")
	var parsed := LevelData.scene_model_block({
		"LLM": {"Provider": "Cerebras", "Model": "inkling-2-small", "ReasoningEffort": "low"},
	}, "LLM")
	_check(parsed["provider"] == "cerebras" and parsed["reasoning_effort"] == "low", "PascalCase LLM keys fold")
	var arrival := LevelData.scene_model_block({"TickArrival": {"thinking": true}}, "TickArrival")
	_check(arrival.get("thinking", "") == "on", "boolean thinking becomes on")
	_check(LevelData.validate_scene_models(_plain()).get("ok", false), "plain level has no model override")
	var bad := _plain()
	bad["LLM"] = {"provider": "openai"}
	_check(not LevelData.validate_scene_models(bad).get("ok", true), "unsupported LLM provider is refused")
	var merged := LevelData.merge_parts(
		_plain(),
		{"level_name": "room", "Entrypoint": false, "LLM": low, "TickArrival": {"thinking": "off"},
			"Grid": [["Floor"]], "Objects": _plain()["Objects"], "Behaviors": _plain()["Behaviors"],
			"InitialMessage": "hi", "PlayerInstructions": "hint"},
		LevelData.PART_GRID
	)
	_check(merged.get("LLM", {}).get("reasoning_effort", "") == "low", "grid-only save keeps the editor LLM")
	_check(merged.get("TickArrival", {}).get("thinking", "") == "off", "grid-only save keeps TickArrival thinking")
	var cleared := LevelData.merge_parts(merged, _plain(), LevelData.PART_BEHAVIORS)
	_check(not cleared.has("LLM") and not cleared.has("TickArrival"), "partial save can clear model overrides")
	_check(LevelData.tick_speculate_choice(_plain()) == "", "omitted TickSpeculate is server default")
	_check(LevelData.tick_speculate_choice({"TickSpeculate": false}) == "off", "false TickSpeculate is off")
	_check(LevelData.tick_speculate_choice({"TickSpeculate": true}) == "on", "true TickSpeculate is on")
	var speculate_merged := LevelData.merge_parts(
		_plain(),
		{"level_name": "room", "Entrypoint": false, "TickSpeculate": false,
			"Grid": [["Floor"]], "Objects": _plain()["Objects"], "Behaviors": _plain()["Behaviors"],
			"InitialMessage": "hi", "PlayerInstructions": "hint"},
		LevelData.PART_GRID
	)
	_check(speculate_merged.get("TickSpeculate", true) == false, "grid-only save keeps TickSpeculate off")
	var speculate_cleared := LevelData.merge_parts(speculate_merged, _plain(), LevelData.PART_BEHAVIORS)
	_check(not speculate_cleared.has("TickSpeculate"), "partial save can clear TickSpeculate")
	var bad_speculate := _plain()
	bad_speculate["TickSpeculate"] = "maybe"
	_check(not LevelData.validate_scene_models(bad_speculate).get("ok", true), "bad TickSpeculate is refused")
	var with_models := _plain()
	with_models["LLM"] = low
	if Screen:
		var summary: String = Screen.level_summary(_plain())
		_check(summary.contains("Simulator: server default") and summary.contains("Arrival: server default"), "assistant summary shows defaults")
		_check(summary.contains("Speculate: server default"), "assistant summary shows default speculation")
		_check(Screen.level_summary(with_models).contains("inkling-2-small"), "assistant summary shows the scene model")
		var with_off := _plain()
		with_off["TickSpeculate"] = false
		_check(Screen.level_summary(with_off).contains("Speculate: off"), "assistant summary shows speculation off")
	var rows := LevelDiff.diff(_plain(), with_models)
	var items: Array = []
	for r in rows:
		items.append("%s %s" % [r["section"], r["item"]])
	_check(items.has("Field LLM"), "assistant diff lists an LLM change: %s" % str(items))


func _test_editor_round_trip() -> void:
	var scene: PackedScene = load("res://scenes/panels/LevelEditorScreen.tscn")
	_check(scene != null, "editor scene loads")
	if scene == null:
		return
	var editor = scene.instantiate()
	root.add_child(editor)
	await process_frame
	editor._backend = null

	var levels_page: Node = editor._tab_pages[3]
	_check(levels_page.find_child("LlmPreset", true, false) != null, "Scenes tab has the simulator preset")
	_check(levels_page.find_child("ArrivalPreset", true, false) != null, "Scenes tab has the arrival preset")
	_check(levels_page.find_child("ArrivalThinking", true, false) != null, "Scenes tab has arrival thinking")
	_check(levels_page.find_child("TickSpeculate", true, false) != null, "Scenes tab has tick speculation")

	editor._populate_from_level(_plain())
	var plain_saved: Dictionary = editor._assemble_level_dict()
	_check(not plain_saved.has("_error"), "plain assemble succeeds")
	_check(not plain_saved.has("LLM") and not plain_saved.has("TickArrival"), "server default omits empty model blocks")
	_check(not plain_saved.has("TickSpeculate"), "server default omits TickSpeculate")

	editor._select_choice(editor.llm_preset, LevelData.PRESET_CEREBRAS_LOW)
	editor._select_choice(editor.arrival_preset, LevelData.PRESET_CEREBRAS_MEDIUM)
	editor._select_choice(editor.arrival_thinking, "on")
	editor._select_choice(editor.tick_speculate, "off")
	editor._sync_scene_model_custom()
	var preset_saved: Dictionary = editor._assemble_level_dict()
	_check(preset_saved.get("LLM", {}) == LevelData.cerebras_preset_block("low"), "low preset writes Cerebras inkling-2-small")
	_check(preset_saved.get("TickArrival", {}).get("reasoning_effort", "") == "medium", "arrival medium preset writes effort")
	_check(preset_saved.get("TickArrival", {}).get("thinking", "") == "on", "arrival thinking on is stored")
	_check(preset_saved.get("TickSpeculate", true) == false, "tick speculation off is stored")

	editor._populate_from_level(preset_saved)
	_check(editor._choice_value(editor.llm_preset) == LevelData.PRESET_CEREBRAS_LOW, "reload selects the low preset")
	_check(editor._choice_value(editor.arrival_preset) == LevelData.PRESET_CEREBRAS_MEDIUM, "reload selects the medium preset")
	_check(editor._choice_value(editor.arrival_thinking) == "on", "reload keeps thinking on")
	_check(editor._choice_value(editor.tick_speculate) == "off", "reload keeps speculation off")

	editor._select_choice(editor.llm_preset, LevelData.PRESET_CUSTOM)
	editor._sync_scene_model_custom()
	_check(editor.llm_custom.visible, "custom simulator fields appear")
	editor._select_choice(editor.llm_provider, "openrouter")
	editor.llm_model.text = "meta/muse-ember"
	editor._select_choice(editor.llm_effort, "minimal")
	var custom_saved: Dictionary = editor._assemble_level_dict()
	_check(custom_saved.get("LLM", {}).get("provider", "") == "openrouter", "custom provider is saved")
	_check(custom_saved.get("LLM", {}).get("model", "") == "meta/muse-ember", "custom model is saved")
	_check(custom_saved.get("LLM", {}).get("reasoning_effort", "") == "minimal", "custom effort is saved")

	editor._populate_from_level(custom_saved)
	_check(editor._choice_value(editor.llm_preset) == LevelData.PRESET_CUSTOM, "custom block reloads as Custom")
	_check(editor.llm_model.text == "meta/muse-ember", "custom model reloads")

	editor._select_choice(editor.llm_preset, LevelData.PRESET_DEFAULT)
	editor._select_choice(editor.arrival_preset, LevelData.PRESET_DEFAULT)
	editor._select_choice(editor.arrival_thinking, "")
	editor._select_choice(editor.tick_speculate, "")
	var cleared: Dictionary = editor._assemble_level_dict()
	_check(not cleared.has("LLM") and not cleared.has("TickArrival"), "choosing server default omits the blocks")
	_check(not cleared.has("TickSpeculate"), "choosing server default omits TickSpeculate")

	var pascal := _plain()
	pascal["LLM"] = {"Provider": "cerebras", "Model": "inkling-2-small", "ReasoningEffort": "medium"}
	pascal["TickArrival"] = {"provider": "celeris", "thinking": false}
	editor._populate_from_level(pascal)
	var folded: Dictionary = editor._assemble_level_dict()
	_check(folded.get("LLM", {}).get("provider", "") == "cerebras", "loaded PascalCase LLM writes canonical keys")
	_check(folded.get("TickArrival", {}).get("thinking", "") == "off", "loaded boolean thinking writes off")

	var capped := _plain()
	capped["LLM"] = {
		"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "xhigh",
		"max_completion_tokens": 32768,
	}
	capped["TickArrival"] = {
		"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "xhigh",
		"thinking": "on", "max_completion_tokens": 32768,
	}
	editor._populate_from_level(capped)
	var cap_saved: Dictionary = editor._assemble_level_dict()
	_check(cap_saved.get("LLM", {}).get("max_completion_tokens", 0) == 32768, "editor save keeps LLM max_completion_tokens")
	_check(cap_saved.get("TickArrival", {}).get("max_completion_tokens", 0) == 32768, "editor save keeps TickArrival max_completion_tokens")
	var bad_cap := _plain()
	bad_cap["LLM"] = {"max_completion_tokens": 0}
	_check(not LevelData.validate_scene_models(bad_cap).get("ok", true), "zero max_completion_tokens is refused")
	editor.queue_free()
