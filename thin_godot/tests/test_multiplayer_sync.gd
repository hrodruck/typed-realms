extends SceneTree

## Headless test: invite links, which polled state is applied, and the play-together notices.
##   godot --headless --path thin_godot --script res://tests/test_multiplayer_sync.gd

const MP := preload("res://scripts/multiplayer_sync.gd")
const PlayerPrefs := preload("res://scripts/player_prefs.gd")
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
	_check(MP.level_id_from_search("?level=10_oakhaven_square") == "10_oakhaven_square", "level id read from ?level=")
	_check(MP.level_id_from_search("?join=" + SID + "&level=10_oakhaven_square") == "10_oakhaven_square", "level id among other params")
	_check(MP.realm_share_link("https://rodmel.me/godot-dev/index.html?join=old#top", "10_oakhaven_square") == "https://rodmel.me/godot-dev/index.html?level=10_oakhaven_square", "realm link drops join and fragment")
	_check(MP.persistent_entry_level("oakhaven", "oakhaven_market") == "10_oakhaven_square", "oakhaven share uses the square entry")
	_check(MP.world_from_search("?world=a") == "a", "world shard read from ?world=")
	_check(MP.world_from_search("?level=10_oakhaven_square&world=playtest_1") == "playtest_1", "world shard among other params")
	_check(MP.world_from_search("?world=") == "", "empty ?world= is ignored")
	_check(MP.world_from_search("?world=bad id!") == "badid", "world shard keeps only safe characters")
	_check(MP.world_from_search("?lock_level=10_oakhaven_square") == "", "missing ?world= leaves the default realm")
	_check(MP.realm_share_link("https://rodmel.me/godot-dev/index.html?world=old", "10_oakhaven_square", "a") == "https://rodmel.me/godot-dev/index.html?level=10_oakhaven_square&world=a", "realm link keeps ?world=")
	_check(MP.persistent_entry_level("oakhaven__a", "oakhaven_market") == "10_oakhaven_square", "shard share still uses the oakhaven square entry")
	_check(MP.share_world_param("", "oakhaven__b") == "b", "runtime shard id becomes the share ?world= value")
	_check(PlayerPrefs.world_storage_suffix("") == "", "default oakhaven prefs keep the original keys")
	_check(PlayerPrefs.world_storage_suffix("oakhaven") == "", "explicit oakhaven keeps the original keys")
	_check(PlayerPrefs.world_storage_suffix("a") == "_a", "shard a stores a separate player token")

	# Shared links can set the starting language with ?lang= (alias ?language=)
	_check(MP.language_from_search("?lang=Portuguese") == "Português (BR)", "?lang=Portuguese maps to the Portuguese preset")
	_check(MP.language_from_search("?lang=pt-BR") == "Português (BR)", "?lang=pt-BR maps to the Portuguese preset")
	_check(MP.language_from_search("?lang=en") == "English", "?lang=en maps to English")
	_check(MP.language_from_search("?language=French") == "Français", "?language=French maps to the French preset")
	_check(MP.language_from_search("?lang=High+Valyrian") == "High Valyrian", "plus-encoded custom language is decoded")
	_check(MP.language_from_search("?lang=High%20Valyrian") == "High Valyrian", "percent-encoded custom language is decoded")
	_check(MP.language_from_search("?lang=%20Klingon%20") == "Klingon", "custom language is trimmed")
	_check(MP.language_from_search("?lock_level=10_oakhaven_square&lang=en") == "English", "lang coexists with lock_level")
	_check(MP.language_from_search("?lang=&language=French") == "Français", "empty lang falls back to language")
	_check(MP.language_from_search("?lang=en&language=French") == "English", "lang wins over language")
	_check(MP.language_from_search("") == "", "missing query leaves language unset")
	_check(MP.language_from_search("?lock_level=10_oakhaven_square") == "", "missing ?lang= leaves language unset")
	_check(MP.language_from_search("?lang=") == "", "empty ?lang= leaves language unset")
	var long_custom := "X".repeat(80)
	_check(MP.language_from_search("?lang=" + long_custom).length() == 64, "custom language is capped at 64")

	# Polling never applies an older or equal state
	var shown := {"world_version": 5}
	_check(MP.should_apply({"world_version": 6}, shown), "newer state applied")
	_check(not MP.should_apply({"world_version": 5}, shown), "same state not applied")
	_check(not MP.should_apply({"world_version": 4}, shown), "older state never applied")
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

	# Shared countdown and join indicator
	_check(MP.remaining_ms({"tick_deadline_ms": 50000, "server_time_ms": 38000}) == 12000, "remaining from the server's own clock")
	_check(MP.remaining_ms({"tick_deadline_ms": 0, "server_time_ms": 38000}) == -1, "no deadline armed")
	var joining := {"multiplayer": true, "members": [{"name": "Ana"}, {"name": "Bo"}], "you": {"name": "Bo", "body": "Bo"}, "objects": {"PlayerBody": {}}}
	_check(MP.is_joining(joining), "joining until the body exists")
	joining["objects"]["Bo"] = {}
	_check(not MP.is_joining(joining), "joined once the body exists")
	_check(MP.countdown_text(12000) == "The world moves in 12s. Send your move now (Enter on an empty box to wait).", "the countdown alone")
	_check(MP.countdown_text(12000, false) == "The world moves in 12s. Send your move now (Enter on an empty box to wait).", "countdown with no queued next_action")
	_check(MP.countdown_text(12000, true) == "The world moves in 12s. Press Enter to continue now, or type to change course.", "countdown with a queued next_action")
	_check(MP.status_text(-1, false, PackedStringArray(), true) == "Joining... you'll appear on the next tick", "joining, no tick armed yet")
	_check(MP.status_text(12000, false, PackedStringArray(), true) == "Joining... you'll appear when the world moves in 12s.", "joining shows the countdown once one is armed")
	_check(MP.status_text(12000, false, PackedStringArray(["Ana"]), true) == "Waiting for Ana to move. The world moves in 12s.", "a joining player who sent sees who they wait for")
	_check(MP.status_text(12000, true, PackedStringArray(), true) == "The world is moving...", "a tick in flight wins over joining")
	# The countdown comes from the server deadline and this client's server-clock offset.
	var off := MP.clock_offset({"server_time_ms": 100000}, 40000)  # server clock is 60 s ahead of this client
	_check(off == 60000, "offset estimated from the response")
	_check(MP.remaining_to_deadline(112000, off, 45000) == 7000, "remaining from deadline and corrected clock")
	_check(MP.remaining_to_deadline(112000, off, 45000) == MP.remaining_to_deadline(112000, 0, 105000), "two clients with different clocks agree")
	_check(MP.remaining_to_deadline(0, off, 45000) == -1, "no deadline")
	_check(not MP.is_joining({"multiplayer": true, "members": [{"name": "A"}, {"name": "R"}], "you": {"name": "R", "body": "Rafa", "in_room": true}, "objects": {}}), "server says in room: not joining even if the name differs")
	_check(MP.is_joining({"multiplayer": true, "members": [{"name": "A"}, {"name": "R"}], "you": {"name": "R", "body": "Rafa", "in_room": false}, "objects": {"Rafa": {}}}), "server says not in room yet")
	_check(MP.countdown_text(-1) == "", "nothing to show")
	_check(MP.countdown_text(-1, true) == "", "queued next_action still shows nothing without a countdown")

	# Empty Enter sends the box's suggestion, never the opening instruction
	var first := "Type any action (e.g., look around, open door, talk, hide...)"
	_check(MP.empty_enter_command("open the chest", first) == "open the chest", "empty Enter sends the suggestion")
	_check(MP.empty_enter_command("I wait", first) == "I wait", "empty Enter sends I wait")
	_check(MP.empty_enter_command(first, first) == "wait", "empty Enter before the first tick (no suggestion yet) sends wait")

	_check(MP.empty_enter_command("wait", first) == "wait", "empty Enter sends wait")

	# One status line, one state at a time
	var none := PackedStringArray()
	_check(MP.status_text(30000, true, none, false) == "The world is moving...", "a tick in flight: no countdown")
	_check(MP.status_text(30000, false, none, false) == "The world moves in 30s. Send your move now (Enter on an empty box to wait).", "waiting for this player")
	_check(MP.status_text(30000, false, none, false, false) == "The world moves in 30s. Send your move now (Enter on an empty box to wait).", "countdown, no queued next_action")
	_check(MP.status_text(30000, false, none, false, true) == "The world moves in 30s. Press Enter to continue now, or type to change course.", "countdown, queued next_action")
	_check(MP.status_text(4200, false, PackedStringArray(["Bo"]), false) == "Waiting for Bo to move. The world moves in 5s.", "sent, waiting on the others")
	var st := {"members": [{"name": "Ana"}, {"name": "Bo"}], "pending": ["Ana"]}
	_check(MP.waiting_names(st, "Ana") == PackedStringArray(["Bo"]) and MP.waiting_names(st, "Bo").is_empty(), "who is waited for")
	_check(MP.notices(st, st, "Ana", 0).is_empty(), "waiting is not a separate notice")

	_check(MP.status_text(-1, false, none, false) == "Send your move now (Enter on an empty box to wait).", "no tick armed: the plain request")
	_check(MP.status_text(-1, false, none, false, false) == "Send your move now (Enter on an empty box to wait).", "idle, no queued next_action")
	_check(MP.status_text(-1, false, none, false, true) == "Press Enter to continue now, or type to change course.", "idle, queued next_action")
	_check(MP.status_text(-1, false, PackedStringArray(["Bo"]), false) == "Waiting for Bo to move.", "no tick armed, waiting on the others")
	_check(MP.status_text(-1, true, none, false) == "The world is moving...", "a tick in flight wins")
	var HC := load("res://scripts/http_client.gd")
	_check(HC.socket_url("https://prompt-warrior-dev.onrender.com", "abc") == "wss://prompt-warrior-dev.onrender.com/sessions/abc/ws", "socket url from the backend url")
	_check(HC.socket_url("http://127.0.0.1:8000/", "abc") == "ws://127.0.0.1:8000/sessions/abc/ws", "local socket url")
	var GRd := load("res://scripts/grid_renderer.gd")
	_check(GRd.fallback_color("Hero", {"state": "x; ControlledBy: Ana"}) == GRd.fallback_color("PlayerBody"), "player colour from ControlledBy")
	_check(GRd.fallback_color("PlayerBody", {"state": "rat"}) != GRd.fallback_color("PlayerBody"), "the name alone is not a player")

	# The dev client is recognised with or without the trailing slash
	var HCd := load("res://scripts/http_client.gd")
	_check(HCd.is_dev_path("/godot-dev") and HCd.is_dev_path("/godot-dev/") and HCd.is_dev_path("/godot-dev/index.html"), "dev path with or without slash")
	_check(not HCd.is_dev_path("/godot/") and not HCd.is_dev_path("/godot-development/") and not HCd.is_dev_path("/"), "prod paths are not dev")

	# Bodies are found by ControlledBy
	var objs := {"PlayerBody": {"state": "warrior; ControlledBy: Ana"}, "Bo": {"state": "warrior; ControlledBy: Bo"}, "Rat": {"state": "rat"}}
	_check(MP.body_for(objs, "ana") == "PlayerBody" and MP.body_for(objs, "Bo") == "Bo" and MP.body_for(objs, "Cy") == "", "body by ControlledBy")
	_check(MP.has_player_body({"Hero": {"state": "x; ControlledBy: Ana"}}) and not MP.has_player_body({"Rat": {"state": "rat"}}), "a scene has a player's body")
	var Hk := load("res://scripts/hotkeys.gd")
	_check(Hk.find_player([["Floor", "Floor;Bo"]], "Bo") == Vector2i(1, 0), "hotkeys find this player's body")

	# Smart Assistant: an apply of the scene loaded from the room is a live edit
	var SA := load("res://scripts/smart_assistant_screen.gd")
	var base := {"base_id": "b1", "edit_version": 3, "level_name": "00_one_tool"}
	var live: Dictionary = SA.live_apply_payload({"level_name": "00_one_tool"}, base)
	_check(live.get("mode", "") == "live" and live.get("base_id", "") == "b1" and int(live.get("edit_version", -1)) == 3, "assistant apply is live")
	_check(not SA.live_apply_payload({"level_name": "other"}, base).has("mode"), "another scene keeps the replace path")
	_check(not SA.live_apply_payload({"level_name": "00_one_tool"}, {}).has("mode"), "no base keeps the replace path")

	if _failures == 0:
		print("test_multiplayer_sync: all passed")
	else:
		print("test_multiplayer_sync: %d failed" % _failures)
	quit(1 if _failures > 0 else 0)
