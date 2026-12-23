extends RefCounted

## Optional page query `?lock_level=<level_id>`. Pure parsing so tests can call it headless.
## When present and non-empty, the client skips the realm picker and stays on that level.

const PlaytestTags := preload("res://scripts/playtest_tags.gd")
const PARAM := "lock_level"


## Level id in a query such as "?lock_level=00_one_tool&participant=p01".
## Empty when the key is missing, blank, or whitespace-only. Other keys are ignored.
static func from_search(search: String) -> String:
	var q := search.strip_edges()
	if q.begins_with("?"):
		q = q.substr(1)
	if q.is_empty():
		return ""
	for part in q.split("&", false):
		if part.is_empty():
			continue
		var kv := part.split("=", true, 1)
		var key := PlaytestTags.decode_query_value(kv[0]).strip_edges()
		if key != PARAM:
			continue
		return PlaytestTags.decode_query_value(kv[1] if kv.size() == 2 else "").strip_edges()
	return ""


static func is_locked(level_id: String) -> bool:
	return not level_id.strip_edges().is_empty()


## Auto-start the locked realm unless a join link is also present (join keeps its own dialog).
static func should_autostart(lock_level: String, join_id: String) -> bool:
	return is_locked(lock_level) and join_id.strip_edges().is_empty()


## After death, victory, or restart: the locked level, or "" to return to the realm picker.
static func restart_target(lock_level: String) -> String:
	return lock_level.strip_edges()
