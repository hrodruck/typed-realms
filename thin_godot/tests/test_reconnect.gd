extends SceneTree

## Headless test: which failed game requests are resent quietly during a server restart, the
## retry backoff, and the saved session id that lets a page reload resume the run. No network.
##   godot --headless --path thin_godot --script res://tests/test_reconnect.gd

const Http := preload("res://scripts/http_client.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	var ok := HTTPRequest.RESULT_SUCCESS
	_check(Http.should_retry("command", HTTPRequest.RESULT_CANT_CONNECT, 0), "turn resent when the server is down")
	_check(Http.should_retry("state", ok, 502), "read resent on a proxy 502")
	_check(Http.should_retry("start", ok, 503), "start resent while the server drains")
	_check(not Http.should_retry("command", HTTPRequest.RESULT_TIMEOUT, 0), "a turn that timed out is not resent")
	_check(not Http.should_retry("command", ok, 500), "a server error is shown, not resent")
	_check(not Http.should_retry("command", ok, 200), "success is not resent")
	_check(not Http.should_retry("recompute", HTTPRequest.RESULT_CANT_CONNECT, 0), "recompute is never resent")
	_check(not Http.should_retry("level_apply", ok, 503), "level saves are never resent")
	_check(not Http.should_retry("resume_check", HTTPRequest.RESULT_CANT_CONNECT, 0), "main screen check is not resent")
	_check(not Http.should_retry("resume", ok, 503), "Continue is not resent")
	_check(Http._is_continuable(ok, 200, {"has_ended": false}), "live run can be continued")
	_check(not Http._is_continuable(ok, 200, {"has_ended": true, "has_won": true}), "finished run cannot")
	_check(not Http._is_continuable(ok, 404, {"detail": "Unknown session_id"}), "expired run cannot")

	_check(Http.retry_delay_sec(0) == 1.0 and Http.retry_delay_sec(3) == 8.0, "backoff doubles")
	_check(Http.retry_delay_sec(10) == Http.RETRY_MAX_DELAY_SEC, "backoff is capped")
	var total := 0.0
	for i in Http.RETRY_MAX_ATTEMPTS:
		total += Http.retry_delay_sec(i)
	_check(total >= 120.0, "retries outlast a deploy restart (%.0fs)" % total)

	var previous := Http.saved_session_id()
	Http.save_session_id("abc-123")
	_check(Http.saved_session_id() == "abc-123", "session id survives a reload")
	Http.save_session_id("")
	_check(Http.saved_session_id() == "", "finished run is forgotten")
	Http.save_session_id(previous)

	print("reconnect test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)
