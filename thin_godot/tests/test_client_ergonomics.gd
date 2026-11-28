extends SceneTree

## Headless test: command history (Up/Down in the command box) and long-rule warnings.
##   godot --headless --path thin_godot --script res://tests/test_client_ergonomics.gd

const CommandHistory := preload("res://scripts/command_history.gd")
const LevelData := preload("res://scripts/level_data.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	# --- Command history
	var h := CommandHistory.new()
	_check(h.previous("typing") == null and h.next() == null, "no history: Up and Down do nothing")
	h.push("look around")
	h.push("  open the door  ")
	h.push("")
	h.push("open the door")  # same as the last one: kept once
	h.push("go north")
	_check(h.size() == 3, "empty and repeated prompts are not stored, got %d" % h.size())
	_check(h.next() == null, "Down without browsing does nothing")
	_check(h.previous("half-typed") == "go north", "Up shows the newest prompt")
	_check(h.previous("go north") == "open the door", "Up again shows the one before")
	_check(h.previous("x") == "look around", "Up reaches the oldest")
	_check(h.previous("x") == "look around", "Up at the oldest stays there")
	_check(h.next() == "open the door", "Down goes newer")
	_check(h.next() == "go north", "Down reaches the newest")
	_check(h.next() == "half-typed", "Down past the newest restores the in-progress text")
	_check(not h.is_browsing() and h.next() == null, "back to typing")
	h.previous("draft")
	h.push("fight")
	_check(not h.is_browsing() and h.previous("") == "fight", "sending a prompt ends browsing; Up starts from it")
	var capped := CommandHistory.new()
	for i in range(CommandHistory.MAX_ENTRIES + 20):
		capped.push("cmd %d" % i)
	_check(capped.size() == CommandHistory.MAX_ENTRIES and capped.previous("") == "cmd %d" % (CommandHistory.MAX_ENTRIES + 19), "history is capped")

	# --- Long rules
	var long_text := "x".repeat(LevelData.RULE_MAX_CHARS + 1)
	_check(LevelData.long_rules({"A": "short", "B": long_text, "C": "y".repeat(LevelData.RULE_MAX_CHARS)}) == ["B"], "only rules over the limit are listed")
	_check(LevelData.long_rules_warning({"A": "short"}) == "", "no warning when every rule fits")
	var warning := LevelData.long_rules_warning({"A": "short", "B": long_text})
	var over := "rules over %d characters" % LevelData.RULE_MAX_CHARS
	_check(warning.contains(over) and warning.contains("B") and not warning.contains("A,"), "warning names the long rules: %s" % warning)
	_check(LevelData.long_rules("not a dictionary").is_empty(), "non-dictionary behaviors are ignored")
	# A long rule never fails the client's structural check (opening and saving to the library work).
	var level := {"level_name": "chessy", "Behaviors": {"B": long_text}, "Objects": {"PlayerBody": {"z_index": 0, "in_grid": false, "state": "", "sprite_description": ""}}, "Grid": [["PlayerBody"]]}
	_check(LevelData.structural_validate(level).get("ok", false), "client structural check does not block long rules: %s" % [LevelData.structural_validate(level)])
	_check(LevelData.apply_rejection_message("Rule 'B' value exceeds maximum length of %d characters." % LevelData.RULE_MAX_CHARS).begins_with("Saved to your library, but not applied: rules over %d characters." % LevelData.RULE_MAX_CHARS), "length rejection is explained")
	_check(LevelData.apply_rejection_message("Too many rules").begins_with("Apply rejected:"), "other rejections keep their wording")

	quit(1 if _failures > 0 else 0)
