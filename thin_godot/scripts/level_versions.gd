extends RefCounted

## Pure version-history logic for the level library (no storage, easy to test).
##
## A history is an Array of entries, oldest first; the last entry is the current version:
##   {"version": int, "saved_at": int (unix seconds, 0 = unknown), "summary": String, "level": Dictionary}

const MAX_VERSIONS := 30
const SUMMARY_MAX_CHARS := 160
const MANUAL_SAVE := "manual save"
const MIGRATED_SUMMARY := "saved before versioning"


static func same_level(a: Dictionary, b: Dictionary) -> bool:
	return _canonical(a) == _canonical(b)


## Sorted-key JSON after a JSON round trip, so 3 (in memory) and 3.0 (read back from
## storage) compare equal.
static func _canonical(level: Dictionary) -> String:
	var normalized = JSON.parse_string(JSON.stringify(_without_name(level)))
	return JSON.stringify(normalized, "", true)


static func _without_name(level: Dictionary) -> Dictionary:
	var copy := level.duplicate(true)
	copy.erase("level_name")
	return copy


static func clean_summary(summary: String) -> String:
	var text := " ".join(summary.strip_edges().split("\n", false)).strip_edges()
	if text.is_empty():
		text = MANUAL_SAVE
	if text.length() > SUMMARY_MAX_CHARS:
		text = text.substr(0, SUMMARY_MAX_CHARS - 3) + "..."
	return text


static func next_version_number(history: Array) -> int:
	if history.is_empty():
		return 1
	return int(history[history.size() - 1].get("version", history.size())) + 1


## Returns a new history with `level` appended as the newest version, unless it equals the
## current version. Keeps at most `max_versions` entries (oldest dropped).
static func append(history: Array, level: Dictionary, summary: String, now: int, max_versions: int = MAX_VERSIONS) -> Array:
	var out := history.duplicate(true)
	if not out.is_empty() and same_level(out[out.size() - 1].get("level", {}), level):
		return out
	out.append({
		"version": next_version_number(out),
		"saved_at": now,
		"summary": clean_summary(summary),
		"level": level.duplicate(true),
	})
	return trim(out, max_versions)


static func trim(history: Array, max_versions: int = MAX_VERSIONS) -> Array:
	var keep := maxi(1, max_versions)
	if history.size() <= keep:
		return history
	return history.slice(history.size() - keep)


## History for a library level saved before versioning existed (or by an older build that
## did not record versions): the stored level becomes version 1, or a new version is added
## when the stored level no longer matches the newest recorded one.
static func reconcile(history: Array, current: Dictionary, now: int) -> Array:
	if current.is_empty():
		return history
	if history.is_empty():
		return [{"version": 1, "saved_at": 0, "summary": MIGRATED_SUMMARY, "level": current.duplicate(true)}]
	return append(history, current, MANUAL_SAVE, now)


static func find(history: Array, version: int) -> Dictionary:
	for entry in history:
		if int(entry.get("version", -1)) == version:
			return entry
	return {}


## Version list without the level bodies, newest first, for the editor UI.
static func describe(history: Array) -> Array:
	var out: Array = []
	for i in range(history.size() - 1, -1, -1):
		var entry: Dictionary = history[i]
		out.append({
			"version": int(entry.get("version", i + 1)),
			"saved_at": int(entry.get("saved_at", 0)),
			"summary": str(entry.get("summary", "")),
			"current": i == history.size() - 1,
		})
	return out


static func label(info: Dictionary, tz_bias_minutes: int = 0) -> String:
	var when := "before versioning"
	var t := int(info.get("saved_at", 0))
	if t > 0:
		when = Time.get_datetime_string_from_unix_time(t + tz_bias_minutes * 60, true)
	var text := "v%d - %s - %s" % [int(info.get("version", 0)), when, str(info.get("summary", ""))]
	if bool(info.get("current", false)):
		text += " (current)"
	return text