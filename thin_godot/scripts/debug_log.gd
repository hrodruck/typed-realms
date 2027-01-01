extends RefCounted

## This run's own model calls (prompt, reply, model, timings), kept in the browser.
## The server returns them inside each turn's response (debug); nothing here is fetched from
## server logs. Held in memory and saved to user:// so a reload keeps the run's log.
## A new run clears it.

const SAVE_PATH := "user://debug_run.json"
const MAX_TURNS := 60  # newest turns kept; prompts are long

static var _calls: Array = []
static var _loaded := false


static func clear() -> void:
	_calls = []
	_loaded = true
	_save()


## Add one response's calls (oldest first), tagged with the turn they came with.
static func add(calls: Array, turn: int) -> void:
	_ensure_loaded()
	var added := false
	for call in calls:
		if call is Dictionary:
			var entry: Dictionary = (call as Dictionary).duplicate()
			entry["turn"] = turn
			_calls.append(entry)
			added = true
	if not added:
		return
	_drop_old_turns()
	_save()


## Keep only the calls of the newest MAX_TURNS distinct turns (by the order they arrived).
static func _drop_old_turns() -> void:
	var turns: Array = []
	for call in _calls:
		var t := int(call.get("turn", 0))
		if not turns.has(t):
			turns.append(t)
	if turns.size() <= MAX_TURNS:
		return
	var keep := turns.slice(turns.size() - MAX_TURNS)
	_calls = _calls.filter(func(call: Dictionary) -> bool: return keep.has(int(call.get("turn", 0))))


## Oldest first.
static func all() -> Array:
	_ensure_loaded()
	return _calls


## Take the "debug" lists out of a RenderState dict (and of its missed_ticks, which come first)
## into the log, leaving the state without them.
static func take_from_state(state: Dictionary) -> void:
	var missed = state.get("missed_ticks", [])
	if missed is Array:
		for tick in missed:
			if tick is Dictionary:
				_take_one(tick)
	_take_one(state)


static func _take_one(state: Dictionary) -> void:
	var calls = state.get("debug", [])
	state.erase("debug")
	if calls is Array and not (calls as Array).is_empty():
		add(calls, int(state.get("turn_number", 0)))


static func _ensure_loaded() -> void:
	if _loaded:
		return
	_loaded = true
	_calls = []
	var file := FileAccess.open(SAVE_PATH, FileAccess.READ)
	if file == null:
		return
	var parsed = JSON.parse_string(file.get_as_text())
	file.close()
	if parsed is Array:
		for item in parsed:
			if item is Dictionary:
				_calls.append(item)


static func _save() -> void:
	var file := FileAccess.open(SAVE_PATH, FileAccess.WRITE)
	if file == null:
		return  # storage is best effort; the in-memory log still works
	file.store_string(JSON.stringify(_calls))
	file.close()


## One line for the list: "T3 · router · go east".
static func label(call: Dictionary) -> String:
	var who := str(call.get("role", "")).strip_edges()
	if who.is_empty():
		who = str(call.get("kind", "call")).strip_edges()
	var cmd := str(call.get("command", "")).strip_edges().replace("\n", " ")
	if cmd.length() > 48:
		cmd = cmd.substr(0, 48) + "…"
	var err := " [error]" if not str(call.get("error", "")).is_empty() else ""
	return "T%d · %s · %s%s" % [int(call.get("turn", 0)), who, cmd, err]


## The details pane: header line, then the reply (with its reasoning sections), then the prompt.
static func detail(call: Dictionary) -> String:
	var head: PackedStringArray = []
	var model := str(call.get("model", "")).strip_edges()
	if not model.is_empty():
		head.append("Model: %s" % model)
	var kind := str(call.get("kind", "")).strip_edges()
	if not kind.is_empty():
		head.append("Kind: %s" % kind)
	if call.get("escalated") != null:
		head.append("Escalated: yes" if bool(call["escalated"]) else "Escalated: no")
	if call.get("latency_ms") != null:
		head.append("Latency: %.0f ms" % float(call["latency_ms"]))
	var usage = call.get("usage", {})
	if usage is Dictionary and not (usage as Dictionary).is_empty():
		head.append("Tokens: in %d, out %d, reasoning %d" % [
			int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)), int(usage.get("reasoning_tokens", 0))])
	var out := "  ".join(head)
	var err := str(call.get("error", ""))
	if not err.is_empty():
		out += "\n\n── Error ──\n" + err
	var reasoning := str(call.get("reasoning", "")).strip_edges()
	if not reasoning.is_empty():
		out += "\n\n── Reasoning ──\n" + reasoning
	out += "\n\n── Reply ──\n" + str(call.get("response", ""))
	out += "\n\n── Prompt ──\n" + str(call.get("prompt", ""))
	return out
