extends RefCounted

## Patch notes for the start card. The server owns them (GET /patch-notes, python/data/patch_notes.json);
## the last good answer is cached in user:// for when the server cannot be reached.

const CACHE_PATH := "user://patch_notes_cache.json"
const MONTHS := ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


## {client_version: String, entries: Array of {version, date, items}}. Newest first.
## `parsed` is the decoded JSON; anything else gives empty notes.
static func parse(parsed: Variant) -> Dictionary:
	var empty := {"client_version": "", "entries": []}
	if not (parsed is Dictionary):
		return empty
	var version := str((parsed as Dictionary).get("client_version", "")).strip_edges()
	var entries: Array = []
	var raw = (parsed as Dictionary).get("entries", [])
	if raw is Array:
		for item in raw:
			var entry := _normalize_entry(item)
			if not entry.is_empty():
				entries.append(entry)
	entries.sort_custom(_newer_first)
	return {"client_version": version, "entries": entries}


## The notes cached from the last successful fetch (empty notes when there is none).
static func load_data(path: String = CACHE_PATH) -> Dictionary:
	var file := FileAccess.open(path, FileAccess.READ)
	if file == null:
		return parse(null)
	var parsed = JSON.parse_string(file.get_as_text())
	file.close()
	return parse(parsed)


## Keep a fetched answer for later. Only a readable answer with entries replaces the cache.
static func save_cache(parsed: Variant, path: String = CACHE_PATH) -> void:
	if (parse(parsed)["entries"] as Array).is_empty():
		return
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		return
	file.store_string(JSON.stringify(parsed))
	file.close()


static func _normalize_entry(item: Variant) -> Dictionary:
	if not (item is Dictionary):
		return {}
	var ver := str((item as Dictionary).get("version", "")).strip_edges()
	var date := str((item as Dictionary).get("date", "")).strip_edges()
	if ver.is_empty() or date.is_empty():
		return {}
	var notes: Array[String] = []
	var items = (item as Dictionary).get("items", [])
	if items is Array:
		for line in items:
			var text := str(line).strip_edges()
			if not text.is_empty():
				notes.append(text)
	if notes.is_empty():
		return {}
	return {"version": ver, "date": date, "items": notes}


## True when a should be listed before b (newer date first; same date, higher version first).
static func _newer_first(a: Dictionary, b: Dictionary) -> bool:
	var da := str(a.get("date", ""))
	var db := str(b.get("date", ""))
	if da != db:
		return da > db
	return _version_after(str(a.get("version", "")), str(b.get("version", "")))


static func _version_after(a: String, b: String) -> bool:
	var pa := _version_parts(a)
	var pb := _version_parts(b)
	var n := maxi(pa.size(), pb.size())
	for i in range(n):
		var va := pa[i] if i < pa.size() else 0
		var vb := pb[i] if i < pb.size() else 0
		if va != vb:
			return va > vb
	return false


static func _version_parts(v: String) -> PackedInt32Array:
	var out := PackedInt32Array()
	for part in v.split("."):
		out.append(part.to_int())
	return out


## "2026-11-28" -> "28 Nov 2026". Unknown shapes are left as written.
static func format_date(iso: String) -> String:
	var parts := iso.split("-")
	if parts.size() != 3:
		return iso
	var month := int(parts[1])
	if month < 1 or month > 12:
		return iso
	return "%d %s %s" % [int(parts[2]), MONTHS[month - 1], parts[0]]


static func heading(entry: Dictionary) -> String:
	return "%s — %s" % [entry.get("version", ""), format_date(str(entry.get("date", "")))]
