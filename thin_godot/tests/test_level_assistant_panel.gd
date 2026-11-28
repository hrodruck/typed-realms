extends SceneTree

## Headless test for the level assistant chat panel inside the Smart Assistant screen, with a
## fake backend (no network).
##   godot --headless --path thin_godot --quit-after 3000 --script res://tests/test_level_assistant_panel.gd

const Library := preload("res://scripts/level_library.gd")
const LevelDiff := preload("res://scripts/level_diff.gd")
const LevelVersions := preload("res://scripts/level_versions.gd")
const SCRATCH := "user://test_level_assistant_panel/"
const QUOTA_MESSAGE := "The level assistant has used today's shared quota. It resets at midnight (Brasilia time)."


class FakeBackend extends Node:
	signal assistant_replied(data: Dictionary)
	signal assistant_failed(message: String, quota_exhausted: bool)
	var session_id := "fake-session"
	var calls: Array = []

	func ask_assistant(message: String, level: Dictionary, history: Array = []) -> void:
		calls.append({"message": message, "level": level, "history": history})


var _failures := 0
var _reached_end := false


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_test_diff()
	_test_parse_response()
	await _test_panel_flow()
	_check(_reached_end, "panel flow ran to the end (a script error stops it early)")
	print("level assistant panel test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


func _test_diff() -> void:
	var a := {"InitialMessage": "hi", "Entrypoint": false, "Behaviors": {"A": "x", "B": "y"},
		"Objects": {"Rat": {"z_index": 50}}, "Grid": [["Floor", "Floor"], ["Wall", "Wall"]]}
	var b := a.duplicate(true)
	b["Behaviors"].erase("B")
	b["Behaviors"]["C"] = "new"
	b["Objects"]["Rat"] = {"z_index": 50.0}  # same value read back as float: no change
	b["Objects"]["Lantern"] = {"z_index": 80}
	b["Grid"][0][1] = "Floor;Lantern"
	b["Entrypoint"] = true
	var rows := LevelDiff.diff(a, b)
	var items: Array = []
	for r in rows:
		items.append("%s %s" % [r["section"], r["item"]])
	_check(items == ["Field Entrypoint", "Behavior B", "Behavior C", "Object Lantern", "Grid row 0, col 1"], "diff rows: %s" % str(items))
	_check(rows[1]["after"] == "" and rows[2]["before"] == "", "added/removed shown as empty side")
	_check(LevelDiff.diff(a, a.duplicate(true)).is_empty(), "no diff for equal levels")


func _test_parse_response() -> void:
	var client: GDScript = load("res://scripts/http_client.gd")
	var ok: Dictionary = client.parse_assistant_response(HTTPRequest.RESULT_SUCCESS, 200, '{"reply": "hi", "patch": null}')
	_check(ok["ok"] and ok["data"]["reply"] == "hi", "200 parsed")
	var quota: Dictionary = client.parse_assistant_response(HTTPRequest.RESULT_SUCCESS, 429,
		JSON.stringify({"detail": QUOTA_MESSAGE, "error": "quota_exhausted", "message": QUOTA_MESSAGE}))
	_check(not quota["ok"] and quota["quota_exhausted"] and quota["message"] == client.ASSISTANT_LIMIT_MESSAGE, "429 shows the neutral message")
	_check(not quota["message"].to_lower().contains("quota") and not quota["message"].to_lower().contains("budget"), "no quota wording")
	var bad: Dictionary = client.parse_assistant_response(HTTPRequest.RESULT_SUCCESS, 503, '{"detail": "The level assistant is unavailable right now."}')
	_check(not bad["ok"] and not bad["quota_exhausted"] and bad["message"].begins_with("The level assistant is unavailable"), "503 detail")
	var timeout: Dictionary = client.parse_assistant_response(HTTPRequest.RESULT_TIMEOUT, 0, "")
	_check(not timeout["ok"] and timeout["message"].contains("too long"), "timeout message")


func _test_panel_flow() -> void:
	for f in ["level_library.json", "level_versions.json", "last_entrypoint.txt"]:
		if FileAccess.file_exists(SCRATCH.path_join(f)):
			DirAccess.remove_absolute(SCRATCH.path_join(f))
	Library.desktop_dir_override = SCRATCH
	var level: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://data/level_template.json"))
	level["level_name"] = "chat_room"

	var editor = load("res://scripts/smart_assistant_screen.gd").new()
	root.add_child(editor)
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	editor.set_backend(fake)
	editor.show()
	var panel = editor.assistant_panel
	_check(panel != null and panel.backend == fake, "assistant UI built")
	editor.set_level(level)
	_check(panel.is_visible_in_tree(), "panel shown in the Smart Assistant screen")

	panel.send("Add a lantern by the door")
	_check(fake.calls.size() == 1, "request sent")
	_check(fake.calls[0]["level"]["level_name"] == "chat_room", "sends the edited level")
	_check(panel.busy and panel._send_button.disabled, "busy while waiting")
	panel.send("second")
	_check(fake.calls.size() == 1, "no double send while busy")

	var patched: Dictionary = fake.calls[0]["level"].duplicate(true)
	patched["Behaviors"]["Lantern"] = "The lantern lights the room."
	patched["Objects"]["Lantern"] = {"z_index": 80, "in_grid": true, "state": "lit", "sprite_description": "a brass lantern"}
	var patch := {"ops": [{"op": "set_behavior", "key": "Lantern", "value": "The lantern lights the room."}]}
	fake.assistant_replied.emit({"reply": "Added a lantern.", "patch": patch, "level": patched, "summary": "add Lantern", "patch_error": ""})
	_check(not panel.busy, "reply clears busy")
	_check(panel.log_text().contains("Added a lantern."), "reply shown")
	_check(not panel.pending.is_empty() and panel._diff_box.visible, "patch awaits Accept")
	_check(panel.diff_row_count() == 2, "diff shows behavior + object (got %d)" % panel.diff_row_count())
	_check(not panel._accept_button.disabled and not panel._undo_button.disabled, "Accept/Undo enabled")

	panel._on_accept_pressed()
	var saved := Library.get_level("chat_room")
	_check(saved.get("Behaviors", {}).has("Lantern"), "Accept saved the change to the library")
	var versions := Library.list_versions("chat_room")
	_check(versions.size() == 1 and versions[0]["summary"] == "add Lantern", "one version with the patch summary")
	_check(editor.current_level()["Behaviors"].has("Lantern"), "screen shows the accepted level")
	_check(panel.pending.is_empty() and not panel.last_accepted.is_empty(), "accepted state")

	panel._on_undo_pressed()
	_check(not Library.get_level("chat_room").get("Behaviors", {}).has("Lantern"), "Undo restores the previous level")
	versions = Library.list_versions("chat_room")
	_check(versions.size() == 2 and str(versions[0]["summary"]).begins_with("undo:"), "Undo saved as a new version")
	_check(not editor.current_level()["Behaviors"].has("Lantern"), "screen shows the undone level")

	# The designer edits while waiting: Accept refuses instead of overwriting the edit.
	panel.send("Make the intro spooky")
	editor.entrypoint_check.button_pressed = not editor.entrypoint_check.button_pressed  # changed while waiting
	var spooky: Dictionary = fake.calls[-1]["level"].duplicate(true)
	spooky["InitialMessage"] = "A cold draft..."
	fake.assistant_replied.emit({"reply": "Done.", "patch": {"ops": []}, "level": spooky, "summary": "set InitialMessage"})
	panel._on_accept_pressed()
	_check(not panel.pending.is_empty(), "proposal kept after refused Accept")
	_check(panel._status.text.contains("changed since you asked"), "explains the refusal: " + panel._status.text)
	_check(Library.list_versions("chat_room").size() == 2, "nothing saved")
	panel._on_undo_pressed()
	_check(panel.pending.is_empty() and not panel._diff_box.visible, "Undo before Accept discards")
	editor.entrypoint_check.button_pressed = not editor.entrypoint_check.button_pressed

	# Reply with only ideas, then a patch error, then the quota message.
	panel.send("Ideas?")
	fake.assistant_replied.emit({"reply": "1. Bats. 2. A riddle.", "patch": null, "level": null, "summary": "", "patch_error": ""})
	_check(panel.pending.is_empty() and not panel._diff_box.visible, "ideas only: no diff")
	panel.send("Remove the player")
	fake.assistant_replied.emit({"reply": "I can't.", "patch": null, "level": null, "patch_error": "PlayerBody must stay."})
	_check(panel.log_text().contains("PlayerBody must stay."), "patch error shown")
	panel.send("More")
	var limit_msg: String = load("res://scripts/http_client.gd").ASSISTANT_LIMIT_MESSAGE
	fake.assistant_failed.emit(limit_msg, true)
	_check(panel.log_text().contains(limit_msg), "limit message shown")
	_check(not panel.log_text().contains("Error: " + limit_msg), "limit message not prefixed")
	_check(not panel.busy, "usable after quota error")
	_check(fake.calls[-1]["history"].size() >= 2, "history sent")

	# A reply that edits another dungeon level and creates a new one: shown, accepted and undone together.
	var cellar := level.duplicate(true)
	cellar["level_name"] = "cellar"
	cellar.erase("level_name")
	Library.save_level("cellar", cellar)
	panel.send("Add a vault behind the cellar")
	var cellar_after := cellar.duplicate(true)
	cellar_after["Behaviors"]["Exit"] = "EastExit leads to 'vault'."
	var vault := level.duplicate(true)
	vault.erase("level_name")
	vault["InitialMessage"] = "A vault."
	fake.assistant_replied.emit({"reply": "This patch adds a vault.", "patch": null, "level": null, "summary": "cellar: set behavior Exit; vault: New level",
		"changes": [{"level_name": "cellar", "level": cellar_after, "before": cellar, "summary": "set behavior Exit", "new": false},
			{"level_name": "vault", "level": vault, "before": null, "summary": "New level", "new": true}],
		"dungeon": ["chat_room", "cellar", "vault"], "dungeon_max_levels": 10})
	_check(not panel.pending.is_empty() and panel._diff_box.visible, "multi-level proposal awaits Accept")
	_check(panel.log_text().contains("cellar, vault (new)"), "names the levels it touches")
	var before_main: Dictionary = editor.current_level()
	panel._on_accept_pressed()
	_check(panel._status.text.is_empty(), "multi-level Accept ok: " + panel._status.text)
	_check(Library.get_level("cellar")["Behaviors"]["Exit"].contains("vault"), "other level saved")
	_check(Library.get_level("vault")["InitialMessage"] == "A vault." and not Library.get_level("vault")["Entrypoint"], "new level saved, not an entry")
	_check(Library.list_versions("cellar")[0]["summary"] == "set behavior Exit", "per-level version summary")
	_check(LevelVersions.same_level(editor.current_level(), before_main), "open level untouched")
	panel._on_undo_pressed()
	_check(Library.get_level("vault").is_empty(), "Undo removes the new level")
	_check(not Library.get_level("cellar")["Behaviors"].has("Exit") or not Library.get_level("cellar")["Behaviors"]["Exit"].contains("vault"), "Undo restores the other level")

	# Client guard for the dungeon cap, and for a second entry level.
	panel.send("Add two more rooms")
	fake.assistant_replied.emit({"reply": "Here.", "patch": null, "level": null, "changes": [{"level_name": "x11", "level": vault, "before": null, "new": true}],
		"dungeon": ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "x11"], "dungeon_max_levels": 10})
	_check(panel.pending.is_empty() and panel.log_text().contains("the limit is 10"), "over-cap proposal refused")
	var LevelData: GDScript = load("res://scripts/level_data.gd")
	_check(LevelData.entry_conflict("room_b", {"level": "room_b", "candidates": ["room_a"]}).contains("room_a"), "second entry refused")
	_check(LevelData.entry_conflict("room_b", {"level": "room_b", "candidates": ["room_b"]}).is_empty(), "own entry ok")
	_check(LevelData.entry_conflict("room_b", {"level": "other", "candidates": ["room_a"]}).is_empty(), "stale answer ignored")

	# Partial saves: the shared merge helper, then Accept "Behaviors only" / "Grid only".
	var LD: GDScript = load("res://scripts/level_data.gd")
	var base := {"level_name": "m", "Grid": [["Floor"]], "Objects": {"Floor": {"state": "old"}}, "InitialMessage": "old intro",
		"Behaviors": {"R": "old rule"}, "PlayerInstructions": "old hint", "Entrypoint": false}
	var edited := {"level_name": "m", "Grid": [["Floor;Rat"]], "Objects": {"Floor": {"state": "new"}, "Rat": {}}, "InitialMessage": "new intro",
		"Behaviors": {"R": "new rule"}, "PlayerInstructions": "new hint", "Entrypoint": true}
	var g: Dictionary = LD.merge_parts(base, edited, LD.PART_GRID)
	_check(g["Grid"] == edited["Grid"] and g["Objects"] == edited["Objects"] and g["InitialMessage"] == "new intro", "grid part saved")
	_check(g["Behaviors"] == base["Behaviors"] and g["PlayerInstructions"] == "old hint", "grid only keeps saved behaviors")
	var bh: Dictionary = LD.merge_parts(base, edited, LD.PART_BEHAVIORS)
	_check(bh["Behaviors"] == edited["Behaviors"] and bh["PlayerInstructions"] == "new hint" and bh["Grid"] == base["Grid"] and bh["Objects"] == base["Objects"], "behaviors only keeps saved grid")
	_check(g["Entrypoint"] and bh["Entrypoint"], "Entrypoint follows what is saved")
	_check(LD.merge_parts({}, edited, LD.PART_GRID) == edited and LD.merge_parts(base, edited, LD.PART_ALL) == edited, "no base or all: whole level")

	var lib_before := Library.get_level("chat_room")
	panel.send("Rename the room and add a rule")
	var both: Dictionary = fake.calls[-1]["level"].duplicate(true)
	both["InitialMessage"] = "A brand new intro."
	both["Behaviors"]["Bell"] = "Ringing the bell calls the guard."
	fake.assistant_replied.emit({"reply": "This patch changes both.", "patch": {"ops": [{"op": "set_behavior"}]}, "level": both, "summary": "two things"})
	panel._on_accept_pressed(LD.PART_BEHAVIORS)
	var kept := Library.get_level("chat_room")
	_check(kept["Behaviors"].has("Bell") and kept["InitialMessage"] == lib_before.get("InitialMessage", kept["InitialMessage"]) and kept["InitialMessage"] != "A brand new intro.", "behaviors only: rule saved, intro kept")
	_check(str(Library.list_versions("chat_room")[0]["summary"]).ends_with("(behaviors only)"), "version says behaviors only")
	panel._on_undo_pressed()
	_check(not Library.get_level("chat_room")["Behaviors"].has("Bell"), "Undo after a partial accept")

	# Grid only is refused when the proposal creates linked new levels.
	panel.send("Add a vault again")
	fake.assistant_replied.emit({"reply": "Vault.", "patch": null, "level": null,
		"changes": [{"level_name": "cellar", "level": cellar_after, "before": Library.get_level("cellar"), "summary": "link", "new": false},
			{"level_name": "vault2", "level": vault, "before": null, "summary": "New level", "new": true}],
		"dungeon": ["chat_room", "cellar", "vault2"], "dungeon_max_levels": 10})
	panel._on_accept_pressed(LD.PART_GRID)
	_check(not panel.pending.is_empty() and Library.get_level("vault2").is_empty() and panel._status.text.contains("new levels"), "grid only refused with new levels")
	var split: Dictionary = panel.proposal_part(panel.pending, LD.PART_BEHAVIORS)
	_check(split["changes"].size() == 2 and split["level"].is_empty(), "behaviors only keeps both levels (new one whole)")
	panel._on_undo_pressed()

	# Opening another level clears the conversation.
	var other := level.duplicate(true)
	other["level_name"] = "other_room"
	editor.set_level(other)
	_check(panel.history.is_empty() and panel.log_text().strip_edges().is_empty(), "new level resets chat")

	editor.queue_free()
	fake.queue_free()
	Library.desktop_dir_override = ""
	_reached_end = true
