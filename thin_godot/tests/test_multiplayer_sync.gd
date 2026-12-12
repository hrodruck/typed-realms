extends SceneTree

## Headless test: invite links, which polled state is applied, and the play-together notices.
##   godot --headless --path thin_godot --script res://tests/test_multiplayer_sync.gd

const MP := preload("res://scripts/multiplayer_sync.gd")
const SID := "3f2b8c1e-9a4d-4e7f-8b21-0c5d6e7f8a90"

var _failures := 0


func _check(cond: bool, label: String) -> void:
	if cond:
		print("  ok   ", label)
	else:
		_failures += 1
		print("  FAIL ", label)


func _initialize() -> void:
	# Join links
	_check(MP.join_id_from_search("?join=" + SID) == SID, "join id read from ?join=")
	_check(MP.join_id_from_search("?x=1&join=" + SID + "&y=2") == SID, "join id among other params")
	_check(MP.join_id_from_search("") == "", "no query, no join")
	_check(MP.join_id_from_search("?join=") == "", "empty join id ignored")
	_check(MP.join_id_from_search("?join=<script>alert(1)</script>") == "", "malformed join id ignored")
	_check(MP.join_link("https://rodmel.me/godot-dev/index.html?join=old#top", SID) == "https://rodmel.me/godot-dev/index.html?join=" + SID, "link drops the old query and fragment")
	_check(MP.join_link("https://rodmel.me/godot-dev/", SID) == "https://rodmel.me/godot-dev/?join=" + SID, "link from the page address")

	# Polling never applies an older or equal state
	var shown := {"world_version": 5}
	_check(MP.should_apply({"world_version": 6}, shown), "newer state applied")
	_check(not MP.should_apply({"world_version": 5}, shown), "same state not applied")
	_check(not MP.should_apply({"world_version": 4}, shown), "older state never applied")
	_check(MP.should_apply({"world_version": 5, "missed_ticks": [{}]}, shown), "missed ticks applied")
	_check(MP.should_apply({"world_version": 0}, {}), "first state applied")

	# Multiplayer detection
	var one := {"members": [{"name": "Ana", "host": true}]}
	var two := {"multiplayer": true, "members": [{"name": "Ana", "host": true}, {"name": "Bo", "host": false}], "pending": []}
	_check(not MP.is_multiplayer(one), "one member is single player")
	_check(MP.is_multiplayer(two), "two members is multiplayer")

	# Notices
	var n := MP.notices(one, two, "Ana", 0)
	_check(n.has("Bo joined."), "host sees the guest join")
	_check(MP.notices({}, two, "Bo", 0).is_empty(), "no join notice on the first state")
	var edited := two.duplicate(true)
	edited["last_edit"] = {"by": "Bo", "summary": "added a Lantern", "edit_version": 3}
	_check(MP.notices(two, edited, "Ana", 2).has("Scene edited by Bo: added a Lantern"), "edit notice for the other player")
	_check(MP.notices(two, edited, "Ana", 3).is_empty(), "an edit already seen is not repeated")
	_check(MP.notices(two, edited, "Bo", 0).is_empty(), "no notice for my own edit")
	var waiting := two.duplicate(true)
	waiting["pending"] = ["Ana"]
	_check(MP.waiting_text(waiting, "Ana") == "Waiting for Bo…", "waiting for the other player")
	_check(MP.waiting_text(waiting, "Bo") == "", "no waiting text when I have not sent")

	if _failures == 0:
		print("test_multiplayer_sync: all passed")
	else:
		print("test_multiplayer_sync: %d failed" % _failures)
	quit(1 if _failures > 0 else 0)
