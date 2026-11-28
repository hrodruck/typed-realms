extends SceneTree

## Headless test: the Smart Assistant, the assistant chat and the Level Editor recover from HTTP
## failures (timeouts, no connection, 4xx/5xx, 429, malformed answers) without hanging, losing the
## designer's edits or chat input, or showing budget wording. Also the "Accept to apply it" reply
## that came without a usable change (Nov 20, 2026 bug). Fake backends only, no network.
##   godot --headless --path thin_godot --script res://tests/test_http_failures.gd

const Http := preload("res://scripts/http_client.gd")
const Library := preload("res://scripts/level_library.gd")
const LevelData := preload("res://scripts/level_data.gd")
const SCRATCH := "user://test_http_failures/"


class FakeBackend extends Node:
	signal assistant_replied(data: Dictionary)
	signal assistant_failed(message: String, quota_exhausted: bool)
	signal error_occurred(message: String)
	signal level_applied
	signal level_apply_rejected(detail: String)
	signal level_validate_approved
	signal level_validate_rejected(detail: String)
	signal level_snapshot_received(data: Dictionary)
	var session_id := "fake-session"
	var calls: Array = []

	func ask_assistant(message: String, level: Dictionary, history: Array = []) -> void:
		calls.append({"type": "ask", "message": message, "history": history.duplicate(true)})

	func apply_level(level: Dictionary) -> void:
		calls.append({"type": "apply", "level": level})

	func validate_level_behaviors(behaviors: Dictionary) -> void:
		calls.append({"type": "validate"})

	func fetch_level_snapshot() -> void:
		calls.append({"type": "snapshot"})

	func count(t: String) -> int:
		return calls.filter(func(c): return c["type"] == t).size()


var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


static func _no_budget_words(text: String) -> bool:
	var t := text.to_lower()
	return not (t.contains("budget") or t.contains("quota") or t.contains("us$") or t.contains("usd"))


func _initialize() -> void:
	Library.desktop_dir_override = SCRATCH
	_test_parsers()
	await _test_chat_panel()
	await _test_level_editor()
	await _test_smart_screen()
	print("http failures test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_parsers() -> void:
	var ok := HTTPRequest.RESULT_SUCCESS
	var cases := [
		Http.parse_assistant_response(HTTPRequest.RESULT_TIMEOUT, 0, ""),
		Http.parse_assistant_response(HTTPRequest.RESULT_CANT_CONNECT, 0, ""),
		Http.parse_assistant_response(ok, 500, "Internal Server Error"),
		Http.parse_assistant_response(ok, 502, "<html>bad gateway</html>"),
		Http.parse_assistant_response(ok, 200, "{not json"),
		Http.parse_assistant_response(ok, 200, "[1, 2]"),
		Http.parse_assistant_response(ok, 200, "{\"reply\": 5}"),
		Http.parse_assistant_response(ok, 429, "{\"detail\": \"US$2.50 used\"}"),
	]
	for c in cases:
		_check(not c["ok"] and str(c["message"]).length() > 10 and _no_budget_words(c["message"]), "friendly assistant failure: %s" % c)
	_check(cases[1]["message"].contains("Couldn't reach"), "no connection explained")
	_check(cases[2]["message"].contains("HTTP 500"), "5xx explained")
	_check(cases[4]["message"].contains("could not be read"), "malformed 200 explained")
	var sprite_cases := [
		Http.parse_sprite_preview_response(ok, 200, "{\"sprite_id\": \"\"}"),
		Http.parse_sprite_preview_response(ok, 500, "oops"),
		Http.parse_sprite_preview_response(HTTPRequest.RESULT_TIMEOUT, 0, ""),
		Http.parse_sprite_preview_response(HTTPRequest.RESULT_CONNECTION_ERROR, 0, ""),
		Http.parse_sprite_preview_response(ok, 429, "{\"detail\": \"budget gone\"}"),
	]
	for c in sprite_cases:
		_check(not c["ok"] and _no_budget_words(c["message"]), "friendly sprite failure: %s" % c)
	for code in [400, 401, 404, 429, 500, 503]:
		_check(_no_budget_words(Http.friendly_http_error(code, "X failed.")), "no budget words for HTTP %d" % code)


func _test_chat_panel() -> void:
	var screen = load("res://scripts/smart_assistant_screen.gd").new()
	root.add_child(screen)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	screen.set_backend(fake)
	screen.show()
	var level: Dictionary = LevelData.load_template()
	level["level_name"] = "level_test"
	screen.set_level(level)
	var panel = screen.assistant_panel

	# Network failure: not stuck, Send back, input kept, Retry offered and resends the same text.
	panel._input.text = "Turn the stone tiles to grass"
	panel.send(panel._input.text)
	_check(panel.busy and panel._send_button.disabled, "busy while waiting")
	fake.assistant_failed.emit(Http.friendly_transport_error(HTTPRequest.RESULT_CANT_CONNECT), false)
	_check(not panel.busy and not panel._send_button.disabled, "failure clears busy")
	_check(panel._send_button.text == "Send", "no Thinking label left")
	_check(panel._input.text == "Turn the stone tiles to grass", "chat input restored")
	_check(panel._retry_button.visible, "Retry offered after a failure")
	panel._retry_button.pressed.emit()
	_check(fake.count("ask") == 2 and fake.calls[-1]["message"] == "Turn the stone tiles to grass", "Retry resends the message")
	var users: int = panel.history.filter(func(h): return h["role"] == "user").size()
	_check(users == 1, "Retry does not duplicate the message in history (got %d)" % users)

	# The bug: a reply that says "Accept to apply it" with no patch never looks like a proposal.
	fake.assistant_replied.emit({"reply": "This patch turns the whole dungeon into a meadow... Accept to apply it.", "patch": null, "level": null, "summary": "", "patch_error": ""})
	_check(panel.pending.is_empty() and not panel._diff_box.visible, "no proposal without a patch")
	_check(panel.log_text().contains("No change came with this reply") and panel.log_text().contains("Retry"), "says no change came and offers Retry")
	_check(panel._retry_button.visible, "Retry button after a patchless claim")

	# Server flag (cut-off answer) and patch errors offer Retry too.
	panel.send("again")
	fake.assistant_replied.emit({"reply": "I couldn't finish that change...", "patch": null, "level": null, "patch_error": "The assistant's answer was cut off or malformed, so no change came with it.", "retry_suggested": true})
	_check(panel.log_text().contains("cut off") and panel._retry_button.visible, "cut-off answer explained with Retry")

	# A patch with no checked level: explained, not silent.
	panel.send("one more")
	fake.assistant_replied.emit({"reply": "Here.", "patch": {"ops": [{"op": "set_field"}]}, "level": "oops"})
	_check(panel.pending.is_empty() and panel.log_text().contains("could not be shown"), "patch without level explained")

	# Malformed reply field.
	panel.send("weird")
	fake.assistant_replied.emit({"reply": 42})
	_check(not panel.busy, "malformed reply still clears busy")

	# A late answer after the request gave up is ignored.
	panel.send("slow")
	panel.on_assistant_failed("No answer came back from the assistant. Your level is unchanged.", false)
	var before_log: String = panel.log_text()
	fake.assistant_replied.emit({"reply": "late!", "patch": null})
	_check(panel.log_text() == before_log, "late answer ignored")

	# 429 from the server: neutral text, no Retry spam, no budget words.
	panel.send("limit")
	fake.assistant_failed.emit(Http.ASSISTANT_LIMIT_MESSAGE, true)
	_check(not panel.busy and _no_budget_words(panel.log_text()), "429 shows no budget words")
	screen.queue_free()
	fake.queue_free()
	await process_frame


func _test_level_editor() -> void:
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	root.add_child(editor)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	editor._backend = fake
	fake.error_occurred.connect(editor._on_backend_error)
	fake.level_applied.connect(editor._on_level_applied)
	editor.show()
	var tpl := LevelData.load_template()
	tpl["level_name"] = "retry_room"
	editor._populate_from_level(tpl)
	editor._set_tile_text(1, 1, "Floor;PlayerBody;Rug")  # an unsaved edit... saved below

	editor._on_save_pressed()
	_check(fake.count("apply") == 1 and editor._is_busy, "save sends the apply")
	var versions_after_save: int = Library.list_versions("retry_room").size()
	fake.error_occurred.emit(Http.friendly_http_error(503, "Applying the level failed."))
	_check(not editor._is_busy and not editor.save_button.disabled, "editor not stuck after a 503")
	_check(editor.error_label.visible and editor.error_label.text.contains("HTTP 503") and editor.error_label.text.contains("edits are kept"), "inline friendly message: " + editor.error_label.text)
	_check(editor._retry_button != null and editor._retry_button.visible, "Retry offered")
	_check(editor._tile_text(Vector2i(1, 1)) == "Floor;PlayerBody;Rug", "edits kept after the failure")
	_check(editor.level_name_edit.text == "retry_room", "level name kept")
	editor._retry_button.pressed.emit()
	_check(fake.count("apply") == 2 and editor._is_busy, "Retry re-sends the apply")
	_check(Library.list_versions("retry_room").size() == versions_after_save, "Retry does not save another version")
	_check(not editor._retry_button.visible and not editor.error_label.visible, "Retry clears the error")

	# Watchdog: if neither an answer nor an error comes, the editor gives up by itself.
	var gen: int = editor._busy_gen
	editor._busy_gen = gen  # same request
	editor._on_backend_error("No answer from the server.")
	_check(not editor._is_busy and editor._retry_button.visible, "watchdog path frees the editor")

	# Load current: a timeout is retried with the same request.
	editor._on_load_current_pressed()
	fake.error_occurred.emit(Http.friendly_transport_error(HTTPRequest.RESULT_TIMEOUT))
	_check(editor.error_label.text.contains("took too long"), "timeout explained")
	editor._retry_button.pressed.emit()
	_check(fake.count("snapshot") == 2, "Retry re-requests the snapshot")
	editor.queue_free()
	fake.queue_free()
	await process_frame


func _test_smart_screen() -> void:
	var screen = load("res://scripts/smart_assistant_screen.gd").new()
	root.add_child(screen)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	screen.set_backend(fake)
	screen.show()
	var level: Dictionary = LevelData.load_template()
	level["level_name"] = "smart_retry"
	screen.set_level(level)
	screen._on_apply_pressed()
	_check(fake.count("apply") == 1 and screen.is_busy(), "apply sent")
	fake.error_occurred.emit(Http.friendly_transport_error(HTTPRequest.RESULT_CONNECTION_ERROR))
	_check(not screen.is_busy() and screen._retry_button != null and screen._retry_button.visible, "Smart Assistant offers Retry")
	_check(screen.current_level().get("level_name") == "smart_retry", "level kept")
	screen._retry_button.pressed.emit()
	_check(fake.count("apply") == 2, "Retry re-sends the apply")
	screen.queue_free()
	fake.queue_free()
