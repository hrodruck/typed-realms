extends RefCounted

## Multi-level import and dungeon export for the Level Editor.
##
## In: any mix of level .json files and .zip files (a .zip holds one dungeon: one .json per level).
## Out: one .zip per dungeon, i.e. every library level linked to the chosen level through its
## behaviors (same rule as the server's python/core/levels/dungeon.py, followed in both directions).
## Everything here is pure or works on user:// scratch files, so it runs the same on web and desktop.

const LevelData := preload("res://scripts/level_data.gd")
const SCRATCH_DIR := "user://level_bundle_tmp/"

const DECISION_OVERWRITE := "overwrite"
const DECISION_SKIP := "skip"


## `files`: Array of {"name": String, "bytes": PackedByteArray}.
## Returns {"levels": Array[Dictionary] (normalized, with level_name), "errors": Array[String]}.
## A later file with the same level name replaces an earlier one (noted in errors).
static func levels_from_files(files: Array) -> Dictionary:
	var by_name: Dictionary = {}
	var order: Array[String] = []
	var errors: Array[String] = []
	for f in files:
		if not f is Dictionary:
			continue
		var fname := str(f.get("name", ""))
		var bytes: PackedByteArray = f.get("bytes", PackedByteArray())
		var ext := fname.get_extension().to_lower()
		var found: Array = []
		if ext == "zip":
			var res := _levels_from_zip_bytes(bytes, fname)
			found = res["levels"]
			errors.append_array(res["errors"])
		elif ext == "json":
			found = [_parse_level(bytes.get_string_from_utf8(), fname, errors)]
		else:
			errors.append("%s: skipped (only .json and .zip files can be imported)." % fname)
			continue
		for level in found:
			if not level is Dictionary or level.is_empty():
				continue
			var lname := str(level.get("level_name", ""))
			if by_name.has(lname):
				errors.append("%s: level '%s' appears more than once; the last copy is used." % [fname, lname])
			else:
				order.append(lname)
			by_name[lname] = level
	var levels: Array = []
	for n in order:
		levels.append(by_name[n])
	return {"levels": levels, "errors": errors}


static func _parse_level(text: String, fname: String, errors: Array[String]) -> Dictionary:
	var level := LevelData.level_from_json_text(text, fname)
	if level.has("_error"):
		errors.append("%s: %s" % [fname, level["_error"]])
		return {}
	var check := LevelData.structural_validate(level)
	if not check.get("ok", false):
		errors.append("%s: %s" % [fname, check.get("error", "invalid level")])
		return {}
	return level


static func _levels_from_zip_bytes(bytes: PackedByteArray, zip_name: String) -> Dictionary:
	var levels: Array = []
	var errors: Array[String] = []
	var path := _scratch_path("import.zip")
	var out := FileAccess.open(path, FileAccess.WRITE)
	if out == null:
		return {"levels": levels, "errors": ["%s: could not read the zip." % zip_name]}
	out.store_buffer(bytes)
	out.close()
	var reader := ZIPReader.new()
	if reader.open(path) != OK:
		DirAccess.remove_absolute(path)
		return {"levels": levels, "errors": ["%s: not a valid zip file." % zip_name]}
	var any_json := false
	for inner in reader.get_files():
		var base := str(inner).get_file()
		if inner.ends_with("/") or inner.begins_with("__MACOSX") or base.begins_with("."):
			continue
		if base.get_extension().to_lower() != "json":
			continue
		any_json = true
		var text := reader.read_file(inner).get_string_from_utf8()
		var level := _parse_level(text, "%s/%s" % [zip_name, base], errors)
		if not level.is_empty():
			levels.append(level)
	reader.close()
	DirAccess.remove_absolute(path)
	if not any_json:
		errors.append("%s: no level .json files inside." % zip_name)
	return {"levels": levels, "errors": errors}


## [{"name", "conflict"}] for each level, in order; conflict = a library level has that name.
static func plan_import(levels: Array, existing_names: Array) -> Array:
	var plan: Array = []
	for level in levels:
		var n := str(level.get("level_name", ""))
		plan.append({"name": n, "conflict": existing_names.has(n)})
	return plan


static func conflicts(plan: Array) -> Array[String]:
	var out: Array[String] = []
	for item in plan:
		if item.get("conflict", false):
			out.append(str(item["name"]))
	return out


## Saves new levels, and conflicting ones whose decision is "overwrite" (as a new version, so the
## old one stays in the history). `save_fn` is Callable(name: String, data: Dictionary) -> bool.
## Returns {"imported": [...], "skipped": [...], "failed": [...]}.
static func apply_import(levels: Array, existing_names: Array, decisions: Dictionary, save_fn: Callable) -> Dictionary:
	var imported: Array[String] = []
	var skipped: Array[String] = []
	var failed: Array[String] = []
	for level in levels:
		var n := str(level.get("level_name", ""))
		if existing_names.has(n) and str(decisions.get(n, DECISION_SKIP)) != DECISION_OVERWRITE:
			skipped.append(n)
			continue
		if save_fn.call(n, level):
			imported.append(n)
		else:
			failed.append(n)
	return {"imported": imported, "skipped": skipped, "failed": failed}


static func import_summary(result: Dictionary, errors: Array) -> String:
	var parts: Array[String] = []
	var imported: Array = result.get("imported", [])
	var skipped: Array = result.get("skipped", [])
	var failed: Array = result.get("failed", [])
	parts.append("Imported %d scene%s%s." % [imported.size(), "" if imported.size() == 1 else "s",
		(": " + ", ".join(imported)) if not imported.is_empty() else ""])
	if not skipped.is_empty():
		parts.append("Skipped: %s." % ", ".join(skipped))
	if not failed.is_empty():
		parts.append("Could not save: %s." % ", ".join(failed))
	if not errors.is_empty():
		parts.append("Problems: %s" % " ".join(errors))
	return " ".join(parts)


# --- Dungeons -----------------------------------------------------------------

## True when `text` names `level_name` as a whole word (letters, digits, underscore).
static func mentions(text: String, level_name: String) -> bool:
	if level_name.is_empty() or not text.contains(level_name):
		return false
	var re := RegEx.new()
	re.compile("(?<![A-Za-z0-9_])" + _regex_escape(level_name) + "(?![A-Za-z0-9_])")
	return re.search(text) != null


static func _regex_escape(s: String) -> String:
	var out := ""
	for ch in s:
		if "\\.^$|?*+()[]{}".contains(ch):
			out += "\\"
		out += ch
	return out


## name -> Array of other level names its behaviors mention.
static func level_links(levels: Dictionary) -> Dictionary:
	var links: Dictionary = {}
	for source in levels.keys():
		var joined := ""
		var level = levels[source]
		var behaviors = level.get("Behaviors", {}) if level is Dictionary else {}
		if behaviors is Dictionary:
			for v in behaviors.values():
				joined += LevelData.rule_text(v) + "\n"
		var targets: Array[String] = []
		for other in levels.keys():
			if other != source and mentions(joined, str(other)):
				targets.append(str(other))
		links[str(source)] = targets
	return links


## Every level linked to `start` through exits in either direction, `start` included, sorted.
static func dungeon_of(start: String, levels: Dictionary) -> Array[String]:
	var out: Array[String] = []
	if not levels.has(start):
		return out
	var links := level_links(levels)
	var undirected: Dictionary = {}
	for a in links.keys():
		for b in links[a]:
			undirected.get_or_add(a, []).append(b)
			undirected.get_or_add(b, []).append(a)
	var seen := {start: true}
	var queue: Array[String] = [start]
	while not queue.is_empty():
		var cur: String = queue.pop_front()
		for nxt in undirected.get(cur, []):
			if not seen.has(nxt):
				seen[nxt] = true
				queue.append(nxt)
	for k in seen.keys():
		out.append(str(k))
	out.sort()
	return out


## Builds a .zip with one "<level_name>.json" per level. Empty bytes on failure.
static func zip_bytes(levels: Dictionary) -> PackedByteArray:
	var path := _scratch_path("export.zip")
	var packer := ZIPPacker.new()
	if packer.open(path) != OK:
		return PackedByteArray()
	for n in levels.keys():
		var data: Dictionary = (levels[n] as Dictionary).duplicate(true)
		data["level_name"] = str(n)
		packer.start_file("%s.json" % n)
		packer.write_file(JSON.stringify(data, "\t").to_utf8_buffer())
		packer.close_file()
	packer.close()
	var bytes := FileAccess.get_file_as_bytes(path)
	DirAccess.remove_absolute(path)
	return bytes


static func dungeon_zip_name(level_name: String) -> String:
	return "%s_dungeon.zip" % level_name


static func _scratch_path(file_name: String) -> String:
	if not DirAccess.dir_exists_absolute(SCRATCH_DIR):
		DirAccess.make_dir_recursive_absolute(SCRATCH_DIR)
	return SCRATCH_DIR.path_join(file_name)


# --- Web file picker / download ------------------------------------------------

## Web build: a multi-select picker for .json and .zip files. `callback` gets one argument, a
## JSON string: [{"name": ..., "b64": ...}, ...]. Keep the returned object alive until it runs.
static func web_pick_files(callback: Callable) -> JavaScriptObject:
	var cb := JavaScriptBridge.create_callback(callback)
	var win := JavaScriptBridge.get_interface("window")
	win._pw_pick_many_cb = cb
	JavaScriptBridge.eval(
		"(function() {" +
		"var i=document.createElement('input');i.type='file';i.multiple=true;" +
		"i.accept='.json,.zip,application/json,application/zip';" +
		"i.onchange=function(e){var fs=Array.from(e.target.files||[]);if(!fs.length)return;" +
		"Promise.all(fs.map(function(f){return f.arrayBuffer().then(function(buf){" +
		"var b=new Uint8Array(buf);var s='';for(var k=0;k<b.length;k+=32768){" +
		"s+=String.fromCharCode.apply(null,b.subarray(k,k+32768));}" +
		"return {name:f.name,b64:btoa(s)};});}))" +
		".then(function(list){window._pw_pick_many_cb(JSON.stringify(list));});};" +
		"i.click();})();"
	)
	return cb


## Decodes the web picker's JSON string into levels_from_files() input.
static func files_from_web_payload(payload: String) -> Array:
	var out: Array = []
	var parsed = JSON.parse_string(payload)
	if not parsed is Array:
		return out
	for item in parsed:
		if item is Dictionary:
			out.append({"name": str(item.get("name", "")), "bytes": Marshalls.base64_to_raw(str(item.get("b64", "")))})
	return out


## Web build: downloads `bytes` as a file.
static func web_download_bytes(file_name: String, bytes: PackedByteArray, mime := "application/zip") -> void:
	var win := JavaScriptBridge.get_interface("window")
	win._pw_dl_name = file_name
	win._pw_dl_b64 = Marshalls.raw_to_base64(bytes)
	win._pw_dl_mime = mime
	JavaScriptBridge.eval(
		"(function() {" +
		"var s=atob(window._pw_dl_b64||'');var b=new Uint8Array(s.length);" +
		"for(var k=0;k<s.length;k++){b[k]=s.charCodeAt(k);}" +
		"var u=URL.createObjectURL(new Blob([b],{type:window._pw_dl_mime}));" +
		"var a=document.createElement('a');a.href=u;a.download=window._pw_dl_name||'dungeon.zip';" +
		"a.click();setTimeout(function(){URL.revokeObjectURL(u);},1000);" +
		"})();"
	)
