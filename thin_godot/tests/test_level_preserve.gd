extends SceneTree

## Headless: unknown level fields and prompt-as-code data survive normalize, merge, and the editor.
##   godot --headless --path thin_godot --script res://tests/test_level_preserve.gd

const LevelData := preload("res://scripts/level_data.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_test_plain_level_is_unchanged()
	_test_normalize_keeps_unknown_fields()
	_test_rule_objects_round_trip()
	_test_merge_keeps_what_the_part_does_not_edit()
	await _test_editor_round_trip()
	print("level preserve test: %d failures" % _failures)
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


func _rich() -> Dictionary:
	var level := _plain()
	level["Behaviors"] = {
		"Capture": "Take the piece.",
		"Quiet": {"Texto": "Stay.", "When": "always", "Prescribes": ["Gem"], "Note": "keep me"},
	}
	level["Glossary"] = {
		"Gem": {"definition": "a gem", "invariants": ["It stays."], "owner": "Quiet"},
		"Other": {"definition": "not a rule"},
	}
	level["RuleContracts"] = {
		"Capture": {"Name": "Capture", "When": "when a piece lands", "Prescribes": ["Gem"], "Extra": 1},
		"Quiet": {"Name": "Quiet", "When": "always", "Prescribes": []},
	}
	level["FutureField"] = {"keep": true}
	return level


func _test_plain_level_is_unchanged() -> void:
	var plain := _plain()
	var normalized := LevelData.normalize_level_dict(plain)
	_check(normalized.keys().size() == plain.keys().size(), "plain level gains no keys")
	for key in plain.keys():
		_check(normalized.has(key), "plain level keeps %s" % str(key))
	_check(not normalized.has("Glossary") and not normalized.has("RuleContracts"), "plain level has no program")
	_check(normalized["Behaviors"]["ActionValidity"] == "Allow it.", "plain rule text unchanged")
	var again := LevelData.normalize_level_dict(normalized)
	_check(again.keys().size() == normalized.keys().size(), "normalize is idempotent on a plain level")

	var aliased := {"behaviors": {"A": "x"}, "objects": {}, "grid": [[""]], "entrypoint": true}
	var folded := LevelData.normalize_level_dict(aliased)
	_check(folded["Behaviors"]["A"] == "x" and not folded.has("behaviors"), "behaviors alias is not kept beside Behaviors")
	_check(not folded.has("objects") and not folded.has("grid") and not folded.has("entrypoint"), "lowercase aliases are not a second copy")
	_check(folded["Entrypoint"] == false, "lowercase entrypoint is not promoted")

	var strings := {"A": "hi"}
	var as_text := LevelData.behaviors_as_text(strings)
	as_text["A"] = "changed"
	_check(strings["A"] == "changed", "all-string behaviors are sent as the same dictionary")
	var linked := {"Behaviors": {"Exit": "Then transition to vault."}}
	_check(LevelData.missing_transition_targets(linked, ["vault"]).is_empty(), "string exit still links")


func _test_normalize_keeps_unknown_fields() -> void:
	var rich := _rich()
	var normalized := LevelData.normalize_level_dict(rich)
	_check(normalized["Glossary"]["Gem"]["owner"] == "Quiet", "glossary owner kept")
	_check(normalized["Glossary"]["Gem"]["invariants"][0] == "It stays.", "invariants kept")
	_check(normalized["Glossary"]["Other"]["definition"] == "not a rule", "concept that is not a rule kept")
	_check(normalized["RuleContracts"]["Capture"]["When"] == "when a piece lands", "contract When kept")
	_check(normalized["RuleContracts"]["Capture"]["Prescribes"][0] == "Gem", "contract Prescribes kept")
	_check(normalized["RuleContracts"]["Capture"]["Extra"] == 1, "unknown contract key kept")
	_check(normalized["FutureField"]["keep"] == true, "unknown top-level key kept")
	_check(normalized["Behaviors"]["Capture"] == "Take the piece.", "string rule stays a string")
	normalized["Glossary"]["Gem"]["owner"] = "mutated"
	_check(rich["Glossary"]["Gem"]["owner"] == "Quiet", "normalize does not alias the glossary")
	var twice := LevelData.normalize_level_dict(normalized)
	_check(twice["FutureField"]["keep"] == true and twice["RuleContracts"]["Quiet"]["When"] == "always", "normalize is idempotent")

	var from_json := LevelData.level_from_json_text(JSON.stringify(rich), "chessy.json")
	_check(from_json["Glossary"]["Gem"]["invariants"][0] == "It stays.", "import keeps the glossary")
	_check(from_json["RuleContracts"]["Capture"]["Prescribes"][0] == "Gem", "import keeps contracts")
	_check(from_json["level_name"] == "room", "import still prefers the name in the file")

	var object_rules := {"Quiet": {"Texto": "Stay.", "When": "always", "Prescribes": ["Gem"]}}
	var prose := LevelData.behaviors_as_text(object_rules)
	_check(prose["Quiet"] == "Stay." and object_rules["Quiet"] is Dictionary, "validation sees prose and leaves the rule object")
	var exit_rule := {"Behaviors": {"Exit": {"Texto": "Then transition to vault", "When": "always"}}}
	_check(LevelData.missing_transition_targets(exit_rule, []).has("vault"), "object rule prose still links")


func _test_rule_objects_round_trip() -> void:
	var parts := LevelData.split_rule("Take the piece.")
	_check(parts["text"] == "Take the piece." and parts["extra"].is_empty() and parts["text_key"] == "", "string rule splits to text only")
	_check(LevelData.join_rule(parts["text"], parts["extra"], parts["text_key"]) == "Take the piece.", "string rule joins back to a string")

	var obj := {"Texto": "Stay.", "When": "always", "Prescribes": ["Gem"], "Note": "keep me"}
	var split := LevelData.split_rule(obj)
	_check(split["text"] == "Stay." and split["text_key"] == "Texto", "object rule shows Texto")
	_check(split["extra"]["When"] == "always" and split["extra"]["Note"] == "keep me", "object rule keeps its other keys")
	_check(not split["extra"].has("Texto"), "prose is not also stored as an extra key")
	var joined = LevelData.join_rule("Remain.", split["extra"], split["text_key"])
	_check(joined is Dictionary and joined["Texto"] == "Remain." and joined["When"] == "always" and joined["Prescribes"][0] == "Gem" and joined["Note"] == "keep me", "editing text keeps the contract on the rule")

	var no_prose := {"When": "always", "Prescribes": ["Gem"]}
	var bare := LevelData.split_rule(no_prose)
	var kept = LevelData.join_rule("", bare["extra"], bare["text_key"])
	_check(kept is Dictionary and kept["When"] == "always" and not kept.has("Texto"), "a rule with no prose field is not given one")


func _test_merge_keeps_what_the_part_does_not_edit() -> void:
	var base := _plain()
	var edited := _plain()
	edited["Grid"] = [["Floor", "Rat"]]
	edited["InitialMessage"] = "new intro"
	edited["Behaviors"] = {"ActionValidity": "new rule"}
	edited["PlayerInstructions"] = "new hint"
	edited["Entrypoint"] = true
	var grid_only: Dictionary = LevelData.merge_parts(base, edited, LevelData.PART_GRID)
	_check(grid_only["Grid"] == edited["Grid"] and grid_only["InitialMessage"] == "new intro", "grid part saved")
	_check(grid_only["Behaviors"] == base["Behaviors"] and grid_only["PlayerInstructions"] == "hint", "grid only keeps saved behaviors")
	var behaviors_only: Dictionary = LevelData.merge_parts(base, edited, LevelData.PART_BEHAVIORS)
	_check(behaviors_only["Behaviors"] == edited["Behaviors"] and behaviors_only["PlayerInstructions"] == "new hint" and behaviors_only["Grid"] == base["Grid"], "behaviors only keeps saved grid")
	_check(grid_only["Entrypoint"] and behaviors_only["Entrypoint"], "Entrypoint follows what is saved")
	_check(LevelData.merge_parts({}, edited, LevelData.PART_GRID) == edited and LevelData.merge_parts(base, edited, LevelData.PART_ALL) == edited, "no base or all: whole level")

	var saved := _rich()
	saved.erase("Glossary")
	saved.erase("RuleContracts")
	saved.erase("FutureField")
	var with_program := _rich()
	with_program["Behaviors"] = saved["Behaviors"].duplicate(true)
	with_program["Behaviors"]["Capture"] = "edited in the editor, not saved on grid only"
	var grid_fill: Dictionary = LevelData.merge_parts(saved, with_program, LevelData.PART_GRID)
	_check(grid_fill["Glossary"]["Other"]["definition"] == "not a rule", "grid only fills a glossary the library never had")
	_check(grid_fill["RuleContracts"]["Capture"]["When"] == "when a piece lands", "grid only fills contracts when the rule names still match")
	_check(grid_fill["FutureField"]["keep"] == true, "grid only fills an unknown top-level field")
	_check(grid_fill["Behaviors"]["Capture"] == "Take the piece.", "grid only does not take the editor's rules")

	var renamed := _rich()
	renamed["Behaviors"] = {"Take": "Take it now.", "Quiet": renamed["Behaviors"]["Quiet"]}
	renamed["RuleContracts"] = {"Take": _rich()["RuleContracts"]["Capture"], "Quiet": _rich()["RuleContracts"]["Quiet"]}
	var behaviors_renamed: Dictionary = LevelData.merge_parts(_rich(), renamed, LevelData.PART_BEHAVIORS)
	_check(behaviors_renamed["Behaviors"].has("Take") and behaviors_renamed["RuleContracts"].has("Take"), "behaviors only keeps the renamed rule's contract")
	_check(not behaviors_renamed["RuleContracts"].has("Capture"), "the old contract key does not linger")
	_check(behaviors_renamed["Glossary"]["Gem"]["owner"] == "Quiet", "behaviors only does not rewrite the glossary")

	var stale := _rich()
	stale["Behaviors"] = {"Take": "renamed in the editor"}
	stale["RuleContracts"] = {"Take": {"When": "always"}}
	var grid_stale: Dictionary = LevelData.merge_parts(_rich(), stale, LevelData.PART_GRID)
	_check(grid_stale["Behaviors"].has("Capture") and grid_stale["RuleContracts"].has("Capture"), "grid only does not apply a renamed contract")
	_check(not grid_stale["RuleContracts"].has("Take"), "grid only does not store a contract for a rule it did not save")


func _test_editor_round_trip() -> void:
	var scene: PackedScene = load("res://scenes/panels/LevelEditorScreen.tscn")
	_check(scene != null, "editor scene loads")
	if scene == null:
		return
	var editor = scene.instantiate()
	root.add_child(editor)
	await process_frame
	editor._backend = null

	var rich := _rich()
	rich["Objects"]["Floor"]["sprite_id"] = "abc"
	rich["Objects"]["Floor"]["fill_cell"] = true
	editor._populate_from_level(rich)
	for row in editor.behaviors_container.get_children():
		var key_edit: LineEdit = row.get_node_or_null("KeyEdit")
		if key_edit == null:
			continue
		if key_edit.text == "Capture":
			row.get_node("ValueEdit").text = "Take it now."
		elif key_edit.text == "Quiet":
			row.get_node("ValueEdit").text = "Remain."
	var saved: Dictionary = editor._assemble_level_dict()
	_check(not saved.has("_error"), "assemble succeeds: %s" % str(editor.error_label.text if editor.error_label else ""))
	if saved.has("_error"):
		editor.queue_free()
		return
	_check(saved["Behaviors"]["Capture"] == "Take it now.", "edited string rule is the new text")
	_check(saved["RuleContracts"]["Capture"]["When"] == "when a piece lands", "editing text keeps When")
	_check(saved["RuleContracts"]["Capture"]["Prescribes"][0] == "Gem" and saved["RuleContracts"]["Capture"]["Extra"] == 1, "editing text keeps the rest of the contract")
	var quiet = saved["Behaviors"]["Quiet"]
	_check(quiet is Dictionary and quiet["Texto"] == "Remain." and quiet["When"] == "always" and quiet["Prescribes"][0] == "Gem" and quiet["Note"] == "keep me", "editing an object rule keeps its other keys")
	_check(saved["Glossary"]["Gem"]["owner"] == "Quiet" and saved["Glossary"]["Gem"]["invariants"][0] == "It stays.", "glossary survives the editor")
	_check(saved["Glossary"]["Other"]["definition"] == "not a rule", "concepts that are not rules survive")
	_check(saved["FutureField"]["keep"] == true, "unknown top-level field survives the editor")
	_check(saved["Objects"]["Floor"]["sprite_id"] == "abc" and saved["Objects"]["Floor"]["fill_cell"] == true, "object fields the card already kept still survive")

	for row in editor.behaviors_container.get_children():
		var key_edit: LineEdit = row.get_node_or_null("KeyEdit")
		if key_edit and key_edit.text == "Capture":
			key_edit.text = "Take"
	var renamed: Dictionary = editor._assemble_level_dict()
	_check(renamed["Behaviors"].has("Take") and not renamed["Behaviors"].has("Capture"), "rename changes the rule key")
	_check(renamed["RuleContracts"].has("Take") and not renamed["RuleContracts"].has("Capture"), "rename moves the contract")
	_check(renamed["RuleContracts"]["Take"]["Prescribes"][0] == "Gem" and renamed["RuleContracts"]["Take"]["Name"] == "Capture", "moved contract keeps its own fields")
	_check(renamed["Glossary"].has("Gem") and renamed["Glossary"].has("Other"), "rename does not rename glossary concepts")

	editor._populate_from_level(_plain())
	var plain_saved: Dictionary = editor._assemble_level_dict()
	_check(not plain_saved.has("Glossary") and not plain_saved.has("RuleContracts") and not plain_saved.has("FutureField"), "a later plain level does not inherit the previous program")
	_check(plain_saved["Behaviors"]["ActionValidity"] == "Allow it.", "plain rule is still a string")
	editor.queue_free()
