extends RefCounted

## Playing together: pure helpers for join links, which polled state to apply, and the short
## notices players see. No nodes or network here, so tests can call them headless.

const PlayerPrefs := preload("res://scripts/player_prefs.gd")
const JOIN_PARAM := "join"
const LEVEL_PARAM := "level"
const WORLD_PARAM := "world"
const MAX_WORLD_LENGTH := 32
## Published entry scenes for persistent shared worlds. Share links open these, not a join id.
const PERSISTENT_ENTRY_LEVELS := {
	"oakhaven": "10_oakhaven_square",
	"prompt_warrior": "00_prompt_warrior",
}


## The session id in a page query such as "?join=<id>" ("" when there is none or it is malformed).
static func join_id_from_search(search: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	for part in q.split("&", false):
		var kv := part.split("=", true, 1)
		if kv.size() == 2 and kv[0] == JOIN_PARAM:
			var id := kv[1].uri_decode().strip_edges()
			if is_valid_session_id(id):
				return id
	return ""


## Session ids are uuid4 strings: hex digits and dashes, 8 to 64 characters.
static func is_valid_session_id(id: String) -> bool:
	if id.length() < 8 or id.length() > 64:
		return false
	for i in id.length():
		var c := id.unicode_at(i)
		var ok := (c >= 48 and c <= 57) or (c >= 65 and c <= 70) or (c >= 97 and c <= 102) or c == 45
		if not ok:
			return false
	return true


## The invite link for this page: its address without query or fragment, plus ?join=<id>.
static func join_link(page_url: String, session_id: String) -> String:
	var base := page_url.split("#")[0].split("?")[0]
	return "%s?%s=%s" % [base, JOIN_PARAM, session_id]


## Starting language from ?lang= (or ?language=). Empty when neither is set.
static func language_from_search(search: String) -> String:
	return PlayerPrefs.language_from_search(search)


## Keep a ?world= shard id to letters, digits, underscore, and hyphen (max 32).
static func sanitize_world_id(value: String) -> String:
	var raw := value.strip_edges()
	var out := ""
	for i in raw.length():
		var c := raw.unicode_at(i)
		var ok := (c >= 48 and c <= 57) or (c >= 65 and c <= 90) or (c >= 97 and c <= 122) or c == 95 or c == 45
		if ok:
			out += raw.substr(i, 1)
			if out.length() >= MAX_WORLD_LENGTH:
				break
	return out


## Shard id in a query such as "?world=a" ("" when missing, blank, or only punctuation).
static func world_from_search(search: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return ""
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		if kv.size() >= 1 and kv[0].uri_decode().strip_edges() == WORLD_PARAM:
			return sanitize_world_id((kv[1] if kv.size() == 2 else "").uri_decode())
	return ""


## The ?world= value to keep on share links: the page shard, else the shard inside a runtime id.
static func share_world_param(page_world: String, runtime_world: String = "") -> String:
	var page := sanitize_world_id(page_world)
	if not page.is_empty():
		return page
	var runtime := runtime_world.strip_edges()
	var sep := runtime.find("__")
	if sep > 0:
		return sanitize_world_id(runtime.substr(sep + 2))
	return ""


## Level id in a query such as "?level=10_oakhaven_square" ("" when missing or blank).
static func level_id_from_search(search: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return ""
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		if kv.size() >= 1 and kv[0].uri_decode().strip_edges() == LEVEL_PARAM:
			return (kv[1] if kv.size() == 2 else "").uri_decode().strip_edges()
	return ""


## The entry scene a persistent world share link should open.
static func persistent_entry_level(world_id: String, current_level: String) -> String:
	var world := world_id.strip_edges()
	if PERSISTENT_ENTRY_LEVELS.has(world):
		return str(PERSISTENT_ENTRY_LEVELS[world])
	var sep := world.find("__")
	if sep > 0:
		var base := world.substr(0, sep)
		if PERSISTENT_ENTRY_LEVELS.has(base):
			return str(PERSISTENT_ENTRY_LEVELS[base])
	return current_level.strip_edges()


## Realm share link: page address without query or fragment, plus ?level=<entry>. Never includes join=.
## When `world_id` is non-empty, the shard is kept as ?world=<id>.
static func realm_share_link(page_url: String, level_id: String, world_id: String = "") -> String:
	var base := page_url.split("#")[0].split("?")[0]
	var level := level_id.strip_edges()
	if level.is_empty():
		return base
	var link := "%s?%s=%s" % [base, LEVEL_PARAM, level.uri_encode()]
	var world := sanitize_world_id(world_id)
	if not world.is_empty():
		link += "&%s=%s" % [WORLD_PARAM, world.uri_encode()]
	return link


static func is_multiplayer(state: Dictionary) -> bool:
	var members = state.get("members", [])
	return bool(state.get("multiplayer", false)) or (members is Array and (members as Array).size() > 1)


## A polled state is applied only when it is newer than what is shown.
## An older or equal state never overwrites the screen.
static func should_apply(polled: Dictionary, shown: Dictionary) -> bool:
	return int(polled.get("world_version", 0)) > int(shown.get("world_version", -1))


## Short notices for what changed from `previous` to `current`, from this player's side.
static func notices(previous: Dictionary, current: Dictionary, my_name: String, seen_edit_version: int) -> Array[String]:
	var out: Array[String] = []
	if not previous.is_empty():
		var before := {}
		for m in previous.get("members", []):
			before[str(m.get("name", ""))] = true
		for m in current.get("members", []):
			var n := str(m.get("name", ""))
			if n != "" and n != my_name and not before.has(n):
				out.append("%s joined." % n)
	var edit = current.get("last_edit", null)
	if edit is Dictionary:
		var by := str(edit.get("by", ""))
		if int(edit.get("edit_version", 0)) > seen_edit_version and by != "" and by != my_name:
			out.append("Scene edited by %s: %s" % [by, str(edit.get("summary", ""))])
	return out  # "Waiting for …" lives in the one status line (status_text)


## Milliseconds from when the server made this state to its next tick; -1 when none is armed.
## Counting from receipt (not the local clock) keeps every client on the same deadline.
## What an empty Enter sends: the box's suggestion; before the first tick (the box still shows the
## opening instruction, no suggestion yet) it sends "wait". Pure, for tests.
static func empty_enter_command(placeholder: String, first_tick_placeholder: String) -> String:
	var text := placeholder.strip_edges()
	if text.begins_with("queued:"):
		text = text.substr(7).strip_edges()
	return "wait" if text == first_tick_placeholder.strip_edges() or text == "" else text


static func remaining_ms(state: Dictionary) -> int:
	var deadline := int(state.get("tick_deadline_ms", 0))
	if deadline <= 0:
		return -1
	return maxi(0, deadline - int(state.get("server_time_ms", deadline)))


## True while this player has joined but the model has not added their body yet.
static func is_joining(state: Dictionary) -> bool:
	var you = state.get("you", null)
	if not (you is Dictionary) or not is_multiplayer(state):
		return false
	if you.has("in_room"):
		return not bool(you.get("in_room"))  # the server knows whether the body is in (any name, renames)
	var body := str(you.get("body", ""))
	var objects = state.get("objects", {})
	return body != "" and objects is Dictionary and not (objects as Dictionary).has(body)


## Seconds left until the server's deadline, from this client's estimate of the server clock
## (server time minus local wall-clock time, in ms). Recomputed every time, never counted down.
static func remaining_to_deadline(deadline_ms: int, offset_ms: int, local_now_ms: int) -> int:
	if deadline_ms <= 0:
		return -1
	return maxi(0, deadline_ms - (local_now_ms + offset_ms))


## The server-clock offset from one response: server_time_ms minus the local time it arrived.
static func clock_offset(state: Dictionary, local_now_ms: int) -> int:
	return int(state.get("server_time_ms", local_now_ms)) - local_now_ms


## The shared countdown line (the long live-clock wording).
## `has_next_action` is true when this player already has a queued next action (empty Enter continues it).
static func countdown_text(remaining: int, has_next_action: bool = false) -> String:
	if remaining < 0:
		return ""
	var secs := maxi(ceili(remaining / 1000.0), 1)
	if has_next_action:
		return "The world moves in %ds. Press Enter to continue now, or type to change course." % secs
	return "The world moves in %ds. Send your move now (Enter on an empty box to wait)." % secs


const WORLD_MOVING_TEXT := "The world is moving..."
const JOINING_TEXT := "Joining... you'll appear on the next tick"
const NAME_HINT := "Your name (up to 24 characters: letters, digits, spaces, - _ ' .)"
const IDLE_TEXT := "Send your move now (Enter on an empty box to wait)."
const IDLE_QUEUED_TEXT := "Press Enter to continue now, or type to change course."


## Idle prompt when no tick is armed. Same queued/idle split as the countdown.
static func idle_text(has_next_action: bool = false) -> String:
	return IDLE_QUEUED_TEXT if has_next_action else IDLE_TEXT


## The object whose state says ControlledBy <name> ("" when none). Pure, for tests.
static func body_for(objects: Dictionary, name: String) -> String:
	var want := name.strip_edges().to_lower()
	if want == "":
		return ""
	for key in objects:
		var obj = objects[key]
		if not (obj is Dictionary):
			continue
		var state := str(obj.get("state", ""))
		var at := state.findn("ControlledBy")
		if at < 0:
			continue
		var rest := state.substr(at + "ControlledBy".length()).strip_edges()
		if not rest.begins_with(":"):
			continue
		var who := rest.substr(1).split(";")[0].split(",")[0].split("(")[0].strip_edges().trim_suffix(".")
		if who.to_lower() == want:
			return str(key)
	return ""


## Whether any object is a player's body (ControlledBy, or PlayerBody in older levels).
static func has_player_body(objects: Dictionary) -> bool:
	if objects.has("PlayerBody"):
		return true
	for key in objects:
		var obj = objects[key]
		if obj is Dictionary and str(obj.get("state", "")).findn("ControlledBy") >= 0:
			return true
	return false


## The names this player waits for: they sent a move, the others have not (empty otherwise).
static func waiting_names(state: Dictionary, my_name: String) -> PackedStringArray:
	var others := PackedStringArray()
	var pending = state.get("pending", [])
	if not (pending is Array) or my_name == "" or not (pending as Array).has(my_name):
		return others
	for m in state.get("members", []):
		var n := str(m.get("name", ""))
		if n != my_name and not (pending as Array).has(n):
			others.append(n)
	return others


## The one status line, exactly one state at a time: the world is moving (a tick in flight), waiting
## on the others, joining (a guest not in the room yet; with the countdown once a tick is armed), the
## countdown asking for this player's move, or (no tick armed yet) the plain request for a move.
static func status_text(remaining: int, moving: bool, waiting: PackedStringArray, joining: bool, has_next_action: bool = false) -> String:
	if moving:
		return WORLD_MOVING_TEXT
	if joining and waiting.is_empty():
		if remaining < 0:
			return JOINING_TEXT
		return "Joining... you'll appear when the world moves in %ds." % maxi(ceili(remaining / 1000.0), 1)
	if remaining < 0:
		if not waiting.is_empty():
			return "Waiting for %s to move." % " and ".join(waiting)
		return idle_text(has_next_action)
	var secs := maxi(ceili(remaining / 1000.0), 1)
	if not waiting.is_empty():
		return "Waiting for %s to move. The world moves in %ds." % [" and ".join(waiting), secs]
	return countdown_text(remaining, has_next_action)


## "Waiting for <names>…" while this player's command waits for the others ("" otherwise).
static func waiting_text(state: Dictionary, my_name: String) -> String:
	var pending = state.get("pending", [])
	if not (pending is Array) or my_name == "" or not (pending as Array).has(my_name):
		return ""
	var others := PackedStringArray()
	for m in state.get("members", []):
		var n := str(m.get("name", ""))
		if n != my_name and not (pending as Array).has(n):
			others.append(n)
	if others.is_empty():
		return ""
	return "Waiting for %s…" % ", ".join(others)
