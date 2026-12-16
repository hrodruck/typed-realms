extends PanelContainer

## Level assistant chat panel for the level editor (built in code, no scene file).
##
## The editor sets `backend`, `get_level` (returns the level being edited, or a dict with
## "_error"), and `accept_handler` (takes level, summary, before; returns "" or an error).
## A reply may carry one patch; the server has already applied it to a copy and run the
## structural and content-safety checks, so `level` in the reply is the checked result.
## A reply may also change other levels of the dungeon or create new ones (`changes`); those are
## shown in the same diff and accepted or undone together through `accept_levels_handler`
## (takes changes, current level or {}, summary, before; returns "" or an error).

const LevelDiff := preload("res://scripts/level_diff.gd")
const LevelData := preload("res://scripts/level_data.gd")
const LevelVersions := preload("res://scripts/level_versions.gd")
const MAX_HISTORY := 12
const THINKING_TEXT := "The assistant is thinking... (this can take up to a minute)"
const SEND_COLOR := Color(0.55, 1.0, 0.6)
const BUSY_COLOR := Color(1.0, 0.8, 0.35)
## Words a reply uses when it claims to have made a change (checked only when no patch came back).
const CLAIM_WORDS := ["done", "updated", "changed", "added", "removed", "replaced", "i've made", "i have made", "now has", "is now", "accept", "patch", "applied", "turns ", "turned"]
## If no answer and no error arrives this long after Send, the panel gives up (never stuck on Thinking).
const WATCHDOG_SEC := 150.0

## Emitted after Accept saved the change, so the host screen can point at the next step.
signal change_accepted(summary: String)
## Emitted when a proposal is waiting for Accept/Undo (true) or not any more (false).
signal proposal_pending_changed(is_pending: bool)

var backend
var get_level: Callable
var accept_handler: Callable
var accept_levels_handler: Callable
## Set false before adding to the tree when the host screen has its own Close button.
var show_close_button := true

var history: Array = []  # [{role, text}] sent with each request
var pending: Dictionary = {}  # {level, summary, before, patch, changes} while a patch awaits Accept
var last_accepted: Dictionary = {}  # {before, summary} for Undo after Accept
var busy := false
var _sent_level: Dictionary = {}  # the level the open request was made from
var _last_message := ""  # the last message sent, for Retry
var _request_gen := 0  # bumps on every send; a watchdog only fires for its own request
var _retry_button: Button

var _log: RichTextLabel
var _input: TextEdit
var _send_button: Button
var _status: Label
var _diff_box: VBoxContainer
var _diff_title: Label
var _diff_grid: GridContainer
var _accept_button: Button
var _accept_grid_button: Button
var _accept_behaviors_button: Button
var _undo_button: Button
var _proposal_banner: Label
var _pulse: Tween


func _ready() -> void:
	_build()
	_connect_backend()


func _build() -> void:
	custom_minimum_size = Vector2(440, 0)
	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 6)
	add_child(vbox)

	var head := HBoxContainer.new()
	var title := Label.new()
	title.text = "Scene assistant"
	title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(title)
	var close_button := Button.new()
	close_button.text = "Close"
	close_button.pressed.connect(hide)
	if show_close_button:
		head.add_child(close_button)
	else:
		close_button.free()
	vbox.add_child(head)

	_log = RichTextLabel.new()
	_log.bbcode_enabled = true
	_log.scroll_following = true
	_log.selection_enabled = true
	_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_log.custom_minimum_size = Vector2(0, 200)
	vbox.add_child(_log)

	_diff_box = VBoxContainer.new()
	_diff_box.visible = false
	_proposal_banner = Label.new()
	_proposal_banner.name = "ProposalBanner"
	_proposal_banner.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_proposal_banner.add_theme_color_override("font_color", Color(1.0, 0.85, 0.3))
	_proposal_banner.add_theme_font_size_override("font_size", 17)
	_diff_box.add_child(_proposal_banner)
	_diff_title = Label.new()
	_diff_title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_diff_box.add_child(_diff_title)
	var scroll := ScrollContainer.new()
	scroll.custom_minimum_size = Vector2(0, 180)
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_diff_grid = GridContainer.new()
	_diff_grid.columns = 3
	_diff_grid.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.add_child(_diff_grid)
	_diff_box.add_child(scroll)
	var buttons := HBoxContainer.new()
	_accept_button = Button.new()
	_accept_button.text = "Accept change"
	_accept_button.tooltip_text = "Apply this change to the scene and save it as a new library version."
	_accept_button.add_theme_color_override("font_color", SEND_COLOR)
	_accept_button.pressed.connect(_on_accept_pressed)
	buttons.add_child(_accept_button)
	_accept_grid_button = Button.new()
	_accept_grid_button.name = "AcceptGridButton"
	_accept_grid_button.text = "Grid only"
	_accept_grid_button.tooltip_text = "Accept only the grid, objects and arrival text of each changed scene; keep their behaviors. New scenes are saved whole."
	_accept_grid_button.pressed.connect(_on_accept_pressed.bind(LevelData.PART_GRID))
	buttons.add_child(_accept_grid_button)
	_accept_behaviors_button = Button.new()
	_accept_behaviors_button.name = "AcceptBehaviorsButton"
	_accept_behaviors_button.text = "Behaviors only"
	_accept_behaviors_button.tooltip_text = "Accept only the behaviors and player instructions of each changed scene; keep their grid. New scenes are saved whole."
	_accept_behaviors_button.pressed.connect(_on_accept_pressed.bind(LevelData.PART_BEHAVIORS))
	buttons.add_child(_accept_behaviors_button)
	_undo_button = Button.new()
	_undo_button.text = "Undo"
	_undo_button.tooltip_text = "Before Accept: discard the proposal. After Accept: go back to the previous scene (saved as a new version)."
	_undo_button.pressed.connect(_on_undo_pressed)
	buttons.add_child(_undo_button)
	_diff_box.add_child(buttons)
	vbox.add_child(_diff_box)

	_input = TextEdit.new()
	_input.placeholder_text = "Ask for ideas or a change to this scene..."
	_input.custom_minimum_size = Vector2(0, 70)
	_input.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	vbox.add_child(_input)
	var row := HBoxContainer.new()
	_status = Label.new()
	_status.name = "AssistantStatus"
	_status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	row.add_child(_status)
	_send_button = Button.new()
	_send_button.name = "SendButton"
	_send_button.text = "Send"
	_send_button.custom_minimum_size = Vector2(110, 36)
	_send_button.tooltip_text = "Send your message (Ctrl+Enter)."
	_send_button.add_theme_color_override("font_color", SEND_COLOR)
	_send_button.pressed.connect(_on_send_pressed)
	_input.gui_input.connect(_on_input_gui_input)
	row.add_child(_send_button)
	_retry_button = Button.new()
	_retry_button.name = "RetryButton"
	_retry_button.text = "Retry"
	_retry_button.tooltip_text = "Send the last message again."
	_retry_button.visible = false
	_retry_button.pressed.connect(retry)
	row.add_child(_retry_button)
	vbox.add_child(row)


func _connect_backend() -> void:
	if backend == null:
		return
	if backend.has_signal("assistant_replied") and not backend.assistant_replied.is_connected(on_assistant_replied):
		backend.assistant_replied.connect(on_assistant_replied)
	if backend.has_signal("assistant_failed") and not backend.assistant_failed.is_connected(on_assistant_failed):
		backend.assistant_failed.connect(on_assistant_failed)


func set_backend(value) -> void:
	backend = value
	if is_inside_tree():
		_connect_backend()


## Clears the conversation (a different level was opened).
func reset() -> void:
	history.clear()
	pending = {}
	last_accepted = {}
	_sent_level = {}
	_last_message = ""
	_request_gen += 1
	busy = false
	if _retry_button:
		_retry_button.visible = false
	if _log:
		_log.clear()
		_update_controls()
		_set_thinking(false)


func _on_send_pressed() -> void:
	send(_input.text)


func _on_input_gui_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and event.keycode == KEY_ENTER and (event.ctrl_pressed or event.meta_pressed):
		get_viewport().set_input_as_handled()
		send(_input.text)


func send(message: String) -> void:
	var text := message.strip_edges()
	if busy or text.is_empty():
		return
	if backend == null or not backend.has_method("ask_assistant"):
		_set_status("The assistant is not available.")
		return
	if "session_id" in backend and str(backend.session_id).is_empty():
		_set_status("No active session. Start the game first.")
		return
	var level: Dictionary = get_level.call() if get_level.is_valid() else {}
	if level.has("_error") or level.is_empty():
		_set_status("Fix the level errors shown in the editor first.")
		return
	_sent_level = level.duplicate(true)
	_append("You", text)
	_last_message = text
	if _input.text.strip_edges() == text:
		_input.text = ""
	busy = true
	_retry_button.visible = false
	_update_controls()
	_set_thinking(true)
	_request_gen += 1
	_start_watchdog(_request_gen)
	var past := history.slice(maxi(0, history.size() - MAX_HISTORY))
	_remember("user", text)
	backend.ask_assistant(text, level, past)


## Sends the last message again (after an error or an answer without a usable change).
func retry() -> void:
	if busy or _last_message.is_empty():
		return
	# Do not send the same request twice in the history.
	if not history.is_empty() and history[-1].get("role") == "user" and history[-1].get("text") == _last_message:
		history.pop_back()
	send(_last_message)


func _start_watchdog(gen: int) -> void:
	if not is_inside_tree():
		return
	get_tree().create_timer(WATCHDOG_SEC).timeout.connect(func() -> void:
		if busy and gen == _request_gen:
			push_warning("[assistant] no answer after %ds; giving up on this request" % int(WATCHDOG_SEC))
			on_assistant_failed("No answer came back from the assistant. Your level is unchanged.", false))


func _offer_retry() -> void:
	if _retry_button and not _last_message.is_empty():
		_retry_button.visible = true


func on_assistant_replied(data: Dictionary) -> void:
	if not busy:
		push_warning("[assistant] late answer ignored (the request had already timed out or the level changed)")
		return
	busy = false
	_set_thinking(false)
	var raw_reply = data.get("reply", "")
	var reply: String = raw_reply if raw_reply is String else ""
	_append("Assistant", reply if not reply.is_empty() else "(no reply)")
	_remember("assistant", reply)
	var warning := str(data.get("warning", "")).strip_edges() if data.get("warning") is String else ""
	if not warning.is_empty():
		_append_note(warning)
	var level = data.get("level")
	var has_current: bool = level is Dictionary and not (level as Dictionary).is_empty() and data.get("patch") is Dictionary
	var others := other_level_changes(data, str(_sent_level.get("level_name", "")))
	var cap := int(data.get("dungeon_max_levels", 0))
	var dungeon_size: int = (data.get("dungeon") as Array).size() if data.get("dungeon") is Array else 0
	# No patch view without the level the request was made from (e.g. another level was opened).
	if (has_current or not others.is_empty()) and not _sent_level.is_empty() and cap > 0 and dungeon_size > cap:
		_append_note("That change would make this realm %d scenes; the limit is %d. Nothing was changed." % [dungeon_size, cap])
		_offer_retry()
	elif (has_current or not others.is_empty()) and not _sent_level.is_empty():
		var before: Dictionary = _sent_level
		pending = {
			"level": level if has_current else {},
			"summary": str(data.get("summary", "")).strip_edges(),
			"before": before,
			"patch": data.get("patch") if has_current else {},
			"changes": others,
		}
		last_accepted = {}
		_show_diff(before, pending["level"], pending["summary"], others)
		var where := "" if others.is_empty() else " It touches %d level%s: %s." % [changed_level_count(pending), "" if changed_level_count(pending) == 1 else "s", ", ".join(changed_level_names(pending))]
		_append_note("A change is waiting for you below: press Accept change to apply it, or Undo to discard it. Nothing changes until you accept." + where)
		proposal_pending_changed.emit(true)
	elif data.get("patch") is Dictionary:
		# A patch without a checked level (or the level it was made for is gone): never a silent no-op.
		push_warning("[assistant] patch came back without a usable level: level=%s" % typeof(level))
		_append_note("A change came back but could not be shown, so the scene is unchanged. Press Retry to ask again.")
		_offer_retry()
	elif not str(data.get("patch_error", "")).is_empty():
		_append_note("No change proposed: " + str(data.get("patch_error")) + " The scene is unchanged. Press Retry to ask again.")
		_offer_retry()
	elif bool(data.get("retry_suggested", false)) or claims_change(reply):
		_append_note("No change came with this reply, so the scene is unchanged. Press Retry to ask again.")
		_offer_retry()
	_update_controls()


## The reply's changes to levels other than `current_name`: [{level_name, level, before, summary, new}].
static func other_level_changes(data: Dictionary, current_name: String) -> Array:
	var out: Array = []
	var changes = data.get("changes", [])
	if not changes is Array:
		return out
	for c in changes:
		if not c is Dictionary or not (c as Dictionary).get("level") is Dictionary:
			continue
		var lvl_name := str(c.get("level_name", "")).strip_edges()
		if lvl_name.is_empty() or lvl_name == current_name:
			continue
		out.append({
			"level_name": lvl_name,
			"level": c["level"],
			"before": c.get("before") if c.get("before") is Dictionary else {},
			"summary": str(c.get("summary", "")),
			"new": bool(c.get("new", false)),
		})
	return out


## Names of the levels a proposal changes, the current one first; new ones are marked.
static func changed_level_names(proposal: Dictionary) -> Array[String]:
	var names: Array[String] = []
	if proposal.get("level") is Dictionary and not (proposal["level"] as Dictionary).is_empty():
		names.append(str((proposal.get("before", {}) as Dictionary).get("level_name", "this scene")))
	for c in proposal.get("changes", []):
		names.append(str(c["level_name"]) + (" (new)" if c.get("new", false) else ""))
	return names


static func changed_level_count(proposal: Dictionary) -> int:
	return changed_level_names(proposal).size()


## True when a reply sounds like it already changed the level (used only when no patch came back).
static func claims_change(reply: String) -> bool:
	var lower := reply.to_lower()
	for word in CLAIM_WORDS:
		if lower.contains(word):
			return true
	return false


## `message` comes from http_client.gd; on HTTP 429 it is the neutral ASSISTANT_LIMIT_MESSAGE.
func on_assistant_failed(message: String, quota_exhausted: bool) -> void:
	if not busy:
		return
	busy = false
	_set_thinking(false)
	push_warning("[assistant] request failed: %s" % message)
	if quota_exhausted:
		_append_note(message)
	else:
		_append_note("Error: " + message + " Your message is kept: press Retry.")
		_offer_retry()
	# Never lose what the designer typed: put the message back if the box is empty.
	if _input and _input.text.strip_edges().is_empty() and not _last_message.is_empty():
		_input.text = _last_message
	_update_controls()


## The proposal limited to one part ("grid" or "behaviors", see LevelData.merge_parts), level by
## level: each changed level keeps the other part of the version it started from; new levels are
## kept whole. Levels the part does not touch are left out. Returns {level, changes}. Pure, for tests.
static func proposal_part(proposal: Dictionary, part: String) -> Dictionary:
	var before: Dictionary = proposal.get("before", {})
	var level: Dictionary = proposal.get("level", {})
	if part == LevelData.PART_ALL:
		return {"level": level, "changes": proposal.get("changes", [])}
	var current := {}
	if not level.is_empty():
		current = LevelData.merge_parts(before, level, part)
		if LevelVersions.same_level(current, before):
			current = {}
	var changes: Array = []
	for c in proposal.get("changes", []):
		if c.get("new", false) or (c["before"] as Dictionary).is_empty():
			changes.append(c)
			continue
		var merged := LevelData.merge_parts(c["before"], c["level"], part)
		if not LevelVersions.same_level(merged, c["before"]):
			var copy: Dictionary = c.duplicate()
			copy["level"] = merged
			changes.append(copy)
	return {"level": current, "changes": changes}


func _on_accept_pressed(part: String = LevelData.PART_ALL) -> void:
	if pending.is_empty() or busy:
		return
	var err := ""
	var chosen := proposal_part(pending, part)
	var others: Array = chosen["changes"]
	var current_level: Dictionary = chosen["level"]
	var has_current := not current_level.is_empty()
	if part == LevelData.PART_GRID and (pending.get("changes", []) as Array).any(func(c): return c.get("new", false)):
		# New levels are linked through exit rules, which are behaviors: grid only would orphan them.
		_set_status("This change creates new scenes, linked through behaviors. Use Accept change or Behaviors only.")
		return
	if not has_current and others.is_empty():
		_set_status("This change has nothing in the %s part. Pick another option, or Undo." % ("grid" if part == LevelData.PART_GRID else "behaviors"))
		return
	if not others.is_empty():
		if accept_levels_handler.is_valid():
			err = str(accept_levels_handler.call(others, current_level, pending["summary"], pending["before"]))
		else:
			err = "This screen cannot save changes to other levels."
	elif accept_handler.is_valid():
		err = str(accept_handler.call(current_level, pending["summary"] if part == LevelData.PART_ALL else "%s (%s)" % [pending["summary"], LevelData.part_label(part)], pending["before"]))
	if not err.is_empty():
		_set_status(err)
		return
	var after: Dictionary = get_level.call() if get_level.is_valid() else {}
	last_accepted = {"before": pending["before"], "summary": pending["summary"], "after": after, "changes": others, "has_current": has_current}
	var summary := str(pending["summary"]) if not str(pending["summary"]).is_empty() else "assistant change"
	if part != LevelData.PART_ALL:
		summary += " (%s)" % LevelData.part_label(part)
	var where := "" if others.is_empty() else " (levels: %s)" % ", ".join(changed_level_names({"level": current_level, "before": pending["before"], "changes": others}))
	_append_note("Accepted and saved to your library: " + summary + where)
	pending = {}
	_diff_title.text = "Accepted. Undo goes back to the previous version."
	_proposal_banner.text = "Saved. To see it in the game, press Apply & Play Scene below (or Play from start)."
	_set_status("")
	_update_controls()
	proposal_pending_changed.emit(false)
	change_accepted.emit(summary)


func _on_undo_pressed() -> void:
	if busy:
		return
	if not pending.is_empty():
		pending = {}
		_diff_box.visible = false
		_append_note("Proposal discarded.")
		_update_controls()
		proposal_pending_changed.emit(false)
		return
	if last_accepted.is_empty():
		return
	var err := ""
	var note := "undo: " + str(last_accepted["summary"])
	var others: Array = last_accepted.get("changes", [])
	if not others.is_empty() and accept_levels_handler.is_valid():
		var undo: Array = []
		for c in others:
			# A new level is removed again; an edited one goes back to the version it started from.
			undo.append({"level_name": c["level_name"], "level": c["before"], "before": c["level"], "summary": note, "new": false, "delete": c.get("new", false)})
		var current_back: Dictionary = last_accepted["before"] if last_accepted.get("has_current", false) else {}
		err = str(accept_levels_handler.call(undo, current_back, note, last_accepted.get("after", {})))
	elif accept_handler.is_valid():
		err = str(accept_handler.call(last_accepted["before"], note, last_accepted.get("after", {})))
	if not err.is_empty():
		_set_status(err)
		return
	_append_note("Undone; the previous level is saved as a new version.")
	last_accepted = {}
	_diff_box.visible = false
	_update_controls()


func _show_diff(before: Dictionary, after: Dictionary, summary: String, others: Array = []) -> void:
	for child in _diff_grid.get_children():
		_diff_grid.remove_child(child)
		child.queue_free()
	var rows := LevelDiff.diff(before, after) if not after.is_empty() else []
	if not others.is_empty():
		if not rows.is_empty():
			rows.push_front({"section": "Scene", "item": str(before.get("level_name", "this scene")), "before": "", "after": "", "header": true})
		var template := LevelData.load_template()
		for c in others:
			var base: Dictionary = c["before"]
			if c.get("new", false) and not template.has("_error"):
				base = template  # a new level is shown as its changes to the template
			rows.append({"section": "Level", "item": str(c["level_name"]) + (" (new)" if c.get("new", false) else ""), "before": "", "after": "", "header": true})
			rows.append_array(LevelDiff.diff(base, c["level"]))
	_diff_title.text = "Proposed change: %s (%d item%s)" % [summary if not summary.is_empty() else "see below", rows.size(), "" if rows.size() == 1 else "s"]
	_proposal_banner.text = "Not applied yet: press Accept change (or Grid only / Behaviors only) to save it, or Undo to discard it."
	for header in ["What", "Before", "After"]:
		var h := Label.new()
		h.text = header
		h.add_theme_color_override("font_color", Color(0.7, 0.8, 1.0))
		_diff_grid.add_child(h)
	for row in rows:
		if row.get("header", false):
			var head := _cell("Level %s" % row["item"], 110)
			head.add_theme_color_override("font_color", Color(1.0, 0.85, 0.3))
			_diff_grid.add_child(head)
			_diff_grid.add_child(_cell("", 150))
			_diff_grid.add_child(_cell("", 150))
			continue
		_diff_grid.add_child(_cell("%s %s" % [row["section"], row["item"]], 110))
		_diff_grid.add_child(_cell(row["before"] if not str(row["before"]).is_empty() else "(none)", 150))
		_diff_grid.add_child(_cell(row["after"] if not str(row["after"]).is_empty() else "(removed)", 150))
	_diff_box.visible = true


func _cell(text: String, width: int) -> Label:
	var l := Label.new()
	l.text = text
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(width, 0)
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	return l


func diff_row_count() -> int:
	return maxi(0, _diff_grid.get_child_count() / 3 - 1)


func _remember(role: String, text: String) -> void:
	history.append({"role": role, "text": text})
	if history.size() > MAX_HISTORY:
		history = history.slice(history.size() - MAX_HISTORY)


func _append(who: String, text: String) -> void:
	_log.append_text("[b]%s:[/b] %s\n\n" % [who, _escape(text)])


func _append_note(text: String) -> void:
	_log.append_text("[i]%s[/i]\n\n" % _escape(text))


func _escape(text: String) -> String:
	return text.replace("[", "[lb]")


func _set_status(text: String) -> void:
	if _status:
		_status.text = text


## The obvious "working on it" state: Send greys out and says Thinking, the status line turns
## bold yellow and pulses until the answer (or an error) arrives.
func _set_thinking(on: bool) -> void:
	if _pulse:
		_pulse.kill()
		_pulse = null
	if _status == null:
		return
	if on:
		_set_status(THINKING_TEXT)
		_status.add_theme_color_override("font_color", BUSY_COLOR)
		_status.add_theme_font_size_override("font_size", 17)
		_send_button.text = "Thinking..."
		_send_button.add_theme_color_override("font_color", BUSY_COLOR)
		_send_button.add_theme_color_override("font_disabled_color", BUSY_COLOR)
		if is_inside_tree():
			_pulse = create_tween().set_loops()
			_pulse.tween_property(_status, "modulate:a", 0.35, 0.6)
			_pulse.tween_property(_status, "modulate:a", 1.0, 0.6)
	else:
		_set_status("")
		_status.modulate.a = 1.0
		_status.remove_theme_color_override("font_color")
		_status.remove_theme_font_size_override("font_size")
		_send_button.text = "Send"
		_send_button.add_theme_color_override("font_color", SEND_COLOR)
		_send_button.remove_theme_color_override("font_disabled_color")


func _update_controls() -> void:
	if _send_button == null:
		return
	_send_button.disabled = busy
	_accept_button.disabled = busy or pending.is_empty()
	for b in [_accept_grid_button, _accept_behaviors_button]:
		if b:
			b.disabled = busy or pending.is_empty()
	_undo_button.disabled = busy or (pending.is_empty() and last_accepted.is_empty())


func log_text() -> String:
	return _log.get_parsed_text()