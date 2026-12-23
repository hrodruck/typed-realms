extends SceneTree

## Headless test: optional ?lock_level= parsing and locked restart target.
##   godot --headless --path thin_godot --script res://tests/test_lock_level.gd

const LockLevel := preload("res://scripts/lock_level.gd")
const PlaytestTags := preload("res://scripts/playtest_tags.gd")
const MP := preload("res://scripts/multiplayer_sync.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_check(LockLevel.from_search("") == "", "empty search is unlocked")
	_check(LockLevel.from_search("?") == "", "bare question mark is unlocked")
	_check(LockLevel.from_search("?participant=p01") == "", "participant alone does not lock")
	_check(LockLevel.from_search("?lock_level=") == "", "empty lock_level is unlocked")
	_check(LockLevel.from_search("?lock_level=%20%20") == "", "whitespace-only lock_level is unlocked")
	_check(LockLevel.from_search("?lock_level") == "", "lock_level without a value is unlocked")

	_check(LockLevel.from_search("?lock_level=00_one_tool") == "00_one_tool", "lock_level is read")
	_check(LockLevel.from_search("?participant=p01&lock_level=00_one_tool&consent=yes") == "00_one_tool",
		"lock_level among other params")
	_check(LockLevel.from_search("?lock_level=%2000_one_tool%20") == "00_one_tool", "lock_level is trimmed")
	_check(LockLevel.from_search("?lock_level=00_one_tool_pt_br") == "00_one_tool_pt_br", "encoded-safe id kept")
	_check(LockLevel.from_search("?lock_level=hall+of+lamps") == "hall of lamps", "plus is decoded as space")

	var mixed := "?join=3f2b8c1e-9a4d-4e7f-8b21-0c5d6e7f8a90&participant=anon_42&lock_level=00_one_tool&consent=true"
	_check(LockLevel.from_search(mixed) == "00_one_tool", "lock_level coexists with join and participant")
	_check(PlaytestTags.parse_query(mixed).get("participant") == "anon_42", "participant still parsed beside lock_level")
	_check(PlaytestTags.parse_query(mixed).get("consent") == true, "consent still parsed beside lock_level")
	_check(MP.join_id_from_search(mixed) == "3f2b8c1e-9a4d-4e7f-8b21-0c5d6e7f8a90", "join id still parsed beside lock_level")

	_check(not LockLevel.is_locked(""), "empty id is unlocked")
	_check(LockLevel.is_locked("00_one_tool"), "non-empty id is locked")
	_check(LockLevel.should_autostart("00_one_tool", ""), "locked level auto-starts without join")
	_check(not LockLevel.should_autostart("", ""), "unlocked visit keeps the picker")
	_check(not LockLevel.should_autostart("00_one_tool", "3f2b8c1e-9a4d-4e7f-8b21-0c5d6e7f8a90"),
		"join link does not auto-start the locked level")
	_check(LockLevel.restart_target("00_one_tool") == "00_one_tool", "restart stays on the locked level")
	_check(LockLevel.restart_target("") == "", "unlocked restart returns to the picker")
	_check(LockLevel.restart_target("  00_one_tool  ") == "00_one_tool", "restart target is trimmed")

	if _failures == 0:
		print("test_lock_level: OK")
	quit(1 if _failures > 0 else 0)
