extends SceneTree

## Headless test: tick-chain reaction window and status lines.
##   godot --headless --path thin_godot --script res://tests/test_chain_timing.gd

const ChainTiming := preload("res://scripts/chain_timing.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_check(ChainTiming.window_ms(0, "anything") == 0, "no server window, no wait")
	_check(ChainTiming.window_ms(2500, "") == 2500, "window is the server value")
	_check(ChainTiming.window_ms(2500, "x".repeat(100)) == 2500, "narration does not lengthen a 2500 ms window")
	_check(ChainTiming.window_ms(30000, "x".repeat(5000)) == 30000, "a 30 second window stays 30 seconds")
	_check(ChainTiming.countdown_text(2400, "walk north").begins_with("Next in 3s: walk north"), "countdown rounds up")
	_check(ChainTiming.countdown_text(0, "walk").begins_with("Next in 1s"), "countdown never shows 0s")
	_check("any key to pause" in ChainTiming.countdown_text(2000, "walk"), "countdown mentions any key")
	_check(ChainTiming.short_pending("a\nb") == "a b", "newlines flattened")
	_check(ChainTiming.short_pending("x".repeat(200)).length() == ChainTiming.MAX_PENDING_CHARS, "long text shortened")
	var live := ChainTiming.live_countdown_text(2100)
	_check(live == "The world moves in 3s. Type your move, or press Enter to wait.", "idle live countdown asks to type or wait: %s" % live)
	_check(not ("pause" in live), "live countdown never offers a pause: %s" % live)
	var queued_live := ChainTiming.live_countdown_text(2100, true)
	_check(queued_live == "The world moves in 3s. Press Enter to continue now, or type to change course.", "queued live countdown says Enter continues: %s" % queued_live)
	_check(ChainTiming.live_move_queued("then force the door"), "a real next action is queued")
	_check(not ChainTiming.live_move_queued(""), "empty pending is idle")
	_check(not ChainTiming.live_move_queued(ChainTiming.LIVE_WAIT_PENDING), "the automatic wait is idle")
	_check(not ChainTiming.live_move_queued("  "), "blank pending is idle")
	var paused := ChainTiming.paused_text("go north")
	_check(paused.begins_with("Chain paused. Enter to continue, Esc to stop."), "paused line names Enter and Esc")
	_check("go north" in paused, "paused line keeps the next actions")
	if _failures == 0:
		print("test_chain_timing: OK")
	quit(1 if _failures > 0 else 0)
