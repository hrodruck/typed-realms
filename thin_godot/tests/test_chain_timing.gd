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
	_check(ChainTiming.window_ms(2500, "") == 2500, "empty narration adds nothing")
	_check(ChainTiming.window_ms(2500, "x".repeat(100)) == 2500 + 1500, "reading time grows with the narration")
	_check(ChainTiming.window_ms(2500, "x".repeat(5000)) == 2500 + ChainTiming.READ_MAX_MS, "reading time is capped")
	_check(ChainTiming.countdown_text(2400, "walk north").begins_with("Next in 3s: walk north"), "countdown rounds up")
	_check(ChainTiming.countdown_text(0, "walk").begins_with("Next in 1s"), "countdown never shows 0s")
	_check("any key to pause" in ChainTiming.countdown_text(2000, "walk"), "countdown mentions any key")
	_check(ChainTiming.short_pending("a\nb") == "a b", "newlines flattened")
	_check(ChainTiming.short_pending("x".repeat(200)).length() == ChainTiming.MAX_PENDING_CHARS, "long text shortened")
	var live := ChainTiming.live_countdown_text(2100)
	_check(live.begins_with("The world moves in 3s.") and not ("pause" in live), "live countdown never offers a pause: %s" % live)
	_check("empty box to wait" in live, "with nothing queued, empty Enter waits")
	var live_queued := ChainTiming.live_countdown_text(2100, "then hide behind the oak")
	_check("Next: then hide behind the oak" in live_queued and "wait" not in live_queued, "queued steps are not called a wait: %s" % live_queued)
	_check(not ChainTiming.is_hold_still("then hide"), "a real command is not a hold-still wait")
	_check(ChainTiming.is_hold_still("wait (no new command from the player this tick; they hold still)"), "server wait is a hold-still")
	var paused := ChainTiming.paused_text("go north")
	_check(paused.begins_with("Chain paused. Enter to continue, Esc to stop."), "paused line names Enter and Esc")
	_check("go north" in paused, "paused line keeps the next actions")
	_check(ChainTiming.catchup_ms("") == ChainTiming.CATCHUP_BASE_MS, "catch-up beat with no text")
	_check(ChainTiming.catchup_ms("x".repeat(100)) == ChainTiming.CATCHUP_BASE_MS + 1500, "catch-up grows with the text")
	_check(ChainTiming.catchup_ms("x".repeat(5000)) == ChainTiming.CATCHUP_MAX_MS, "catch-up is capped")
	_check(ChainTiming.catchup_text(1, 3).begins_with("Catching up on the chain (1 of 3)"), "catch-up line counts ticks")
	if _failures == 0:
		print("test_chain_timing: OK")
	quit(1 if _failures > 0 else 0)
