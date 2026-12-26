extends Control

## Smart Assistant: a full-screen overlay for editing a level with the AI assistant, so the
## designer never has to switch to the Level Editor. Built in code (no scene file).
##
## Left: level name, Entrypoint, load/export, a read-only summary of the current level, the
## library and its versions. Right: the assistant chat (LevelAssistantPanel) with the diff and
## Accept/Undo. Bottom: Apply & Play Room, Play from start, Close.

signal closed
signal level_saved(data: Dictionary)
## Run the dungeon from `entrypoint` with the library's latest levels; reopen `level_name` after.
signal play_from_start_requested(entrypoint: String, level_name: String)

const LevelData := preload("res://scripts/level_data.gd")
const Versions := preload("res://scripts/level_versions.gd")
const AssistantPanel := preload("res://scripts/level_assistant_panel.gd")
const TITLE := "Smart Assistant"
const DASH := " \u2014 "
const BACKEND_SIGNALS := {
	"level_snapshot_received": "_on_level_snapshot_received",
	"level_validate_approved": "_on_level_validate_approved",
	"level_validate_rejected": "_on_level_validate_rejected",
	"level_applied": "_on_level_applied",
	"level_apply_rejected": "_on_level_apply_rejected",
	"error_occurred": "_on_backend_error",
	"play_from_start_resolved": "_on_play_from_start_resolved",
}

enum Pending { NONE, SNAPSHOT, LOAD, DOWNLOAD, APPLY }

var backend
var _assistant_realm := ""  # realm the assistant chat belongs to
var _assistant_session := ""  # run (session id) the assistant chat belongs to
var _assistant_session_seen := false
var _level: Dictionary = {}  # the working level (normalized; level_name included)
## Set when the working level came from the room being played (Load Current): {"base_id",
## "edit_version", "level_name"}. Applying it then merges into the room instead of replacing it.
var _live_base: Dictionary = {}
var _next_live_base: Dictionary = {}
var _busy := false
var _pending := Pending.NONE
var _pending_level: Dictionary = {}
var _download_data: Dictionary = {}
var _reopen_level := ""
var _web_upload_cb: JavaScriptObject
var _start_result: Dictionary = {}  # the last play-from-start answer (its dungeon's entry levels)

var title_label: Label
var level_name_edit: LineEdit
var entrypoint_check: CheckBox
var load_current_button: Button
var load_template_button: Button
var upload_button: Button
var download_button: Button
var summary_label: Label
var grid_label: Label
var library_list: ItemList
var load_library_button: Button
var delete_library_button: Button
var version_list: ItemList
var restore_version_button: Button
var assistant_panel: PanelContainer
var apply_button: Button
var start_option: OptionButton
var play_from_start_button: Button
var close_button: Button
var error_label: Label
var status_label: Label
var _upload_dialog: FileDialog
var _download_dialog: FileDialog
var next_step_label: Label
var _apply_pulse: Tween


func _ready() -> void:
	name = "SmartAssistantScreen"
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_STOP
	_build()
	hide()
	set_backend(BackendClient)


func set_backend(value) -> void:
	if backend != null:
		for sig in BACKEND_SIGNALS:
			var cb := Callable(self, BACKEND_SIGNALS[sig])
			if backend.has_signal(sig) and backend.is_connected(sig, cb):
				backend.disconnect(sig, cb)
	backend = value
	if backend != null:
		for sig in BACKEND_SIGNALS:
			var cb := Callable(self, BACKEND_SIGNALS[sig])
			if backend.has_signal(sig) and not backend.is_connected(sig, cb):
				backend.connect(sig, cb)
	if assistant_panel:
		assistant_panel.set_backend(value)


# --- UI ---

func _build() -> void:
	var dimmer := ColorRect.new()
	dimmer.name = "Dimmer"
	dimmer.color = Color(0.05, 0.05, 0.08, 0.92)
	dimmer.mouse_filter = Control.MOUSE_FILTER_IGNORE
	dimmer.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(dimmer)

	var panel := PanelContainer.new()
	panel.name = "Panel"
	add_child(panel)
	panel.set_anchors_preset(Control.PRESET_FULL_RECT)
	panel.offset_left = 40
	panel.offset_top = 20
	panel.offset_right = -40
	panel.offset_bottom = -20
	var margin := MarginContainer.new()
	for side in ["left", "right"]:
		margin.add_theme_constant_override("margin_" + side, 16)
	for side in ["top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 12)
	panel.add_child(margin)
	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 10)
	margin.add_child(vbox)

	title_label = Label.new()
	title_label.text = TITLE
	title_label.add_theme_font_size_override("font_size", 26)
	title_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(title_label)

	var body := HBoxContainer.new()
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	body.add_theme_constant_override("separation", 14)
	vbox.add_child(body)
	body.add_child(_build_left_pane())
	assistant_panel = AssistantPanel.new()
	assistant_panel.name = "AssistantPanel"
	assistant_panel.show_close_button = false
	assistant_panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	assistant_panel.size_flags_vertical = Control.SIZE_EXPAND_FILL
	assistant_panel.get_level = current_level
	assistant_panel.accept_handler = _accept_assistant_level
	assistant_panel.accept_levels_handler = _accept_assistant_levels
	assistant_panel.change_accepted.connect(_on_assistant_change_accepted)
	assistant_panel.proposal_pending_changed.connect(_on_proposal_pending_changed)
	body.add_child(assistant_panel)

	next_step_label = Label.new()
	next_step_label.name = "NextStepLabel"
	next_step_label.add_theme_color_override("font_color", Color(0.55, 1.0, 0.6))
	next_step_label.add_theme_font_size_override("font_size", 17)
	next_step_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	next_step_label.visible = false
	vbox.add_child(next_step_label)

	error_label = Label.new()
	error_label.add_theme_color_override("font_color", Color(1, 0.45, 0.45))
	error_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	error_label.visible = false
	vbox.add_child(error_label)
	status_label = Label.new()
	status_label.add_theme_color_override("font_color", Color(0.75, 0.75, 0.8))
	status_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	status_label.visible = false
	vbox.add_child(status_label)

	var actions := HBoxContainer.new()
	actions.add_theme_constant_override("separation", 8)
	vbox.add_child(actions)
	apply_button = _button("Apply & Play Scene", "Saves this scene to the library and applies it to the scene you are playing.", _on_apply_pressed)
	actions.add_child(apply_button)
	actions.add_child(VSeparator.new())
	var start_label := Label.new()
	start_label.text = "Start room:"
	actions.add_child(start_label)
	start_option = OptionButton.new()
	start_option.tooltip_text = "First scene of the realm"
	start_option.custom_minimum_size = Vector2(180, 0)
	actions.add_child(start_option)
	play_from_start_button = _button("Play from start", "Saves this scene to the library and plays its realm from the first scene.", _on_play_from_start_pressed)
	actions.add_child(play_from_start_button)
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	actions.add_child(spacer)
	close_button = _button("Close", "", _on_close_pressed)
	actions.add_child(close_button)

	_upload_dialog = FileDialog.new()
	_upload_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	_upload_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_upload_dialog.filters = PackedStringArray(["*.json ; JSON level"])
	_upload_dialog.file_selected.connect(_on_upload_file_selected)
	add_child(_upload_dialog)
	_download_dialog = FileDialog.new()
	_download_dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
	_download_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_download_dialog.filters = PackedStringArray(["*.json ; JSON level"])
	_download_dialog.file_selected.connect(_on_download_file_selected)
	add_child(_download_dialog)
	_set_start_options({}, "")


func _build_left_pane() -> Control:
	var scroll := ScrollContainer.new()
	scroll.name = "LeftPane"
	scroll.custom_minimum_size = Vector2(400, 0)
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	var left := VBoxContainer.new()
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.add_theme_constant_override("separation", 6)
	scroll.add_child(left)

	left.add_child(_label("Level Name (alphanumeric + underscore, max 64 chars)"))
	level_name_edit = LineEdit.new()
	level_name_edit.max_length = LevelData.MAX_NAME_LENGTH
	level_name_edit.placeholder_text = "level_name"
	level_name_edit.text_changed.connect(_on_level_name_changed)
	left.add_child(level_name_edit)
	entrypoint_check = CheckBox.new()
	entrypoint_check.text = "Entrypoint (a realm's first scene)"
	entrypoint_check.toggled.connect(_on_entrypoint_toggled)
	left.add_child(entrypoint_check)

	var tools := HFlowContainer.new()
	tools.add_theme_constant_override("h_separation", 6)
	tools.add_theme_constant_override("v_separation", 6)
	load_current_button = _button("Load Current", "Load the level you are playing.", _on_load_current_pressed)
	load_template_button = _button("Load Template", "Start from the bundled template.", _on_load_template_pressed)
	upload_button = _button("Upload JSON", "Load a level file.", _on_upload_pressed)
	download_button = _button("Download JSON", "Save this level as a file.", _on_download_pressed)
	for b in [load_current_button, load_template_button, upload_button, download_button]:
		tools.add_child(b)
	left.add_child(tools)

	left.add_child(HSeparator.new())
	left.add_child(_label("Current level", true))
	summary_label = _label("No level loaded.")
	summary_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	summary_label.custom_minimum_size = Vector2(380, 0)
	left.add_child(summary_label)
	grid_label = Label.new()
	grid_label.name = "GridOverview"
	var mono := SystemFont.new()
	mono.font_names = PackedStringArray(["Consolas", "Courier New", "DejaVu Sans Mono", "monospace"])
	grid_label.add_theme_font_override("font", mono)
	grid_label.add_theme_font_size_override("font_size", 13)
	left.add_child(grid_label)

	left.add_child(HSeparator.new())
	left.add_child(_label("Library", true))
	var lib_row := HBoxContainer.new()
	library_list = ItemList.new()
	library_list.custom_minimum_size = Vector2(250, 120)
	library_list.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	library_list.item_selected.connect(func(_i: int) -> void: _refresh_version_list())
	lib_row.add_child(library_list)
	var lib_buttons := VBoxContainer.new()
	load_library_button = _button("Load", "Load the selected library level.", _on_load_library_pressed)
	delete_library_button = _button("Delete", "Delete the selected level and its history.", _on_delete_library_pressed)
	lib_buttons.add_child(load_library_button)
	lib_buttons.add_child(delete_library_button)
	lib_row.add_child(lib_buttons)
	left.add_child(lib_row)

	left.add_child(_label("Versions (newest first)"))
	version_list = ItemList.new()
	version_list.custom_minimum_size = Vector2(0, 110)
	version_list.select_mode = ItemList.SELECT_SINGLE
	left.add_child(version_list)
	restore_version_button = _button("Restore version", "Saves the selected version as a new current version and loads it here.", _on_restore_version_pressed)
	restore_version_button.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	left.add_child(restore_version_button)
	return scroll


func _button(text: String, tip: String, handler: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.tooltip_text = tip
	b.pressed.connect(handler)
	return b


func _label(text: String, heading := false) -> Label:
	var l := Label.new()
	l.text = text
	if heading:
		l.add_theme_font_size_override("font_size", 18)
	return l


# --- Open / close ---

## Opens the screen. With `reopen_level` (a library level, e.g. after "Play from start"),
## loads it from the library; otherwise loads the session's current level.
## `level_data`, when given, is opened as is (the Level Editor's level with unsaved edits).
func open(reopen_level: String = "", level_data: Dictionary = {}) -> void:
	_reopen_level = reopen_level.strip_edges()
	_clear_error()
	_set_busy(false)
	_pending = Pending.NONE
	move_to_front()
	show()
	_check_assistant_run()
	if not level_data.is_empty():
		set_level(level_data.duplicate(true))
		return
	_refresh_library_list(level_name_edit.text.strip_edges())
	if not _reopen_level.is_empty() and not LevelLibrary.get_level(_reopen_level).is_empty():
		_refresh_library_list(_reopen_level)
		call_deferred("_on_load_library_pressed")
		return
	call_deferred("_on_load_current_pressed")


func close() -> void:
	hide()
	if next_step_label:
		show_next_step("", false)
	_set_busy(false)
	_pending = Pending.NONE
	_pending_level = {}
	closed.emit()


func _on_close_pressed() -> void:
	if _busy:
		return
	close()


# --- The working level ---

## The level being edited, with the name and Entrypoint from the form, or {"_error": message}.
func current_level() -> Dictionary:
	if _level.is_empty():
		return {"_error": "Load a level first."}
	var data := _level.duplicate(true)
	var lvl_name := level_name_edit.text.strip_edges()
	if lvl_name.is_empty() or lvl_name.length() > LevelData.MAX_NAME_LENGTH or not LevelData.is_valid_name(lvl_name):
		return {"_error": "Level name must be 1-64 letters, numbers or underscores."}
	data["level_name"] = lvl_name
	data["Entrypoint"] = entrypoint_check.button_pressed
	return data


## A new run (new session, or joining one) clears the debug turns history; the assistant chat follows it.
func _check_assistant_run() -> void:
	if backend == null or not ("session_id" in backend):
		return
	var sid := str(backend.session_id)
	if _assistant_session_seen and sid != _assistant_session and assistant_panel:
		assistant_panel.reset()
		_assistant_realm = ""
	_assistant_session = sid
	_assistant_session_seen = true


## The realm of `name`: the sorted Entrypoint levels whose behavior-text links reach it (the level
## itself when it is an Entrypoint), from the library plus the working level. Unlinked levels are
## their own realm.
func realm_key(name: String, working: Dictionary) -> String:
	var levels := {}
	for n in LevelLibrary.list_level_names():
		levels[str(n)] = LevelLibrary.get_level(str(n))
	levels[name] = working
	if bool(working.get("Entrypoint", false)):
		return name
	var links := {}
	for src in levels.keys():
		var text := ""
		var beh = (levels[src] as Dictionary).get("Behaviors", {})
		if beh is Dictionary:
			for v in (beh as Dictionary).values():
				if v is String:
					text += v + "\n"
		var outs: Array = []
		for other in levels.keys():
			if other != src and _mentions_name(text, str(other)):
				outs.append(other)
		links[src] = outs
	var entries: Array = []
	for e in levels.keys():
		if not bool((levels[e] as Dictionary).get("Entrypoint", false)):
			continue
		var seen := {e: true}
		var queue: Array = [e]
		while not queue.is_empty():
			for nxt in links.get(queue.pop_front(), []):
				if not seen.has(nxt):
					seen[nxt] = true
					queue.append(nxt)
		if seen.has(name):
			entries.append(str(e))
	if entries.is_empty():
		return name
	entries.sort()
	return ",".join(entries)


static func _mentions_name(text: String, other: String) -> bool:
	if other.is_empty() or not text.contains(other):
		return false
	var re := RegEx.new()
	re.compile("(^|[^A-Za-z0-9_])" + other + "($|[^A-Za-z0-9_])")
	return re.search(text) != null


## Makes `data` the working level and refreshes everything that shows it.
func set_level(data: Dictionary) -> void:
	var previous := str(_level.get("level_name", ""))
	_level = LevelData.normalize_level_dict(data)
	var lvl_name := str(_level.get("level_name", ""))
	level_name_edit.text = lvl_name
	entrypoint_check.set_pressed_no_signal(bool(_level.get("Entrypoint", false)))
	_on_level_name_changed(lvl_name)
	# The assistant chat lasts like the debug turns history: for one run (checked in open()) and one realm.
	if assistant_panel and not lvl_name.is_empty():
		var realm := realm_key(lvl_name, _level)
		if lvl_name != previous and not _assistant_realm.is_empty() and realm != _assistant_realm:
			assistant_panel.reset()
		_assistant_realm = realm
	_refresh_summary()
	_refresh_library_list(lvl_name)
	_refresh_start_options()


func _refresh_summary() -> void:
	summary_label.text = level_summary(_level) if not _level.is_empty() else "No level loaded."
	grid_label.text = grid_overview(_level) if not _level.is_empty() else ""


func _on_level_name_changed(new_text: String) -> void:
	var t := new_text.strip_edges()
	title_label.text = TITLE + DASH + t if not t.is_empty() else TITLE


## A short read-only description of a level (everything but the grid picture). Pure, for tests.
static func level_summary(level: Dictionary) -> String:
	var lines: Array[String] = []
	var intro := str(level.get("InitialMessage", "")).strip_edges().replace("\n", " ")
	if intro.length() > 220:
		intro = intro.substr(0, 217) + "..."
	lines.append("Intro: " + (intro if not intro.is_empty() else "(none)"))
	var grid: Array = level.get("Grid", []) if level.get("Grid", []) is Array else []
	var cols := 0
	if not grid.is_empty() and grid[0] is Array:
		cols = (grid[0] as Array).size()
	lines.append("Grid: %d rows x %d cols" % [grid.size(), cols])
	var objects: Dictionary = level.get("Objects", {}) if level.get("Objects", {}) is Dictionary else {}
	var obj_parts: Array[String] = []
	for obj_name in objects.keys():
		var obj = objects[obj_name]
		var state := str(obj.get("state", "")).strip_edges() if obj is Dictionary else ""
		if state.length() > 40:
			state = state.substr(0, 37) + "..."
		obj_parts.append("%s (%s)" % [obj_name, state] if not state.is_empty() else str(obj_name))
	lines.append("Objects (%d): %s" % [objects.size(), _join_limited(obj_parts, 25)])
	var behaviors: Dictionary = level.get("Behaviors", {}) if level.get("Behaviors", {}) is Dictionary else {}
	var rule_names: Array[String] = []
	for key in behaviors.keys():
		rule_names.append(str(key))
	lines.append("Behaviors (%d): %s" % [behaviors.size(), _join_limited(rule_names, 30)])
	lines.append("Simulator: " + LevelData.scene_model_summary(level, "LLM"))
	lines.append("Arrival: " + LevelData.scene_model_summary(level, "TickArrival"))
	var speculate := LevelData.tick_speculate_choice(level)
	lines.append("Speculate: " + ("server default" if speculate.is_empty() else speculate))
	return "\n".join(lines)


static func _join_limited(parts: Array[String], limit: int) -> String:
	if parts.is_empty():
		return "(none)"
	var shown := parts.slice(0, limit)
	var text := ", ".join(shown)
	if parts.size() > limit:
		text += ", ... (+%d)" % (parts.size() - limit)
	return text


## A one-character-per-cell picture of the grid (the top object by z_index in each cell, "."
## for empty cells) with a legend. Pure, for tests.
static func grid_overview(level: Dictionary) -> String:
	var grid = level.get("Grid", [])
	if not grid is Array or (grid as Array).is_empty():
		return ""
	var objects: Dictionary = level.get("Objects", {}) if level.get("Objects", {}) is Dictionary else {}
	var codes: Dictionary = {}  # object name -> character
	var used: Dictionary = {".": true}
	var rows: Array[String] = []
	for row in grid:
		var line := ""
		if row is Array:
			for cell in row:
				var top := _top_object(str(cell), objects)
				if top.is_empty():
					line += "."
					continue
				if not codes.has(top):
					codes[top] = _pick_code(top, used)
					used[codes[top]] = true
				line += codes[top]
		rows.append(line)
	var legend: Array[String] = []
	for obj_name in codes.keys():
		legend.append("%s=%s" % [codes[obj_name], obj_name])
	return "\n".join(rows) + "\n" + "  ".join(legend)


static func _top_object(cell: String, objects: Dictionary) -> String:
	var best := ""
	var best_z := -INF
	for part in cell.split(";"):
		var n := part.strip_edges()
		if n.is_empty():
			continue
		var z := 0.0
		var obj = objects.get(n)
		if obj is Dictionary:
			z = float(obj.get("z_index", 0))
		if z >= best_z:
			best_z = z
			best = n
	return best


static func _pick_code(obj_name: String, used: Dictionary) -> String:
	var candidates: Array[String] = []
	for i in range(obj_name.length()):
		var c := obj_name[i]
		if c == "_":
			continue
		candidates.append(c.to_upper())
		candidates.append(c.to_lower())
	candidates.append_array(["#", "*", "+", "%", "&", "@", "$", "?", "!", "~"])
	for d in range(10):
		candidates.append(str(d))
	for c in candidates:
		if not used.has(c):
			return c
	return "?"


# --- Loading ---

func _on_load_current_pressed() -> void:
	if _busy:
		return
	if backend == null or not ("session_id" in backend) or str(backend.session_id).is_empty():
		_show_error("No active session. Start the game first.")
		return
	if not backend.has_method("fetch_level_snapshot"):
		_show_error("Backend does not support level snapshot.")
		return
	_pending = Pending.SNAPSHOT
	_remember_request(_on_load_current_pressed)
	_set_busy(true, "Loading current level...")
	backend.fetch_level_snapshot()


func _on_level_snapshot_received(data: Dictionary) -> void:
	if not visible or _pending != Pending.SNAPSHOT:
		return
	_pending = Pending.NONE
	_set_busy(false)
	_next_live_base = {}
	if str(data.get("base_id", "")) != "":
		_next_live_base = {"base_id": str(data["base_id"]), "edit_version": data.get("edit_version", null),
			"level_name": str(data.get("level_name", ""))}
	_begin_validation(LevelData.normalize_level_dict(data), Pending.LOAD)


func _on_load_template_pressed() -> void:
	if _busy:
		return
	var data := LevelData.load_template()
	if data.has("_error"):
		_show_error(str(data["_error"]))
		return
	_begin_validation(data, Pending.LOAD)


func _on_upload_pressed() -> void:
	if _busy:
		return
	if OS.has_feature("web"):
		_web_upload_cb = LevelData.web_upload(_on_web_upload_text)
	else:
		_upload_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
		_upload_dialog.popup_centered(Vector2i(800, 500))


func _on_web_upload_text(args: Array) -> void:
	if args.is_empty():
		return
	load_json_text(str(args[0]), str(args[1]) if args.size() > 1 else "")


func _on_upload_file_selected(path: String) -> void:
	var file := FileAccess.open(path, FileAccess.READ)
	if file == null:
		_show_error("Cannot read file: %s" % path)
		return
	load_json_text(file.get_as_text(), path.get_file())


func load_json_text(text: String, filename: String = "") -> void:
	var data := LevelData.level_from_json_text(text, filename)
	if data.has("_error"):
		_show_error(str(data["_error"]))
		return
	_begin_validation(data, Pending.LOAD)


func _on_download_pressed() -> void:
	if _busy:
		return
	var data := current_level()
	if data.has("_error"):
		_show_error(str(data["_error"]))
		return
	_begin_validation(data, Pending.DOWNLOAD)


func _trigger_download(data: Dictionary) -> void:
	var json_text := JSON.stringify(data, "\t")
	var file_name := LevelData.export_file_name(data)
	if OS.has_feature("web"):
		LevelData.web_download(file_name, json_text)
		return
	_download_data = data
	_download_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
	_download_dialog.current_file = file_name
	_download_dialog.popup_centered(Vector2i(800, 500))


func _on_download_file_selected(path: String) -> void:
	if _download_data.is_empty():
		return
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		_show_error("Cannot write file: %s" % path)
		return
	file.store_string(JSON.stringify(_download_data, "\t"))
	file.close()
	_download_data = {}


## Structural check here, then the server's content-safety check (same as the Level Editor).
func _begin_validation(data: Dictionary, action: Pending) -> void:
	var structural := LevelData.structural_validate(data)
	if not structural.get("ok", false):
		_show_error(str(structural.get("error", "Validation failed.")))
		return
	if backend == null or not backend.has_method("validate_level_behaviors"):
		_show_error("Backend does not support level validation.")
		return
	_clear_error()
	_pending = action
	_pending_level = data.duplicate(true)
	_remember_request(_begin_validation.bind(data.duplicate(true), action))
	_set_busy(true, "Checking content safety...")
	backend.validate_level_behaviors(data.get("Behaviors", {}))


func _on_level_validate_approved() -> void:
	if not visible or _pending not in [Pending.LOAD, Pending.DOWNLOAD]:
		return
	var action := _pending
	var data := _pending_level
	_pending = Pending.NONE
	_pending_level = {}
	_set_busy(false)
	if action == Pending.LOAD:
		_live_base = _next_live_base  # empty for a library, template or uploaded copy
		_next_live_base = {}
		set_level(data)
	else:
		_trigger_download(data)
	var long_warning := LevelData.long_rules_warning(data.get("Behaviors", {}))
	if long_warning != "" and status_label:
		status_label.text = long_warning
		status_label.visible = true


func _on_level_validate_rejected(detail: String) -> void:
	if not visible or _pending not in [Pending.LOAD, Pending.DOWNLOAD]:
		return
	_pending = Pending.NONE
	_pending_level = {}
	_set_busy(false)
	_show_error("Rejected: %s" % detail)


func _on_backend_error(message: String) -> void:
	if not visible:
		return
	push_warning("[smart assistant] request failed: %s" % message)
	var was_waiting := _busy
	_pending = Pending.NONE
	_pending_level = {}
	_set_busy(false)
	if was_waiting:
		_show_error_with_retry(message)
	else:
		_show_error(message)


# --- Library and versions ---

func _refresh_library_list(select_name: String = "") -> void:
	library_list.clear()
	for lib_name in LevelLibrary.list_level_names():
		library_list.add_item(lib_name)
		if lib_name == select_name:
			library_list.select(library_list.item_count - 1)
	_refresh_version_list()


func selected_library_name() -> String:
	var selected: PackedInt32Array = library_list.get_selected_items()
	return library_list.get_item_text(selected[0]) if not selected.is_empty() else ""


func _refresh_version_list() -> void:
	version_list.clear()
	var lib_name := selected_library_name()
	if lib_name.is_empty():
		return
	var bias := int(Time.get_time_zone_from_system().get("bias", 0))
	for info in LevelLibrary.list_versions(lib_name):
		version_list.add_item(Versions.label(info, bias))
		version_list.set_item_metadata(version_list.item_count - 1, int(info.get("version", 0)))


func _on_load_library_pressed() -> void:
	if _busy:
		return
	var lib_name := selected_library_name()
	if lib_name.is_empty():
		_show_error("Select a level from the library first.")
		return
	var data := LevelLibrary.get_level(lib_name)
	if data.is_empty():
		_show_error("Library level '%s' not found." % lib_name)
		return
	data["level_name"] = lib_name
	_begin_validation(LevelData.normalize_level_dict(data), Pending.LOAD)


func _on_delete_library_pressed() -> void:
	if _busy:
		return
	var lib_name := selected_library_name()
	if lib_name.is_empty():
		_show_error("Select a level from the library first.")
		return
	if not LevelLibrary.delete_level(lib_name):
		_show_error("Failed to delete '%s' from library." % lib_name)
		return
	_refresh_library_list()
	_clear_error()


func _on_restore_version_pressed() -> void:
	if _busy:
		return
	var lib_name := selected_library_name()
	var selected: PackedInt32Array = version_list.get_selected_items()
	if lib_name.is_empty() or selected.is_empty():
		_show_error("Select a level and one of its versions first.")
		return
	var version := int(version_list.get_item_metadata(selected[0]))
	if not LevelLibrary.restore_version(lib_name, version):
		_show_error("Could not restore version %d of '%s'." % [version, lib_name])
		return
	_refresh_library_list(lib_name)
	var data := LevelLibrary.get_level(lib_name)
	data["level_name"] = lib_name
	_begin_validation(LevelData.normalize_level_dict(data), Pending.LOAD)


# --- Assistant Accept / Undo ---

## Called by the panel on Accept (and Undo after Accept): check the level, save it as a new
## library version and make it the working level. `before` is the level the request was made
## from; if the level changed since, refuse. Returns "" or an error message.
func _accept_assistant_level(level: Dictionary, summary: String, before: Dictionary) -> String:
	if _busy:
		return "Busy. Try again in a moment."
	var current := current_level()
	if current.has("_error"):
		return str(current["_error"])
	if not before.is_empty() and not Versions.same_level(current, before):
		return "The level changed since you asked. Ask again so the change fits your latest edits."
	var data := LevelData.normalize_level_dict(level)
	var lvl_name := str(current.get("level_name", ""))
	data["level_name"] = lvl_name
	var structural := LevelData.structural_validate(data)
	if not structural.get("ok", false):
		return "The change does not pass the level checks: %s" % str(structural.get("error", ""))
	if not LevelLibrary.save_level(lvl_name, data, summary if not summary.is_empty() else "assistant change"):
		return "Failed to save the level to the library."
	set_level(data)
	_clear_error()
	return ""


## Accept (or Undo) of a reply that also changes other dungeon levels: check every level first,
## then save them all to the library, the open level last. Each item is {level_name, level,
## before, summary, new} or, on Undo of a new level, {level_name, delete: true}.
## `current_change` is the open level's new content, or {} when the reply does not change it.
func _accept_assistant_levels(changes: Array, current_change: Dictionary, summary: String, before: Dictionary) -> String:
	if _busy:
		return "Busy. Try again in a moment."
	var form := current_level()
	if form.has("_error"):
		return str(form["_error"])
	if not before.is_empty() and not Versions.same_level(form, before):
		return "The level changed since you asked. Ask again so the change fits your latest edits."
	var to_save: Array = []
	for c in changes:
		var lvl_name := str(c.get("level_name", ""))
		var saved := LevelLibrary.get_level(lvl_name)
		if c.get("delete", false):
			to_save.append({"level_name": lvl_name, "delete": true})
			continue
		if c.get("new", false) and not saved.is_empty():
			return "A level named '%s' is already in your library. Ask again for another name." % lvl_name
		var base = c.get("before", {})
		if not c.get("new", false) and not saved.is_empty() and base is Dictionary and not (base as Dictionary).is_empty() and not Versions.same_level(saved, base):
			return "Level '%s' changed since you asked. Ask again so the change fits it." % lvl_name
		var data := LevelData.normalize_level_dict(c.get("level", {}))
		data["level_name"] = lvl_name
		if c.get("new", false):
			data["Entrypoint"] = false  # only the designer marks entry levels
		var check := LevelData.structural_validate(data)
		if not check.get("ok", false):
			return "Level '%s' does not pass the level checks: %s" % [lvl_name, str(check.get("error", ""))]
		to_save.append({"level_name": lvl_name, "level": data, "summary": str(c.get("summary", ""))})
	var current_data := {}
	if not current_change.is_empty():
		current_data = LevelData.normalize_level_dict(current_change)
		current_data["level_name"] = str(form.get("level_name", ""))
		var check := LevelData.structural_validate(current_data)
		if not check.get("ok", false):
			return "The change does not pass the level checks: %s" % str(check.get("error", ""))
	for item in to_save:
		if item.get("delete", false):
			LevelLibrary.delete_level(item["level_name"])
		elif not LevelLibrary.save_level(item["level_name"], item["level"], item["summary"] if not str(item["summary"]).is_empty() else summary):
			return "Failed to save '%s' to the library." % item["level_name"]
	if not current_data.is_empty():
		if not LevelLibrary.save_level(str(current_data["level_name"]), current_data, summary if not summary.is_empty() else "assistant change"):
			return "Failed to save the level to the library."
		set_level(current_data)
	else:
		_refresh_library_list(str(form.get("level_name", "")))
		_refresh_start_options()
	_clear_error()
	return ""


## A dungeon has one entry level: refuse the tick when another level of it is already the entry.
func _on_entrypoint_toggled(on: bool) -> void:
	if not on:
		return
	var msg := LevelData.entry_conflict(level_name_edit.text.strip_edges(), _start_result)
	if not msg.is_empty():
		entrypoint_check.set_pressed_no_signal(false)
		_show_error(msg)


# --- Apply & Play / Play from start ---

func _checked_level_for_play() -> Dictionary:
	if assistant_panel and not assistant_panel.pending.is_empty():
		_show_error("The assistant's change is not applied yet. Press Accept change (or Undo) in the chat first.")
		return {}
	var data := current_level()
	if data.has("_error"):
		_show_error(str(data["_error"]))
		return {}
	var structural := LevelData.structural_validate(data)
	if not structural.get("ok", false):
		_show_error(str(structural.get("error", "Validation failed.")))
		return {}
	return data


func _on_apply_pressed() -> void:
	if _busy:
		return
	var data := _checked_level_for_play()
	if data.is_empty():
		return
	var lvl_name := str(data["level_name"])
	if not LevelLibrary.save_level(lvl_name, data):
		_show_error("Failed to save scene to local library.")
		return
	_level = data.duplicate(true)
	_refresh_library_list(lvl_name)
	var missing := LevelData.missing_transition_targets(data, LevelLibrary.list_level_names())
	if backend == null or not backend.has_method("apply_level"):
		level_saved.emit(data)
		close()
		return
	_pending = Pending.APPLY
	_pending_level = data
	var to_apply := live_apply_payload(data, _live_base)
	# Retry only re-sends the apply: the library version is already saved.
	_remember_request(func() -> void:
		_pending = Pending.APPLY
		_pending_level = data
		_set_busy(true, "Applying level to the room (validating behaviors + moderation)...")
		backend.apply_level(to_apply))
	var note := "Applying level to the room (validating behaviors + moderation)..."
	if not missing.is_empty():
		note += " Warning: exit targets not in library: %s" % ", ".join(missing)
	_set_busy(true, note)
	backend.apply_level(to_apply)


## The apply body: a live edit (merged into the room) when the level came from the room being
## played and keeps its name; otherwise the level as is (it replaces the room). Pure, for tests.
static func live_apply_payload(data: Dictionary, live_base: Dictionary) -> Dictionary:
	if live_base.is_empty() or str(data.get("level_name", "")).strip_edges() != str(live_base.get("level_name", "")):
		return data
	var out := data.duplicate(true)
	out["mode"] = "live"
	out["base_id"] = str(live_base.get("base_id", ""))
	if live_base.get("edit_version", null) != null:
		out["edit_version"] = int(live_base["edit_version"])
	return out


func _on_level_applied() -> void:
	if not visible or _pending != Pending.APPLY:
		return
	var data := _pending_level
	_pending = Pending.NONE
	_pending_level = {}
	_set_busy(false)
	var result = backend.get("last_apply_result") if backend != null and "last_apply_result" in backend else {}
	if result is Dictionary and str(result.get("mode", "")) == "live":
		data["live_result"] = result  # the room keeps running; main applies the returned state
		_live_base = {}  # used up: the next apply needs a fresh Load Current
	level_saved.emit(data)
	close()


func _on_level_apply_rejected(detail: String) -> void:
	if not visible or _pending != Pending.APPLY:
		return
	_pending = Pending.NONE
	_pending_level = {}
	_set_busy(false)
	_show_error(LevelData.apply_rejection_message(detail))


func _set_start_options(result: Dictionary, for_level: String) -> void:
	var previous := ""
	if start_option.item_count > 0 and start_option.selected >= 0 and str(start_option.get_meta("level", "")) == for_level:
		previous = start_option.get_item_text(start_option.selected)
	var opts := LevelData.start_options(result, LevelLibrary.list_entrypoints(), LevelLibrary.get_last_entrypoint())
	start_option.clear()
	start_option.set_meta("level", for_level)
	for n in opts["names"]:
		start_option.add_item(n)
	var idx: int = opts["selected"]
	if not previous.is_empty() and not result.get("ok", false):
		idx = (opts["names"] as Array).find(previous)
	if idx >= 0:
		start_option.select(idx)


func _refresh_start_options() -> void:
	var lvl_name := level_name_edit.text.strip_edges()
	_set_start_options({}, lvl_name)
	if lvl_name.is_empty() or backend == null or not backend.has_method("resolve_play_from_start"):
		return
	backend.resolve_play_from_start(lvl_name, LevelLibrary.get_last_entrypoint())


func _on_play_from_start_resolved(result: Dictionary) -> void:
	if not visible:
		return
	var lvl_name := level_name_edit.text.strip_edges()
	if str(result.get("level", "")) != lvl_name:
		return  # an answer for a level that is no longer open
	_start_result = result
	_set_start_options(result, lvl_name)
	var warning := str(result.get("warning", ""))
	start_option.tooltip_text = warning
	if not warning.is_empty() and not _busy and status_label:
		status_label.text = warning


func _on_play_from_start_pressed() -> void:
	if _busy:
		return
	var data := _checked_level_for_play()
	if data.is_empty():
		return
	if start_option.item_count == 0 or start_option.selected < 0:
		_show_error("No entrypoint scene to start from. Mark a first scene as Entrypoint and save it.")
		return
	var lvl_name := str(data["level_name"])
	# Unchanged levels add no version (see LevelLibrary.save_level).
	if not LevelLibrary.save_level(lvl_name, data, "saved before play from start"):
		_show_error("Failed to save scene to local library.")
		return
	_level = data.duplicate(true)
	var entrypoint := start_option.get_item_text(start_option.selected)
	LevelLibrary.set_last_entrypoint(entrypoint)
	close()
	play_from_start_requested.emit(entrypoint, lvl_name)


# --- Status ---

func _set_busy(value: bool, status_text: String = "") -> void:
	_busy = value
	if value:
		_start_busy_watchdog()
	else:
		_busy_gen += 1
	for b in [load_current_button, load_template_button, upload_button, download_button,
			load_library_button, delete_library_button, restore_version_button, apply_button,
			play_from_start_button, close_button]:
		if b:
			b.disabled = value
	if status_label:
		status_label.text = status_text
		status_label.visible = not status_text.is_empty()


func is_busy() -> bool:
	return _busy


func _show_error(message: String) -> void:
	error_label.text = message
	error_label.visible = not message.is_empty()
	if _retry_button and message.is_empty():
		_retry_button.visible = false


func _clear_error() -> void:
	_show_error("")

# --- Next step after the assistant changes the level ---

func _on_assistant_change_accepted(summary: String) -> void:
	show_next_step("Saved \"%s\" to your library. Next: press Apply & Play Scene to see it in the scene you are playing, or Play from start to replay the realm." % summary)


func _on_proposal_pending_changed(is_pending: bool) -> void:
	if is_pending:
		show_next_step("The assistant proposed a change. Review it in the chat, then press Accept change (or Undo).", false)
	else:
		_clear_error()


## Shows the green "what to do next" line; with `highlight_apply`, Apply & Play Room glows.
func show_next_step(text: String, highlight_apply := true) -> void:
	next_step_label.text = text
	next_step_label.visible = not text.is_empty()
	if _apply_pulse:
		_apply_pulse.kill()
		_apply_pulse = null
	apply_button.modulate = Color.WHITE
	if highlight_apply and is_inside_tree():
		apply_button.add_theme_color_override("font_color", Color(0.55, 1.0, 0.6))
		_apply_pulse = create_tween().set_loops(6)
		_apply_pulse.tween_property(apply_button, "modulate", Color(1.4, 1.4, 0.8), 0.5)
		_apply_pulse.tween_property(apply_button, "modulate", Color.WHITE, 0.5)
	else:
		apply_button.remove_theme_color_override("font_color")


# --- Recovering from server errors: Retry and a watchdog (never stuck busy) ---

## Gives up on a request that got neither an answer nor an error after this long.
const BUSY_WATCHDOG_SEC := 330.0
var _retry_action: Callable
var _retry_button: Button
var _busy_gen := 0


func _ensure_retry_button() -> void:
	if _retry_button != null or error_label == null or error_label.get_parent() == null:
		return
	_retry_button = Button.new()
	_retry_button.name = "RetryButton"
	_retry_button.text = "Retry"
	_retry_button.tooltip_text = "Try the last request again. Your edits are kept."
	_retry_button.visible = false
	_retry_button.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	_retry_button.pressed.connect(_on_retry_pressed)
	error_label.get_parent().add_child(_retry_button)
	error_label.get_parent().move_child(_retry_button, error_label.get_index() + 1)


## Remember what to run again if the request that starts now fails.
func _remember_request(action: Callable) -> void:
	_retry_action = action


func _show_error_with_retry(message: String) -> void:
	_show_error(message + " Your edits are kept." if _retry_action.is_valid() else message)
	_ensure_retry_button()
	if _retry_button:
		_retry_button.visible = _retry_action.is_valid()


func _on_retry_pressed() -> void:
	if _retry_button:
		_retry_button.visible = false
	var action := _retry_action  # kept, so a second failure can be retried too
	_clear_error()
	if action.is_valid():
		action.call()


func _start_busy_watchdog() -> void:
	_busy_gen += 1
	var gen := _busy_gen
	if not is_inside_tree():
		return
	get_tree().create_timer(BUSY_WATCHDOG_SEC).timeout.connect(func() -> void:
		if gen == _busy_gen and _watchdog_busy():
			push_warning("[editor] no answer from the server after %ds" % int(BUSY_WATCHDOG_SEC))
			_on_backend_error("No answer from the server."))


func _watchdog_busy() -> bool:
	return _busy
