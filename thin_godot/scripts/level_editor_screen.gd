extends Control

const LanczosSprites := preload("res://scripts/lanczos_sprites.gd")

## Full-screen level editor — grid, objects, behaviors, initial message.
## "Save" applies the full level via the /level/apply endpoint (which always performs
## structural + behaviors validation + moderation). Client only does cheap structural checks
## for SAVE. Level names and object names are restricted to alphanumeric + underscore, max 64.
## Local draft is still written for convenience.

signal closed
signal level_saved(data: Dictionary)
## "Play from start": run the dungeon from `entrypoint` with the library's latest levels;
## the editor should reopen `level_name` afterwards.
signal play_from_start_requested(entrypoint: String, level_name: String)

enum PendingAction { NONE, SAVE, DOWNLOAD, LOAD }

const LevelData := preload("res://scripts/level_data.gd")
const TEMPLATE_PATH := LevelData.TEMPLATE_PATH
const Versions := preload("res://scripts/level_versions.gd")
const Bundle := preload("res://scripts/level_bundle.gd")
const LevelObjects := preload("res://scripts/level_objects.gd")

@onready var title_label: Label = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/TitleLabel
@onready var level_name_edit: LineEdit = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/LevelNameEdit
@onready var entrypoint_check: CheckBox = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/EntrypointCheck
@onready var library_list: ItemList = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/LibrarySection/LibraryList
@onready var load_library_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/LibrarySection/LibraryButtons/LoadLibraryButton
@onready var delete_library_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/LibrarySection/LibraryButtons/DeleteLibraryButton
@onready var initial_message_edit: TextEdit = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/MessagesSection/InitialMessageEdit
@onready var player_instructions_edit: TextEdit = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/MessagesSection/PlayerInstructionsEdit
@onready var sprite_style_edit: TextEdit = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/MessagesSection/SpriteStyleEdit
@onready var grid_container: GridContainer = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/GridSection/GridCells
@onready var objects_container: VBoxContainer = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/ObjectsSection/ObjectsContainer
@onready var behaviors_container: VBoxContainer = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/BehaviorsSection/BehaviorsContainer
@onready var error_label: Label = $Panel/Margin/VBox/ErrorLabel
@onready var status_label: Label = $Panel/Margin/VBox/StatusLabel
@onready var save_button: Button = $Panel/Margin/VBox/ButtonRow/SaveButton
@onready var cancel_button: Button = $Panel/Margin/VBox/ButtonRow/CancelButton
@onready var load_current_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/Toolbar/LoadCurrentButton
@onready var load_template_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/Toolbar/LoadTemplateButton
@onready var upload_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/Toolbar/UploadButton
@onready var download_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox/Toolbar/DownloadButton
@onready var add_object_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/ObjectsSection/AddObjectButton
@onready var add_rule_button: Button = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox/BehaviorsSection/AddRuleButton
@onready var _upload_dialog: FileDialog = $UploadDialog
@onready var _download_dialog: FileDialog = $DownloadDialog

var _backend
var _is_busy := false
var _grid_rows := 0
var _grid_cols := 0
var _pending_action := PendingAction.NONE
var _pending_level_data: Dictionary = {}
var _level_name: String = ""
## Set when the scene came from Load Current: {"base_id", "edit_version", "level_name"}. Saving it
## then updates the room being played live instead of replacing it (see python core/api/live_edit.py).
var _live_base: Dictionary = {}
var _pending_live_base: Dictionary = {}
## The scene as Load Current returned it: the other part of a partial live save comes from here.
var _live_base_level: Dictionary = {}
const LIVE_NOTE := "This is the room you are playing: saving updates it live, without restarting it."
const REPLACE_NOTE := "Saving applies this scene as a fresh room (it restarts the room you are playing). Use Load Current to edit the room live."
## Top-level keys this screen does not edit (glossary, contracts, anything else on the file).
var _untouched: Dictionary = {}
## Rule names as loaded, so a contract map can follow a rename without touching the glossary.
var _original_rule_names: Array = []

var _web_upload_cb: JavaScriptObject

## Scene-tab model overrides, built in code under the message fields.
var llm_preset: OptionButton
var llm_custom: VBoxContainer
var llm_provider: OptionButton
var llm_model: LineEdit
var llm_effort: OptionButton
var arrival_preset: OptionButton
var arrival_custom: VBoxContainer
var arrival_provider: OptionButton
var arrival_model: LineEdit
var arrival_effort: OptionButton
var arrival_thinking: OptionButton
var tick_speculate: OptionButton
## Caps the Scenes tab does not edit; kept so a save does not drop a scene's output limit.
var _llm_max_completion_tokens = null
var _arrival_max_completion_tokens = null

# Version history UI, built in code under the library section (no scene changes).
var _version_list: ItemList
var _restore_version_button: Button

# "Play from start" controls, built in code on the toolbar.
var _start_option: OptionButton
var _start_result: Dictionary = {}  # the last play-from-start answer (its dungeon's entry levels)
var save_grid_button: Button
var save_behaviors_button: Button
var _play_from_start_button: Button
var _reopen_level := ""

# Multi-level import (.json files and/or dungeon .zip) and dungeon download, built in code.
var _import_button: Button
var _download_dungeon_button: Button
var _import_dialog: FileDialog
var _dungeon_dialog: FileDialog
var _conflict_dialog: ConfirmationDialog
var _web_pick_cb: JavaScriptObject
var _pending_import_levels: Array = []
var _pending_import_errors: Array = []
var _pending_import_choices: Dictionary = {}  # level name -> OptionButton (0 overwrite, 1 skip)
var _pending_zip_bytes := PackedByteArray()

# Tabs (Levels, Grid, Objects, Behaviors), built in code from the scene's sections.
enum Tab { GRID, OBJECTS, BEHAVIORS, LEVELS }
const TAB_TITLES := ["Grid", "Objects", "Behaviors", "Scenes"]
## One line at the top of every tab.
const PLAIN_WORDS_BANNER := "Describe anything in plain words. The game will try to make it real."
const TAB_HELP := {
	Tab.LEVELS: [
		"This scene: give it a name, tick Entrypoint if it is the first scene of a realm, and write what the player reads on arrival.",
		"Simulator and arrival models: leave Server default, or pick Cerebras inkling-2-small at low or medium effort. Custom opens the other providers.",
		"Tick speculation: leave Server default, or turn computing the next tick during the reaction window On or Off for this scene.",
		"Load Current takes the scene you are playing; Load Template starts from the standard rules.",
		"Save (bottom) stores the scene in your library and applies it to the scene you are playing.",
		"Your library (further down) keeps every saved scene with its last 30 versions. Import or download whole realms there.",
	],
	Tab.GRID: [
		"The scene is drawn like the game. Click a tile to see what is on it and remove things.",
		"Drag an object from the palette onto a tile to add it. Or click an object in the palette, then click tiles.",
		"Click the selected object again, empty palette space, or press Esc to stop placing; then clicking a tile only shows what is on it.",
		"The palette lists objects with 'On the map' ticked. Create or edit objects in the Objects tab.",
		"The grid size is fixed per scene. 'Edit as text' shows each tile as names separated by ';' (e.g. Floor;Chest).",
	],
	Tab.OBJECTS: [
		"Objects are shared definitions: every tile that uses a name uses the same object, so editing it changes every tile.",
		"Want one tile to differ (one cracked floor tile)? Add a new object such as Floor_cracked and put it on that tile.",
		"Objects that are not on the map (Inventory, counters, flags) have 'On the map' unticked.",
		"State and Looks (sprite_description) take free text: write whatever you want (\"locked, opens with the brass key\", \"a moss-covered stone frog\") and the engine will try to follow it.",
	],
	Tab.BEHAVIORS: [
		"Behaviors are the rules the narrator follows every turn, written in plain English.",
		"Keep each rule short and concrete: who can do what, how hard it is, and what changes.",
		"The template's standard rules (ActionValidity, Movement, SplitObjects...) are a good base. New rules appear at the top.",
	],
}
var tabs: TabContainer
## Cards for objects with in_grid off (Inventory, counters); on-map cards stay in objects_container.
var offmap_container: VBoxContainer
## 64 px sprites known for this level's objects (name -> Image), for the Grid tab.
var sprite_thumbs: Dictionary = {}
signal sprite_thumbs_changed
## The designer asked for the Smart Assistant from the Grid tab; `level` is the level as edited now.
signal smart_assistant_requested(level: Dictionary)
var _tab_pages: Array[VBoxContainer] = []
const EditorGridView := preload("res://scripts/editor_grid_view.gd")
const EditorPaletteItem := preload("res://scripts/editor_palette_item.gd")
## Grid tab: the drawn room, the focused tile's contents, and the object palette.
var grid_view: Control
var palette_container: HFlowContainer
var tile_inspector: VBoxContainer
var focused_cell := Vector2i(-1, -1)
## Palette object chosen for click-to-place ("" = none).
var palette_brush := ""
## Shown after the editor reopens the saved design of the level being tested.
const REOPEN_NOTE := "Showing your saved design of %s. Changes from playing (moved objects, new states) are not in it; use Load Current in the Scenes tab to see the live game."
var _load_note := ""
var _placing_label: Label
var _grid_text_toggle: CheckButton
var _grid_template_button: Button
var _grid_refresh_queued := false
var _thumb_textures: Dictionary = {}
## Grid tools (built in code, same set as the native client): what a tile click does, the rect
## drag anchor, and undo/redo of grid edits.
const GridTools := preload("res://scripts/grid_tools.gd")
enum GridTool { INSPECT, BRUSH, REPLACE, RECT, FILL, PICK }
const GRID_TOOL_INFO := [
	["Inspect", "Click a tile to inspect or edit its layers"],
	["Brush", "Click or drag to add selected object to tiles"],
	["Replace", "Replace entire cell content with selected object"],
	["Rect", "Drag across a rectangle to add selected object (hold Shift to replace tile contents)"],
	["Fill", "Flood-fill contiguous matching tiles"],
	["Pick", "Pick top layer from a tile (or Alt+Click anytime)"],
]
const REMOVE_OPTION := "(remove)"
var grid_tool: int = GridTool.BRUSH
var _stroke_recorded := false
var grid_history := GridTools.History.new()
var _rect_anchor := Vector2i(-1, -1)
var _tool_buttons: Array[Button] = []
var _undo_button: Button
var _redo_button: Button
var _rows_spin: SpinBox
var _cols_spin: SpinBox
var _replace_from: OptionButton
var _replace_to: OptionButton


func _ready() -> void:
	_backend = BackendClient
	hide()
	visible = false

	save_button.pressed.connect(_on_save_pressed)
	_build_partial_save_buttons()
	cancel_button.pressed.connect(_on_cancel_pressed)
	load_current_button.pressed.connect(_on_load_current_pressed)
	load_template_button.pressed.connect(_on_load_template_pressed)
	upload_button.pressed.connect(_on_upload_pressed)
	download_button.pressed.connect(_on_download_pressed)
	add_object_button.pressed.connect(_on_add_object_pressed)
	add_rule_button.pressed.connect(_on_add_rule_pressed)
	_upload_dialog.file_selected.connect(_on_upload_file_selected)
	_download_dialog.file_selected.connect(_on_download_file_selected)

	level_name_edit.text_changed.connect(_on_level_name_changed)
	entrypoint_check.toggled.connect(_on_entrypoint_toggled)
	load_library_button.pressed.connect(_on_load_library_pressed)
	delete_library_button.pressed.connect(_on_delete_library_pressed)
	library_list.item_selected.connect(_on_library_item_selected)
	_build_version_ui()
	_build_play_from_start_ui()
	_build_bundle_ui()
	_build_objects_ui()
	_build_tabs()
	_build_grid_ui()

	if _backend:
		if _backend.has_signal("play_from_start_resolved"):
			_backend.play_from_start_resolved.connect(_on_play_from_start_resolved)
		if _backend.has_signal("level_snapshot_received"):
			_backend.level_snapshot_received.connect(_on_level_snapshot_received)
		if _backend.has_signal("level_validate_approved"):
			_backend.level_validate_approved.connect(_on_level_validate_approved)
		if _backend.has_signal("level_validate_rejected"):
			_backend.level_validate_rejected.connect(_on_level_validate_rejected)
		if _backend.has_signal("error_occurred"):
			_backend.error_occurred.connect(_on_backend_error)
		if _backend.has_signal("sprite_preview_received"):
			_backend.sprite_preview_received.connect(_on_sprite_preview_received)
			_backend.sprite_preview_failed.connect(_on_sprite_preview_failed)
			_backend.cached_sprites_received.connect(_on_cached_sprites_received)
		if _backend.has_signal("level_applied"):
			if not _backend.level_applied.is_connected(_on_level_applied):
				_backend.level_applied.connect(_on_level_applied)
		if _backend.has_signal("level_apply_rejected"):
			if not _backend.level_apply_rejected.is_connected(_on_level_apply_rejected):
				_backend.level_apply_rejected.connect(_on_level_apply_rejected)


## Opens the editor. With `reopen_level` (a library level name, e.g. after "Play from start"),
## loads that level from the library instead of the session's current level.
func open(reopen_level: String = "") -> void:
	_reopen_level = reopen_level.strip_edges()
	_clear_error()
	_set_busy(false)
	_level_name = ""
	_live_base = {}
	_pending_live_base = {}
	_live_base_level = {}
	title_label.text = "Scene Editor"
	_clear_all_sections()
	move_to_front()
	show()
	visible = true
	if tabs:
		tabs.current_tab = Tab.GRID
	_refresh_library_list()

	_load_note = ""
	if not _reopen_level.is_empty() and not LevelLibrary.get_level(_reopen_level).is_empty():
		_refresh_library_list(_reopen_level)
		# By design this reopens the saved design, not what changed while playing.
		_load_note = REOPEN_NOTE % _reopen_level
		call_deferred("_on_load_library_pressed")
		return
	# Nothing to reopen: load the room being played (same as Load Current), waiting briefly for the
	# session if the game is still starting.
	_auto_load_current.call_deferred(10)


func _auto_load_current(tries_left: int) -> void:
	if not visible or not _level_name.is_empty() or _grid_rows > 0:
		return
	if _backend and "session_id" in _backend and str(_backend.session_id).is_empty() and tries_left > 0:
		get_tree().create_timer(1.0).timeout.connect(func() -> void: _auto_load_current(tries_left - 1))
		return
	_on_load_current_pressed()


func close() -> void:
	hide()
	visible = false
	_set_busy(false)
	_pending_action = PendingAction.NONE
	_pending_level_data = {}
	closed.emit()


func _clear_all_sections() -> void:
	_level_name = ""
	level_name_edit.text = ""
	title_label.text = "Scene Editor"
	initial_message_edit.text = ""
	player_instructions_edit.text = ""
	sprite_style_edit.text = ""
	entrypoint_check.set_pressed_no_signal(false)
	_reset_scene_models()
	_untouched = {}
	_original_rule_names = []
	_clear_grid()
	_clear_objects()
	DictEditorRows.clear_container(behaviors_container)


func _on_load_current_pressed() -> void:
	if _is_busy:
		return
	_load_note = ""
	if _backend == null or _backend.session_id.is_empty():
		_show_error("No active session. Start the game first.")
		return
	_remember_request(_on_load_current_pressed)
	_set_busy(true, "Loading current level...")
	if _backend.has_method("fetch_level_snapshot"):
		_backend.fetch_level_snapshot()
	else:
		_show_error("Backend does not support scene snapshot.")
		_set_busy(false)


func _on_level_snapshot_received(data: Dictionary) -> void:
	if not visible:
		return
	_level_name = str(data.get("level_name", ""))
	level_name_edit.text = _level_name
	if _level_name != "":
		title_label.text = "Scene Editor — %s" % _level_name
	else:
		title_label.text = "Scene Editor"
	var level_data := _normalize_level_dict(data)
	var live_base := {}
	if str(data.get("base_id", "")) != "":
		live_base = {"base_id": str(data.get("base_id", "")), "edit_version": data.get("edit_version", null), "level_name": _level_name}
	_begin_validation(level_data, PendingAction.LOAD, live_base)


func _on_load_template_pressed() -> void:
	if _is_busy:
		return
	if not FileAccess.file_exists(TEMPLATE_PATH):
		_show_error("Template file missing: %s" % TEMPLATE_PATH)
		return
	var file := FileAccess.open(TEMPLATE_PATH, FileAccess.READ)
	if file == null:
		_show_error("Cannot read template file.")
		return
	var parsed = JSON.parse_string(file.get_as_text())
	file.close()
	if not parsed is Dictionary:
		_show_error("Template JSON is invalid.")
		return
	_level_name = "level_template"
	level_name_edit.text = _level_name
	title_label.text = "Scene Editor — Template"
	var normalized := _normalize_level_dict(parsed)
	normalized["level_name"] = _level_name
	_begin_validation(normalized, PendingAction.LOAD)


func _on_upload_pressed() -> void:
	if _is_busy:
		return
	if OS.has_feature("web"):
		_trigger_web_upload()
	else:
		_upload_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
		_upload_dialog.popup_centered()


func _on_upload_file_selected(path: String) -> void:
	var file := FileAccess.open(path, FileAccess.READ)
	if file == null:
		_show_error("Cannot read file: %s" % path)
		return
	_load_from_json_text(file.get_as_text(), path.get_file())


func _trigger_web_upload() -> void:
	_web_upload_cb = LevelData.web_upload(_on_web_upload_text)


func _on_web_upload_text(args: Array) -> void:
	if args.is_empty():
		return
	var filename := ""
	if args.size() > 1:
		filename = str(args[1])
	_load_from_json_text(str(args[0]), filename)


func _filename_stem(filename: String) -> String:
	return LevelData.filename_stem(filename)


func _level_name_for_upload(parsed: Dictionary, filename: String) -> String:
	return LevelData.level_name_for_upload(parsed, filename)


func _load_from_json_text(text: String, filename: String = "") -> void:
	var parsed = JSON.parse_string(text)
	if not parsed is Dictionary:
		_show_error("Uploaded file is not valid JSON.")
		return
	_level_name = _level_name_for_upload(parsed, filename)
	level_name_edit.text = _level_name
	title_label.text = "Scene Editor — %s" % _level_name
	var normalized := _normalize_level_dict(parsed)
	normalized["level_name"] = _level_name
	_begin_validation(normalized, PendingAction.LOAD)


func _on_download_pressed() -> void:
	if _is_busy:
		return
	var assembled := _assemble_level_dict()
	if assembled.has("_error"):
		return
	_begin_validation(assembled, PendingAction.DOWNLOAD)


## Two more save buttons next to Save (built in code, so LevelEditorScreen.tscn is unchanged).
func _build_partial_save_buttons() -> void:
	save_button.text = "Save grid and behaviors"
	save_button.tooltip_text = "Save the whole scene as a new library version and apply it to the scene."
	save_grid_button = Button.new()
	save_grid_button.name = "SaveGridButton"
	save_grid_button.text = "Save grid only"
	save_grid_button.tooltip_text = "Save the grid, objects and arrival text; keep the behaviors of the latest saved version."
	save_grid_button.pressed.connect(_on_save_pressed.bind(LevelData.PART_GRID))
	save_behaviors_button = Button.new()
	save_behaviors_button.name = "SaveBehaviorsButton"
	save_behaviors_button.text = "Save behaviors only"
	save_behaviors_button.tooltip_text = "Save the behaviors and player instructions; keep the grid and objects of the latest saved version."
	save_behaviors_button.pressed.connect(_on_save_pressed.bind(LevelData.PART_BEHAVIORS))
	var row := save_button.get_parent()
	row.add_child(save_grid_button)
	row.move_child(save_grid_button, save_button.get_index())
	row.add_child(save_behaviors_button)
	row.move_child(save_behaviors_button, save_button.get_index())


## `part` is LevelData.PART_ALL (Save), PART_GRID or PART_BEHAVIORS: a partial save merges that part
## into the latest library version, so an edit to one part never re-saves a stale copy of the other.
func _on_save_pressed(part: String = LevelData.PART_ALL) -> void:
	if _is_busy:
		return
	var assembled := _assemble_level_dict()
	if assembled.has("_error"):
		return
	var edited_all := assembled.duplicate(true)
	if part != LevelData.PART_ALL:
		var saved := LevelLibrary.get_level(str(assembled.get("level_name", "")).strip_edges())
		if saved.is_empty():
			_show_error("'%s' has no saved version yet, so there is nothing to keep. Use Save grid and behaviors first." % assembled.get("level_name", ""))
			return
		saved["level_name"] = assembled["level_name"]
		assembled = LevelData.merge_parts(LevelData.normalize_level_dict(saved), assembled, part)

	# For SAVE we only do cheap client structural validation here.
	# Full behaviors validation + moderation now happens inside the apply endpoint.
	var structural := _structural_validate(assembled)
	if not structural.get("ok", false):
		_show_error(str(structural.get("error", "Validation failed.")))
		return

	var save_name := str(assembled.get("level_name", "")).strip_edges()
	var note := Versions.MANUAL_SAVE if part == LevelData.PART_ALL else "manual save (%s)" % LevelData.part_label(part)
	if not LevelLibrary.save_level(save_name, assembled, note):
		_show_error("Failed to save scene to local library.")
		return

	_refresh_library_list(save_name)
	_refresh_start_options()
	_warn_transition_targets(assembled)

	_pending_action = PendingAction.SAVE
	_pending_level_data = assembled
	var to_apply := _with_live_mode(assembled, part)
	if part != LevelData.PART_ALL and not _live_base.is_empty() and not _live_base_level.is_empty():
		# A partial save of the scene being played: the saved part on top of the Load Current copy,
		# applied live, so only what was edited changes in the room.
		var live_source := LevelData.merge_parts(_live_base_level, edited_all, part)
		to_apply = _with_live_mode(live_source, LevelData.PART_ALL)
	var busy_text := "Updating the room you are playing (validating behaviors + moderation)..." if to_apply.get("mode", "") == "live" \
			else "Applying level to session, as a fresh room (validating behaviors + moderation)..."
	# Retry only re-sends the apply: the library version is already saved.
	_remember_request(func() -> void:
		_pending_action = PendingAction.SAVE
		_pending_level_data = assembled
		_set_busy(true, busy_text)
		_backend.apply_level(to_apply))
	_set_busy(true, busy_text)
	if _backend and _backend.has_method("apply_level"):
		_backend.apply_level(to_apply)
	else:
		level_saved.emit(assembled)
		close()
		_set_busy(false)


## A full save of the scene that came from Load Current is applied live (merged into the running
## room). Anything else (another scene, a partial save, a library or template copy) replaces the room.
func _with_live_mode(assembled: Dictionary, part: String) -> Dictionary:
	if _live_base.is_empty() or part != LevelData.PART_ALL:
		return assembled
	if str(assembled.get("level_name", "")).strip_edges() != str(_live_base.get("level_name", "")):
		return assembled
	var out := assembled.duplicate(true)
	out["mode"] = "live"
	out["base_id"] = str(_live_base.get("base_id", ""))
	if _live_base.get("edit_version", null) != null:
		out["edit_version"] = int(_live_base["edit_version"])
	return out


func _on_cancel_pressed() -> void:
	if _is_busy:
		return
	close()


func _on_level_name_changed(new_text: String) -> void:
	var title_name := new_text.strip_edges()
	title_label.text = "Scene Editor — %s" % title_name if title_name != "" else "Scene Editor"


func _sanitize_level_or_object_name(raw: String) -> String:
	return raw.strip_edges()


func _is_valid_name(value: String) -> bool:
	return LevelData.is_valid_name(value)


func _begin_validation(level_data: Dictionary, action: PendingAction, live_base: Dictionary = {}) -> void:
	var structural := _structural_validate(level_data)
	if not structural.get("ok", false):
		_show_error(str(structural.get("error", "Validation failed.")))
		_set_busy(false)
		return

	_pending_action = action
	_pending_level_data = level_data
	if action == PendingAction.LOAD:
		_pending_live_base = live_base.duplicate()
	_remember_request(_begin_validation.bind(level_data.duplicate(true), action, live_base.duplicate()))
	_set_busy(true, "Checking content safety...")
	if _backend and _backend.has_method("validate_level_behaviors"):
		_backend.validate_level_behaviors(level_data.get("Behaviors", {}))
	else:
		_show_error("Backend does not support scene validation.")
		_set_busy(false)


func _on_level_validate_approved() -> void:
	if not visible:
		return
	var action := _pending_action
	var data := _pending_level_data.duplicate(true)
	_pending_action = PendingAction.NONE
	_pending_level_data = {}

	match action:
		PendingAction.LOAD:
			_live_base = _pending_live_base
			_pending_live_base = {}
			_live_base_level = data.duplicate(true) if not _live_base.is_empty() else {}
			_populate_from_level(data)
			_set_busy(false)
			_clear_error()
			var mode_note := LIVE_NOTE if not _live_base.is_empty() else REPLACE_NOTE
			var load_status := (_load_note + " " + mode_note + " " + LevelData.long_rules_warning(data.get("Behaviors", {}))).strip_edges()
			if load_status != "" and status_label:
				status_label.text = load_status
				status_label.visible = true
			_load_note = ""
		PendingAction.SAVE:
			# This arm is now mostly legacy (SAVE goes direct to apply after local structural).
			# Keep for safety / other future paths.
			if LevelEditorStorage.save_draft(data):
				_pending_action = PendingAction.SAVE
				_pending_level_data = data
				_set_busy(true, "Applying level changes to session...")
				if _backend and _backend.has_method("apply_level"):
					_backend.apply_level(data)
				else:
					level_saved.emit(data)
					close()
					_set_busy(false)
			else:
				_show_error("Failed to save draft to local storage.")
				_set_busy(false)
		PendingAction.DOWNLOAD:
			_trigger_download(data)
			_set_busy(false)
			_clear_error()
			var download_warning := LevelData.long_rules_warning(data.get("Behaviors", {}))
			if download_warning != "" and status_label:
				status_label.text = download_warning
				status_label.visible = true
		_:
			_set_busy(false)


func _on_level_validate_rejected(detail: String) -> void:
	if not visible:
		return
	_pending_action = PendingAction.NONE
	_pending_level_data = {}
	_set_busy(false)
	_show_error("Rejected: %s" % detail)


func _on_level_applied() -> void:
	if not visible:
		return
	var data := _pending_level_data.duplicate(true)
	_pending_action = PendingAction.NONE
	_pending_level_data = {}
	_set_busy(false)
	var result = _backend.get("last_apply_result") if _backend != null and "last_apply_result" in _backend else {}
	if result is Dictionary and str(result.get("mode", "")) == "live":
		data["live_result"] = result  # main applies the returned state instead of restarting the room
		_live_base = {}  # this base is used up; Load Current again for the next live edit
		_live_base_level = {}
	level_saved.emit(data)
	close()


func _on_level_apply_rejected(detail: String) -> void:
	if not visible:
		return
	_pending_action = PendingAction.NONE
	_pending_level_data = {}
	_set_busy(false)
	_show_error(LevelData.apply_rejection_message(detail))


func _on_backend_error(message: String) -> void:
	if not visible:
		return
	push_warning("[level editor] request failed: %s" % message)
	var was_waiting := _is_busy
	if _pending_action != PendingAction.NONE:
		_pending_action = PendingAction.NONE
		_pending_level_data = {}
	_set_busy(false)
	if was_waiting:
		_show_error_with_retry(message)
	else:
		_show_error(message)


func _trigger_download(data: Dictionary) -> void:
	var json_text := JSON.stringify(data, "\t")
	var file_name := LevelData.export_file_name(data)
	if OS.has_feature("web"):
		LevelData.web_download(file_name, json_text)
	else:
		_download_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
		_download_dialog.current_file = file_name
		_download_dialog.popup_centered()
		_pending_level_data = data


func _on_download_file_selected(path: String) -> void:
	if _pending_level_data.is_empty():
		var assembled := _assemble_level_dict()
		if assembled.has("_error"):
			return
		_pending_level_data = assembled
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		_show_error("Cannot write file: %s" % path)
		return
	file.store_string(JSON.stringify(_pending_level_data, "\t"))
	file.close()
	_pending_level_data = {}


func _normalize_level_dict(data: Dictionary) -> Dictionary:
	return LevelData.normalize_level_dict(data)


func _structural_validate(data: Dictionary) -> Dictionary:
	return LevelData.structural_validate(data)


func _assemble_level_dict() -> Dictionary:
	_clear_error()

	var beh_result := DictEditorRows.assemble_behaviors(behaviors_container)
	if not beh_result.get("ok", false):
		_show_error(str(beh_result.get("error", "")))
		return {"_error": true}

	var objects_result := _assemble_objects()
	if objects_result.has("_error"):
		return objects_result

	var grid_result := _assemble_grid()
	if grid_result.has("_error"):
		return grid_result

	var raw_level_name := _sanitize_level_or_object_name(level_name_edit.text)
	if not raw_level_name.is_empty() and not _is_valid_name(raw_level_name):
		_show_error("Scene name must contain only letters, numbers and underscores.")
		return {"_error": true}
	if raw_level_name.length() > 64:
		_show_error("Scene name is too long (max 64 characters).")
		return {"_error": true}

	var level := {
		"level_name": raw_level_name,
		"Behaviors": beh_result.get("behaviors", {}),
		"Objects": objects_result.get("Objects", {}),
		"Grid": grid_result.get("Grid", []),
		"InitialMessage": initial_message_edit.text,
		"PlayerInstructions": player_instructions_edit.text,
		"Entrypoint": entrypoint_check.button_pressed,
	}
	var assembled := LevelData.apply_untouched(level, _untouched, _original_rule_names, beh_result.get("renames", {}))
	# The Sprite style box wins over the loaded value; an empty box leaves the key out.
	assembled.erase("SpriteStyle")
	var style_text := sprite_style_edit.text.strip_edges()
	if not style_text.is_empty():
		assembled["SpriteStyle"] = style_text
	_write_scene_models(assembled)
	return assembled


func _populate_from_level(data: Dictionary) -> void:
	_clear_all_sections()
	grid_history.clear()
	_rect_anchor = Vector2i(-1, -1)
	_level_name = str(data.get("level_name", ""))
	level_name_edit.text = _level_name
	if _level_name != "":
		title_label.text = "Scene Editor — %s" % _level_name
	initial_message_edit.text = str(data.get("InitialMessage", ""))
	player_instructions_edit.text = str(data.get("PlayerInstructions", ""))
	sprite_style_edit.text = str(data.get("SpriteStyle", ""))
	entrypoint_check.set_pressed_no_signal(bool(data.get("Entrypoint", false)))
	_populate_scene_models(data)
	if str(data.get("level_name", "")).is_empty() and not _level_name.is_empty():
		data["level_name"] = _level_name
	_populate_grid(data.get("Grid", []))
	_populate_objects(data.get("Objects", {}))
	var behaviors: Dictionary = data.get("Behaviors", {})
	for key in behaviors.keys():
		_original_rule_names.append(str(key))
		var parts := LevelData.split_rule(behaviors[key])
		DictEditorRows.add_rule_row(
			behaviors_container, str(key), str(parts["text"]), parts["extra"], str(parts["text_key"])
		)
	_untouched = LevelData.untouched_keys(data)
	_refresh_start_options()


# --- Grid ---

func _clear_grid() -> void:
	for child in grid_container.get_children():
		grid_container.remove_child(child)
		child.queue_free()
	_grid_rows = 0
	_grid_cols = 0


func _populate_grid(grid: Array) -> void:
	_clear_grid()
	if grid.is_empty():
		return
	_grid_rows = grid.size()
	_grid_cols = grid[0].size() if grid[0] is Array else 0
	grid_container.columns = _grid_cols
	for row_idx in range(_grid_rows):
		var row = grid[row_idx]
		for col_idx in range(_grid_cols):
			var cell_text := ""
			if row is Array and col_idx < row.size():
				cell_text = str(row[col_idx])
			_add_grid_cell(row_idx, col_idx, cell_text)
	_sync_resize_spins()


func _add_grid_cell(row_idx: int, col_idx: int, cell_text: String) -> void:
	var edit := LineEdit.new()
	edit.name = "Cell_%d_%d" % [row_idx, col_idx]
	edit.text = cell_text
	edit.placeholder_text = "row %d, col %d" % [row_idx, col_idx]
	edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	edit.custom_minimum_size = Vector2(80, 0)
	edit.text_changed.connect(func(_t: String) -> void: _refresh_object_usage())
	grid_container.add_child(edit)


func _grid_cells_to_array() -> Array:
	var current: Array = []
	var children := grid_container.get_children()
	var idx := 0
	for row_idx in range(_grid_rows):
		var row_arr: Array = []
		for col_idx in range(_grid_cols):
			if idx < children.size() and children[idx] is LineEdit:
				row_arr.append((children[idx] as LineEdit).text)
			else:
				row_arr.append("")
			idx += 1
		current.append(row_arr)
	return current


func _assemble_grid() -> Dictionary:
	if _grid_rows == 0 or _grid_cols == 0:
		_show_error("Grid is empty. Load a scene (grid size is fixed from loaded data).")
		return {"_error": true}
	return {"Grid": _grid_cells_to_array()}


# --- Objects ---

func _build_objects_ui() -> void:
	var section := objects_container.get_parent()
	var title: Label = section.get_node_or_null("ObjectsTitle")
	if title:
		title.text = "On the map"
		title.add_theme_font_size_override("font_size", 18)
	var reminder := Label.new()
	reminder.name = "SharedReminder"
	reminder.text = "Objects are shared: every tile that lists a name uses the same object. Changing Floor here changes every Floor tile. Renaming or deleting an object updates the grid too."
	reminder.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	reminder.add_theme_color_override("font_color", Color(1.0, 0.85, 0.45))
	section.add_child(reminder)
	section.move_child(reminder, 0)
	add_object_button.text = "+ New object"
	add_object_button.tooltip_text = "Adds a new object at the top. Then place it on the Grid tab."
	var gap := Control.new()
	gap.custom_minimum_size = Vector2(0, 18)
	section.add_child(gap)
	var off_title := Label.new()
	off_title.name = "OffMapTitle"
	off_title.text = "Not on the map (in_grid off): Inventory, counters, flags"
	off_title.add_theme_font_size_override("font_size", 18)
	section.add_child(off_title)
	var off_hint := Label.new()
	off_hint.text = "These objects are never drawn on a tile, but the narrator still reads and updates them. Tick 'On the map' on a card to move it up."
	off_hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	section.add_child(off_hint)
	offmap_container = VBoxContainer.new()
	offmap_container.name = "OffMapContainer"
	offmap_container.add_theme_constant_override("separation", 12)
	section.add_child(offmap_container)


func _object_cards() -> Array:
	var cards: Array = []
	for container in [objects_container, offmap_container]:
		if container == null:
			continue
		for card in container.get_children():
			if card is VBoxContainer and not card.is_queued_for_deletion():
				cards.append(card)
	return cards


func _object_names() -> Array[String]:
	var names: Array[String] = []
	for card in _object_cards():
		var name_edit: LineEdit = card.get_child(0).get_node_or_null("NameEdit")
		if name_edit:
			names.append(name_edit.text.strip_edges())
	return names


func _clear_objects() -> void:
	for container in [objects_container, offmap_container]:
		if container == null:
			continue
		for child in container.get_children():
			container.remove_child(child)
			child.queue_free()


func _populate_objects(objects: Dictionary) -> void:
	_clear_objects()
	for obj_name in objects.keys():
		var obj = objects[obj_name]
		if obj is Dictionary:
			_add_object_card(
				str(obj_name),
				int(obj.get("z_index", 100)),
				bool(obj.get("in_grid", true)),
				str(obj.get("state", "")),
				str(obj.get("sprite_description", "")),
				false,
				obj,
			)
	_refresh_object_usage()
	_request_cached_sprites()


func _on_add_object_pressed() -> void:
	if _is_busy:
		return
	add_object_at_top()


## Adds a uniquely named on-map object at the top of the Objects tab and focuses its name.
func add_object_at_top() -> VBoxContainer:
	var obj_name := LevelObjects.unique_name("NewObject", _object_names())
	var card := _add_object_card(obj_name, 100, true, "", "")
	if tabs:
		tabs.current_tab = Tab.OBJECTS
	var name_edit: LineEdit = card.get_child(0).get_node("NameEdit")
	if is_inside_tree():
		name_edit.call_deferred("grab_focus")
		name_edit.call_deferred("select_all")
		_scroll_page_to_top.call_deferred(Tab.OBJECTS)
	_refresh_object_usage()
	return card


## Builds one object card. `extra` carries fields the editor does not show (e.g. sprite_id)
## so they survive a round trip.
func _add_object_card(
	obj_name: String,
	z_index: int,
	in_grid: bool,
	state_text: String,
	sprite_desc: String,
	at_top := true,
	extra: Dictionary = {},
) -> VBoxContainer:
	var card := VBoxContainer.new()
	card.add_theme_constant_override("separation", 6)
	var kept := {}
	for k in extra.keys():
		if not str(k) in ["z_index", "in_grid", "state", "sprite_description", "fill_cell"]:
			kept[k] = extra[k]
	card.set_meta("extra_fields", kept)

	# Header row: labels + editable name + usage + remove
	var header := HBoxContainer.new()
	header.name = "Header"
	header.add_theme_constant_override("separation", 8)

	var name_lbl := Label.new()
	name_lbl.text = "Name"
	name_lbl.tooltip_text = "The object's name, used on the grid and in the rules. Letters, numbers and _ only."
	name_lbl.mouse_filter = Control.MOUSE_FILTER_PASS
	name_lbl.custom_minimum_size = Vector2(60, 0)

	var name_edit := LineEdit.new()
	name_edit.name = "NameEdit"
	name_edit.text = obj_name
	name_edit.placeholder_text = "Object name"
	name_edit.custom_minimum_size = Vector2(140, 0)
	name_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	name_edit.max_length = 64
	name_edit.set_meta("committed_name", obj_name)
	name_edit.focus_exited.connect(func() -> void: _commit_object_rename(card))
	name_edit.text_submitted.connect(func(_t: String) -> void: _commit_object_rename(card))

	var usage_lbl := Label.new()
	usage_lbl.name = "UsageLabel"
	usage_lbl.add_theme_color_override("font_color", Color(0.7, 0.75, 0.85))
	usage_lbl.tooltip_text = "How many tiles use this shared object."
	usage_lbl.mouse_filter = Control.MOUSE_FILTER_PASS

	var remove_btn := Button.new()
	remove_btn.name = "RemoveButton"
	remove_btn.text = "Delete"
	remove_btn.tooltip_text = "Delete this object and take it off every tile"
	remove_btn.pressed.connect(func() -> void: delete_object_card(card))

	header.add_child(name_lbl)
	header.add_child(name_edit)
	header.add_child(usage_lbl)
	header.add_child(remove_btn)

	# Z / in_grid row
	var z_row := HBoxContainer.new()
	z_row.add_theme_constant_override("separation", 8)

	var z_lbl := Label.new()
	z_lbl.text = "Layer (z_index)"
	z_lbl.tooltip_text = "Higher draws on top. Floor 10, doors 20-250, items 50-100, creatures 100-300, player 500. Below 10 hides it under the floor."
	z_lbl.mouse_filter = Control.MOUSE_FILTER_PASS
	z_lbl.custom_minimum_size = Vector2(60, 0)

	var z_spin := SpinBox.new()
	z_spin.name = "ZIndexSpin"
	z_spin.min_value = 0
	z_spin.max_value = 9999
	z_spin.value = z_index
	z_spin.custom_minimum_size = Vector2(90, 0)

	var in_grid_check := CheckBox.new()
	in_grid_check.name = "InGridCheck"
	in_grid_check.text = "On the map (in_grid)"
	in_grid_check.tooltip_text = "Untick for things that are not on the map, like Inventory, counters or flags."
	in_grid_check.button_pressed = in_grid
	in_grid_check.toggled.connect(func(on: bool) -> void: _move_object_card(card, on))

	var fill_check := CheckBox.new()
	fill_check.name = "FillCellCheck"
	fill_check.text = "Fill whole cell (fill_cell)"
	fill_check.tooltip_text = "Scale the picture up until it covers the whole tile; edges that spill over are cut off. For floors, walls, water and overlays like darkness."
	fill_check.button_pressed = GridRenderer.fills_cell(extra)
	fill_check.toggled.connect(func(_on: bool) -> void:
		_queue_grid_refresh()
		_refresh_big_sprite_texture(card))

	z_row.add_child(z_lbl)
	z_row.add_child(z_spin)
	z_row.add_child(in_grid_check)
	z_row.add_child(fill_check)

	# state
	var state_lbl := Label.new()
	state_lbl.text = "State: what is true about it right now (the narrator updates it during play)"
	state_lbl.tooltip_text = "Examples: 'locked', 'asleep, 6 health', '[\"pebble\"]' for Inventory."
	state_lbl.mouse_filter = Control.MOUSE_FILTER_PASS

	var state_edit := TextEdit.new()
	state_edit.name = "StateEdit"
	state_edit.placeholder_text = "e.g. locked, opens with the brass key"
	state_edit.text = state_text
	state_edit.custom_minimum_size = Vector2(0, 48)
	state_edit.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY

	# sprite_description
	var sprite_lbl := Label.new()
	sprite_lbl.text = "Looks (sprite_description): what it looks like; used to draw its picture"
	sprite_lbl.tooltip_text = "Visual only, short and mild, e.g. 'heavy oak door with iron bands'. No game terms like health."
	sprite_lbl.mouse_filter = Control.MOUSE_FILTER_PASS

	var sprite_edit := TextEdit.new()
	sprite_edit.name = "SpriteEdit"
	sprite_edit.placeholder_text = "e.g. a moss-covered stone frog"
	sprite_edit.text = sprite_desc
	sprite_edit.custom_minimum_size = Vector2(0, 48)
	sprite_edit.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	sprite_edit.text_changed.connect(func() -> void: _on_sprite_description_edited(card))

	card.add_child(header)
	card.add_child(z_row)
	card.add_child(state_lbl)
	card.add_child(state_edit)
	card.add_child(sprite_lbl)
	card.add_child(sprite_edit)
	card.add_child(_build_sprite_row(card))
	card.add_child(HSeparator.new())
	var container := objects_container if in_grid or offmap_container == null else offmap_container
	container.add_child(card)
	if at_top:
		container.move_child(card, 0)
	return card


func _move_object_card(card: VBoxContainer, on_map: bool) -> void:
	var target := objects_container if on_map or offmap_container == null else offmap_container
	if card.get_parent() == target:
		return
	card.get_parent().remove_child(card)
	target.add_child(card)
	target.move_child(card, 0)
	_refresh_object_usage()


## Deletes the object and takes it off every tile (the grid keeps the other names).
func delete_object_card(card: VBoxContainer) -> void:
	var name_edit: LineEdit = card.get_child(0).get_node("NameEdit")
	var obj_name := str(name_edit.get_meta("committed_name", name_edit.text)).strip_edges()
	var grid := _grid_get()
	var used := LevelObjects.count_usage(grid, obj_name)
	if used > 0:
		_grid_set(LevelObjects.remove_from_grid(grid, obj_name))
	card.get_parent().remove_child(card)
	card.queue_free()
	_refresh_object_usage()
	if status_label:
		status_label.text = "Deleted %s%s. Cancel closes without saving if that was a mistake." % [obj_name, (" and took it off %d tile%s" % [used, "" if used == 1 else "s"]) if used > 0 else ""]
		status_label.visible = true


## After a rename, the grid follows (when the new name is valid and free).
func _commit_object_rename(card: VBoxContainer) -> void:
	var name_edit: LineEdit = card.get_child(0).get_node("NameEdit")
	var old_name := str(name_edit.get_meta("committed_name", "")).strip_edges()
	var new_name := name_edit.text.strip_edges()
	if new_name == old_name or new_name.is_empty() or not _is_valid_name(new_name):
		return
	var others := _object_names()
	others.erase(new_name)
	if others.has(new_name):
		return
	if not old_name.is_empty():
		var grid := _grid_get()
		if LevelObjects.count_usage(grid, old_name) > 0:
			_grid_set(LevelObjects.rename_in_grid(grid, old_name, new_name))
	name_edit.set_meta("committed_name", new_name)
	_refresh_object_usage()


func _refresh_object_usage() -> void:
	var counts := LevelObjects.usage_counts(_grid_get())
	for card in _object_cards():
		var header: Node = card.get_child(0)
		var name_edit: LineEdit = header.get_node_or_null("NameEdit")
		var usage: Label = header.get_node_or_null("UsageLabel")
		var in_grid_check: CheckBox = card.find_child("InGridCheck", true, false)
		if name_edit and usage:
			var on_map := in_grid_check.button_pressed if in_grid_check else true
			usage.text = LevelObjects.usage_text(int(counts.get(name_edit.text.strip_edges(), 0)), on_map)
	_queue_grid_refresh()


func _grid_get() -> Array:
	return _grid_cells_to_array()


## Writes `grid` back into the grid cells (same size as loaded).
func _grid_set(grid: Array) -> void:
	var children := grid_container.get_children()
	var idx := 0
	for row_idx in range(_grid_rows):
		for col_idx in range(_grid_cols):
			if idx < children.size() and children[idx] is LineEdit and row_idx < grid.size() and col_idx < (grid[row_idx] as Array).size():
				(children[idx] as LineEdit).text = str(grid[row_idx][col_idx])
			idx += 1


func _assemble_objects() -> Dictionary:
	var result := {}
	var seen: Dictionary = {}

	for card in _object_cards():
		var header: HBoxContainer = card.get_child(0) if card.get_child_count() > 0 else null
		if header == null:
			continue
		var name_edit: LineEdit = header.get_node_or_null("NameEdit")
		var z_spin: SpinBox = card.find_child("ZIndexSpin", true, false)
		var in_grid_check: CheckBox = card.find_child("InGridCheck", true, false)
		var state_edit: TextEdit = card.get_node_or_null("StateEdit")
		var sprite_edit: TextEdit = card.get_node_or_null("SpriteEdit")
		if name_edit == null:
			continue

		var obj_name := _sanitize_level_or_object_name(name_edit.text)
		if obj_name.is_empty():
			_show_error("Every object needs a name.")
			return {"_error": true}
		if not _is_valid_name(obj_name):
			_show_error("Object name '%s' contains invalid characters (only letters, numbers and underscores allowed)." % obj_name)
			return {"_error": true}
		if seen.has(obj_name):
			_show_error("Duplicate object name '%s'." % obj_name)
			return {"_error": true}
		seen[obj_name] = true

		var obj: Dictionary = (card.get_meta("extra_fields", {}) as Dictionary).duplicate(true)
		obj["z_index"] = int(z_spin.value) if z_spin else 100
		obj["in_grid"] = in_grid_check.button_pressed if in_grid_check else true
		var fill_check: CheckBox = card.find_child("FillCellCheck", true, false)
		if fill_check and fill_check.button_pressed:
			obj["fill_cell"] = true
		obj["state"] = state_edit.text if state_edit else ""
		obj["sprite_description"] = sprite_edit.text if sprite_edit else ""
		result[obj_name] = obj

	return {"Objects": result}


func _on_add_rule_pressed() -> void:
	if _is_busy:
		return
	add_rule_at_top()


## Adds a rule row at the top of the list with a unique name, and focuses its text box.
func add_rule_at_top() -> HBoxContainer:
	var existing := {}
	for row in behaviors_container.get_children():
		var key_edit: LineEdit = row.get_node_or_null("KeyEdit")
		if key_edit:
			existing[key_edit.text.strip_edges()] = true
	var key := "NewRule"
	var n := 2
	while existing.has(key):
		key = "NewRule%d" % n
		n += 1
	var row := DictEditorRows.add_rule_row(behaviors_container, key, "")
	behaviors_container.move_child(row, 0)
	var value_edit: TextEdit = row.get_node("ValueEdit")
	value_edit.placeholder_text = "Write the rule in plain English, e.g. \"The LockedDoor opens only with the IronKey.\" Rename it on the left."
	if tabs:
		tabs.current_tab = Tab.BEHAVIORS
	if is_inside_tree():
		value_edit.call_deferred("grab_focus")
		_scroll_page_to_top.call_deferred(Tab.BEHAVIORS)
	return row


func _scroll_page_to_top(tab: int) -> void:
	if tab < _tab_pages.size():
		var scroll := _tab_pages[tab].get_parent() as ScrollContainer
		if scroll:
			scroll.scroll_vertical = 0


# --- Tabs ---

## Moves the scene's sections into four tabs. The @onready references keep pointing at the
## same nodes, so the rest of the editor does not care where they live.
func _build_tabs() -> void:
	var vbox: VBoxContainer = $Panel/Margin/VBox
	var old_scroll: ScrollContainer = $Panel/Margin/VBox/Scroll
	var general: VBoxContainer = $Panel/Margin/VBox/Scroll/ContentVBox/GeneralSection/GeneralVBox
	var content: VBoxContainer = $Panel/Margin/VBox/Scroll/ContentVBox/LevelContentPanel/LevelContentVBox
	tabs = TabContainer.new()
	tabs.name = "EditorTabs"
	tabs.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tabs.add_theme_font_size_override("font_size", 19)
	vbox.add_child(tabs)
	vbox.move_child(tabs, old_scroll.get_index())
	for i in TAB_TITLES.size():
		var scroll := ScrollContainer.new()
		scroll.name = TAB_TITLES[i] + "Tab"
		scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
		var page := VBoxContainer.new()
		page.name = "Page"
		page.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		page.add_theme_constant_override("separation", 8)
		scroll.add_child(page)
		tabs.add_child(scroll)
		tabs.set_tab_title(i, TAB_TITLES[i])
		var banner := Label.new()
		banner.name = "PlainWordsBanner"
		banner.text = PLAIN_WORDS_BANNER
		banner.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		banner.add_theme_font_size_override("font_size", 18)
		banner.add_theme_color_override("font_color", Color(0.55, 1.0, 0.6))
		page.add_child(banner)
		page.add_child(_help_box(TAB_HELP[i]))
		_tab_pages.append(page)

	_reparent(title_label, vbox, 0)
	title_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER

	var levels := _tab_pages[Tab.LEVELS]
	levels.add_child(_section_heading("This scene"))
	for node_name in ["HintLabel", "LevelNameLabel", "LevelNameEdit", "EntrypointCheck", "Toolbar"]:
		var n := general.get_node_or_null(node_name)
		if n:
			_reparent(n, levels)
	_reparent(content.get_node("MessagesSection"), levels)
	_build_scene_model_ui(levels)
	var gap := Control.new()
	gap.custom_minimum_size = Vector2(0, 28)
	levels.add_child(gap)
	levels.add_child(HSeparator.new())
	levels.add_child(_section_heading("Your library (all saved scenes)"))
	_reparent(general.get_node("LibrarySection"), levels)

	_reparent(content.get_node("GridSection"), _tab_pages[Tab.GRID])
	_reparent(content.get_node("ObjectsSection"), _tab_pages[Tab.OBJECTS])
	_reparent(content.get_node("BehaviorsSection"), _tab_pages[Tab.BEHAVIORS])
	vbox.remove_child(old_scroll)
	old_scroll.queue_free()


func _reparent(node: Node, new_parent: Node, index := -1) -> void:
	node.get_parent().remove_child(node)
	new_parent.add_child(node)
	if index >= 0:
		new_parent.move_child(node, index)


func _model_label(text: String, tooltip: String = "") -> Label:
	var label := Label.new()
	label.text = text
	if not tooltip.is_empty():
		label.tooltip_text = tooltip
		label.mouse_filter = Control.MOUSE_FILTER_STOP
	return label


func _fill_choice(opt: OptionButton, items: Array, values: Array) -> void:
	opt.clear()
	for i in items.size():
		opt.add_item(str(items[i]))
		opt.set_item_metadata(i, values[i] if i < values.size() else str(items[i]))


func _select_choice(opt: OptionButton, value: String) -> void:
	if opt == null:
		return
	for i in opt.item_count:
		if str(opt.get_item_metadata(i)) == value:
			opt.select(i)
			return
	opt.select(0)


func _choice_value(opt: OptionButton) -> String:
	if opt == null or opt.selected < 0:
		return ""
	return str(opt.get_item_metadata(opt.selected))


func _build_custom_model_box(providers: Array) -> Dictionary:
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 4)
	box.visible = false
	var provider := OptionButton.new()
	var provider_labels: Array = ["Server default"]
	var provider_values: Array = [""]
	for name in providers:
		provider_labels.append(str(name))
		provider_values.append(str(name))
	_fill_choice(provider, provider_labels, provider_values)
	var model := LineEdit.new()
	model.placeholder_text = "Model name (optional)"
	var effort := OptionButton.new()
	var effort_labels: Array = ["Server default"]
	var effort_values: Array = [""]
	for name in LevelData.SCENE_EFFORTS:
		effort_labels.append(str(name))
		effort_values.append(str(name))
	_fill_choice(effort, effort_labels, effort_values)
	box.add_child(_model_label("Provider"))
	box.add_child(provider)
	box.add_child(_model_label("Model"))
	box.add_child(model)
	box.add_child(_model_label("Reasoning effort"))
	box.add_child(effort)
	return {"box": box, "provider": provider, "model": model, "effort": effort}


func _build_scene_model_ui(parent: VBoxContainer) -> void:
	var section := VBoxContainer.new()
	section.name = "SceneModelsSection"
	section.add_theme_constant_override("separation", 6)
	parent.add_child(section)

	section.add_child(_model_label(
		"Simulator model",
		"Which model runs this scene's turns. Server default uses the host setting."
	))
	llm_preset = OptionButton.new()
	llm_preset.name = "LlmPreset"
	_fill_choice(
		llm_preset,
		[
			"Server default",
			"Cerebras inkling-2-small (low)",
			"Cerebras inkling-2-small (medium)",
			"Custom",
		],
		[
			LevelData.PRESET_DEFAULT,
			LevelData.PRESET_CEREBRAS_LOW,
			LevelData.PRESET_CEREBRAS_MEDIUM,
			LevelData.PRESET_CUSTOM,
		]
	)
	llm_preset.item_selected.connect(func(_i: int) -> void: _sync_scene_model_custom())
	section.add_child(llm_preset)
	var llm_bits := _build_custom_model_box(LevelData.LLM_PROVIDERS)
	llm_custom = llm_bits["box"]
	llm_custom.name = "LlmCustom"
	llm_provider = llm_bits["provider"]
	llm_model = llm_bits["model"]
	llm_effort = llm_bits["effort"]
	section.add_child(llm_custom)

	section.add_child(_model_label(
		"Arrival model",
		"Which model writes the arrival text after a room change. Server default uses the host setting."
	))
	arrival_preset = OptionButton.new()
	arrival_preset.name = "ArrivalPreset"
	_fill_choice(
		arrival_preset,
		[
			"Server default",
			"Cerebras inkling-2-small (low)",
			"Cerebras inkling-2-small (medium)",
			"Custom",
		],
		[
			LevelData.PRESET_DEFAULT,
			LevelData.PRESET_CEREBRAS_LOW,
			LevelData.PRESET_CEREBRAS_MEDIUM,
			LevelData.PRESET_CUSTOM,
		]
	)
	arrival_preset.item_selected.connect(func(_i: int) -> void: _sync_scene_model_custom())
	section.add_child(arrival_preset)
	var arrival_bits := _build_custom_model_box(LevelData.TICK_ARRIVAL_PROVIDERS)
	arrival_custom = arrival_bits["box"]
	arrival_custom.name = "ArrivalCustom"
	arrival_provider = arrival_bits["provider"]
	arrival_model = arrival_bits["model"]
	arrival_effort = arrival_bits["effort"]
	section.add_child(arrival_custom)

	section.add_child(_model_label(
		"Arrival thinking",
		"Whether the arrival call thinks before answering. Server default uses the host setting."
	))
	arrival_thinking = OptionButton.new()
	arrival_thinking.name = "ArrivalThinking"
	_fill_choice(arrival_thinking, ["Server default", "On", "Off"], ["", "on", "off"])
	section.add_child(arrival_thinking)

	section.add_child(_model_label(
		"Tick speculation",
		"Whether this scene computes the next tick during the reaction window. Server default uses the host setting."
	))
	tick_speculate = OptionButton.new()
	tick_speculate.name = "TickSpeculate"
	_fill_choice(tick_speculate, ["Server default", "On", "Off"], ["", "on", "off"])
	section.add_child(tick_speculate)
	_reset_scene_models()


func _sync_scene_model_custom() -> void:
	if llm_custom:
		llm_custom.visible = _choice_value(llm_preset) == LevelData.PRESET_CUSTOM
	if arrival_custom:
		arrival_custom.visible = _choice_value(arrival_preset) == LevelData.PRESET_CUSTOM


func _refill_provider_choice(opt: OptionButton, providers: Array) -> void:
	if opt == null:
		return
	var labels: Array = ["Server default"]
	var values: Array = [""]
	for name in providers:
		labels.append(str(name))
		values.append(str(name))
	_fill_choice(opt, labels, values)


func _refill_effort_choice(opt: OptionButton) -> void:
	if opt == null:
		return
	var labels: Array = ["Server default"]
	var values: Array = [""]
	for name in LevelData.SCENE_EFFORTS:
		labels.append(str(name))
		values.append(str(name))
	_fill_choice(opt, labels, values)


func _ensure_choice(opt: OptionButton, value: String) -> void:
	if opt == null or value.is_empty():
		return
	for i in opt.item_count:
		if str(opt.get_item_metadata(i)) == value:
			return
	opt.add_item(value)
	opt.set_item_metadata(opt.item_count - 1, value)


func _reset_scene_models() -> void:
	_select_choice(llm_preset, LevelData.PRESET_DEFAULT)
	_select_choice(arrival_preset, LevelData.PRESET_DEFAULT)
	_refill_provider_choice(llm_provider, LevelData.LLM_PROVIDERS)
	_refill_provider_choice(arrival_provider, LevelData.TICK_ARRIVAL_PROVIDERS)
	_refill_effort_choice(llm_effort)
	_refill_effort_choice(arrival_effort)
	_select_choice(arrival_thinking, "")
	_select_choice(tick_speculate, "")
	if llm_model:
		llm_model.text = ""
	if arrival_model:
		arrival_model.text = ""
	_sync_scene_model_custom()


func _populate_one_scene_model(preset: OptionButton, provider: OptionButton, model: LineEdit, effort: OptionButton, block: Dictionary) -> void:
	var kind := LevelData.scene_model_preset(block)
	_select_choice(preset, kind)
	var wanted_provider := str(block.get("provider", ""))
	_ensure_choice(provider, wanted_provider)
	_select_choice(provider, wanted_provider)
	if model:
		model.text = str(block.get("model", ""))
	var wanted_effort := str(block.get("reasoning_effort", ""))
	_ensure_choice(effort, wanted_effort)
	_select_choice(effort, wanted_effort)


func _populate_scene_models(data: Dictionary) -> void:
	if llm_preset == null:
		return
	_populate_one_scene_model(
		llm_preset, llm_provider, llm_model, llm_effort, LevelData.scene_model_block(data, "LLM")
	)
	var arrival := LevelData.scene_model_block(data, "TickArrival")
	_populate_one_scene_model(
		arrival_preset, arrival_provider, arrival_model, arrival_effort, arrival
	)
	_select_choice(arrival_thinking, str(arrival.get("thinking", "")))
	_select_choice(tick_speculate, LevelData.tick_speculate_choice(data))
	var llm_block := LevelData.scene_model_block(data, "LLM")
	_llm_max_completion_tokens = llm_block.get("max_completion_tokens", null)
	_arrival_max_completion_tokens = arrival.get("max_completion_tokens", null)
	_sync_scene_model_custom()


func _block_from_preset(preset: OptionButton, provider: OptionButton, model: LineEdit, effort: OptionButton, thinking: String = "") -> Dictionary:
	var kind := _choice_value(preset)
	if kind == LevelData.PRESET_CEREBRAS_LOW:
		return LevelData.cerebras_preset_block("low", thinking)
	if kind == LevelData.PRESET_CEREBRAS_MEDIUM:
		return LevelData.cerebras_preset_block("medium", thinking)
	if kind == LevelData.PRESET_CUSTOM:
		if thinking.is_empty():
			return LevelData.compact_llm_block(
				_choice_value(provider), model.text if model else "", _choice_value(effort)
			)
		return LevelData.compact_tick_arrival_block(
			_choice_value(provider), model.text if model else "", _choice_value(effort), thinking
		)
	if thinking == "on" or thinking == "off":
		return {"thinking": thinking}
	return {}


func _write_scene_models(assembled: Dictionary) -> void:
	if llm_preset == null:
		return
	assembled.erase("LLM")
	assembled.erase("llm")
	assembled.erase("TickArrival")
	assembled.erase("tickArrival")
	assembled.erase("tick_arrival")
	assembled.erase("TickSpeculate")
	assembled.erase("tickSpeculate")
	assembled.erase("tick_speculate")
	var llm := _block_from_preset(llm_preset, llm_provider, llm_model, llm_effort)
	if _choice_value(llm_preset) != LevelData.PRESET_DEFAULT and _llm_max_completion_tokens != null:
		llm["max_completion_tokens"] = _llm_max_completion_tokens
	if not llm.is_empty():
		assembled["LLM"] = llm
	var arrival := _block_from_preset(
		arrival_preset, arrival_provider, arrival_model, arrival_effort, _choice_value(arrival_thinking)
	)
	if _choice_value(arrival_preset) != LevelData.PRESET_DEFAULT and _arrival_max_completion_tokens != null:
		arrival["max_completion_tokens"] = _arrival_max_completion_tokens
	if not arrival.is_empty():
		assembled["TickArrival"] = arrival
	var speculate := _choice_value(tick_speculate)
	if speculate == "on":
		assembled["TickSpeculate"] = true
	elif speculate == "off":
		assembled["TickSpeculate"] = false


func _section_heading(text: String) -> Label:
	var l := Label.new()
	l.text = text
	l.add_theme_font_size_override("font_size", 20)
	l.add_theme_color_override("font_color", Color(1.0, 0.85, 0.45))
	return l


static func _help_box(lines: Array) -> PanelContainer:
	var box := PanelContainer.new()
	box.name = "Help"
	var style := StyleBoxFlat.new()
	style.bg_color = Color(0.16, 0.18, 0.24, 0.9)
	style.set_corner_radius_all(6)
	style.set_content_margin_all(10)
	box.add_theme_stylebox_override("panel", style)
	var label := Label.new()
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	label.add_theme_color_override("font_color", Color(0.82, 0.86, 0.95))
	var bullets: Array[String] = []
	for line in lines:
		bullets.append("\u2022 " + str(line))
	label.text = "\n".join(bullets)
	box.add_child(label)
	return box


func _refresh_library_list(select_name: String = "") -> void:
	if not library_list:
		return
	library_list.clear()
	for lib_name in LevelLibrary.list_level_names():
		library_list.add_item(lib_name)
		if lib_name == select_name:
			library_list.select(library_list.item_count - 1)
	_refresh_version_list()


func _build_version_ui() -> void:
	var library_section := library_list.get_parent()
	if library_section == null:
		return
	# LibrarySection is an HBox (list | buttons); the version column sits to their right.
	var section := VBoxContainer.new()
	section.name = "VersionSection"
	section.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	section.add_theme_constant_override("separation", 4)
	library_section.add_child(section)
	var heading := Label.new()
	heading.text = "Versions (newest first)"
	section.add_child(heading)
	_version_list = ItemList.new()
	_version_list.custom_minimum_size = Vector2(260, 72)
	_version_list.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_version_list.select_mode = ItemList.SELECT_SINGLE
	section.add_child(_version_list)
	_restore_version_button = Button.new()
	_restore_version_button.text = "Restore version"
	_restore_version_button.tooltip_text = "Saves the selected version as a new current version and loads it here."
	_restore_version_button.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	_restore_version_button.pressed.connect(_on_restore_version_pressed)
	section.add_child(_restore_version_button)


func _selected_library_name() -> String:
	if library_list == null:
		return ""
	var selected: PackedInt32Array = library_list.get_selected_items()
	if selected.is_empty():
		return ""
	return library_list.get_item_text(selected[0])


func _on_library_item_selected(_index: int) -> void:
	_refresh_version_list()


func _refresh_version_list() -> void:
	if _version_list == null:
		return
	_version_list.clear()
	var lib_name := _selected_library_name()
	if lib_name.is_empty():
		return
	var bias := int(Time.get_time_zone_from_system().get("bias", 0))
	for info in LevelLibrary.list_versions(lib_name):
		_version_list.add_item(Versions.label(info, bias))
		_version_list.set_item_metadata(_version_list.item_count - 1, int(info.get("version", 0)))


# --- Play from start ---

func _build_play_from_start_ui() -> void:
	var toolbar := download_button.get_parent()
	if toolbar == null:
		return
	toolbar.add_child(VSeparator.new())
	_play_from_start_button = Button.new()
	_play_from_start_button.text = "Play from start"
	_play_from_start_button.tooltip_text = "Saves this scene to the library and plays its realm from the first scene."
	_play_from_start_button.pressed.connect(_on_play_from_start_pressed)
	toolbar.add_child(_play_from_start_button)
	_start_option = OptionButton.new()
	_start_option.tooltip_text = "First scene of the realm"
	_start_option.custom_minimum_size = Vector2(180, 0)
	toolbar.add_child(_start_option)
	_set_start_options({}, "")


## Start choices for the dropdown: the server's matches first, then every other entrypoint
## (server list, or the library's when the server could not answer). Pure, for tests.
static func start_options(result: Dictionary, local_entrypoints: Array, last_entrypoint: String) -> Dictionary:
	return LevelData.start_options(result, local_entrypoints, last_entrypoint)


func _set_start_options(result: Dictionary, for_level: String) -> void:
	if _start_option == null:
		return
	var previous := ""
	if _start_option.item_count > 0 and _start_option.selected >= 0 and str(_start_option.get_meta("level", "")) == for_level:
		previous = _start_option.get_item_text(_start_option.selected)
	var opts := start_options(result, LevelLibrary.list_entrypoints(), LevelLibrary.get_last_entrypoint())
	_start_option.clear()
	_start_option.set_meta("level", for_level)
	for n in opts["names"]:
		_start_option.add_item(n)
	var idx: int = opts["selected"]
	if not previous.is_empty() and not result.get("ok", false):
		idx = (opts["names"] as Array).find(previous)
	if idx >= 0:
		_start_option.select(idx)


func _refresh_start_options() -> void:
	var lvl_name := level_name_edit.text.strip_edges() if level_name_edit else ""
	_set_start_options({}, lvl_name)
	if lvl_name.is_empty() or _backend == null or not _backend.has_method("resolve_play_from_start"):
		return
	_backend.resolve_play_from_start(lvl_name, LevelLibrary.get_last_entrypoint())


func _on_play_from_start_resolved(result: Dictionary) -> void:
	if not visible:
		return
	var lvl_name := level_name_edit.text.strip_edges() if level_name_edit else ""
	if str(result.get("level", "")) != lvl_name:
		return  # an answer for a level that is no longer open
	_start_result = result
	_set_start_options(result, lvl_name)
	var warning := str(result.get("warning", ""))
	if _start_option:
		_start_option.tooltip_text = warning
	if not warning.is_empty() and not _is_busy and status_label:
		status_label.text = warning
		status_label.visible = true


## A dungeon has one entry level: refuse the tick when another level of it is already the entry.
func _on_entrypoint_toggled(on: bool) -> void:
	if not on:
		return
	var msg := LevelData.entry_conflict(level_name_edit.text.strip_edges(), _start_result)
	if not msg.is_empty():
		entrypoint_check.set_pressed_no_signal(false)
		_show_error(msg)


func _on_play_from_start_pressed() -> void:
	if _is_busy:
		return
	var assembled := _assemble_level_dict()
	if assembled.has("_error"):
		return
	var structural := _structural_validate(assembled)
	if not structural.get("ok", false):
		_show_error(str(structural.get("error", "Validation failed.")))
		return
	if _start_option == null or _start_option.item_count == 0 or _start_option.selected < 0:
		_show_error("No entrypoint scene to start from. Mark a first scene as Entrypoint and save it.")
		return
	var level_name := str(assembled.get("level_name", "")).strip_edges()
	# Unchanged levels add no version (see LevelLibrary.save_level).
	if not LevelLibrary.save_level(level_name, assembled, "saved before play from start"):
		_show_error("Failed to save scene to local library.")
		return
	var entrypoint := _start_option.get_item_text(_start_option.selected)
	LevelLibrary.set_last_entrypoint(entrypoint)
	close()
	play_from_start_requested.emit(entrypoint, level_name)


func _on_restore_version_pressed() -> void:
	if _is_busy or _version_list == null:
		return
	var lib_name := _selected_library_name()
	var selected: PackedInt32Array = _version_list.get_selected_items()
	if lib_name.is_empty() or selected.is_empty():
		_show_error("Select a level and one of its versions first.")
		return
	var version := int(_version_list.get_item_metadata(selected[0]))
	if not LevelLibrary.restore_version(lib_name, version):
		_show_error("Could not restore version %d of '%s'." % [version, lib_name])
		return
	_refresh_library_list(lib_name)
	var data := LevelLibrary.get_level(lib_name)
	data["level_name"] = lib_name
	_begin_validation(_normalize_level_dict(data), PendingAction.LOAD)


func _on_load_library_pressed() -> void:
	if _is_busy or library_list == null:
		return
	var selected: PackedInt32Array = library_list.get_selected_items()
	if selected.is_empty():
		_show_error("Select a level from the library first.")
		return
	var lib_name := library_list.get_item_text(selected[0])
	var data := LevelLibrary.get_level(lib_name)
	if data.is_empty():
		_show_error("Library level '%s' not found." % lib_name)
		return
	data["level_name"] = lib_name
	_begin_validation(_normalize_level_dict(data), PendingAction.LOAD)


func _on_delete_library_pressed() -> void:
	if _is_busy or library_list == null:
		return
	var selected: PackedInt32Array = library_list.get_selected_items()
	if selected.is_empty():
		_show_error("Select a level from the library first.")
		return
	var lib_name := library_list.get_item_text(selected[0])
	if not LevelLibrary.delete_level(lib_name):
		_show_error("Failed to delete '%s' from library." % lib_name)
		return
	_refresh_library_list()
	_clear_error()


func _warn_transition_targets(data: Dictionary) -> void:
	var missing := LevelData.missing_transition_targets(data, LevelLibrary.list_level_names())
	if not missing.is_empty() and status_label:
		status_label.text = "Warning: Exit targets not in library: %s" % ", ".join(missing)


func _set_busy(busy: bool, status_text: String = "") -> void:
	_is_busy = busy
	if busy:
		_start_busy_watchdog()
	else:
		_busy_gen += 1
	save_button.disabled = busy
	for b in [save_grid_button, save_behaviors_button]:
		if b:
			b.disabled = busy
	cancel_button.disabled = busy
	load_current_button.disabled = busy
	load_template_button.disabled = busy
	upload_button.disabled = busy
	download_button.disabled = busy
	add_object_button.disabled = busy
	add_rule_button.disabled = busy
	if load_library_button:
		load_library_button.disabled = busy
	if delete_library_button:
		delete_library_button.disabled = busy
	if _restore_version_button:
		_restore_version_button.disabled = busy
	if _play_from_start_button:
		_play_from_start_button.disabled = busy
	if _import_button:
		_import_button.disabled = busy
	if _download_dungeon_button:
		_download_dungeon_button.disabled = busy
	if _grid_template_button:
		_grid_template_button.disabled = busy
	status_label.text = status_text
	status_label.visible = not status_text.is_empty()


func _show_error(message: String) -> void:
	error_label.text = message
	error_label.visible = not message.is_empty()
	if _retry_button and message.is_empty():
		_retry_button.visible = false


func _clear_error() -> void:
	_show_error("")

# --- Import many levels / download a dungeon ---

func _build_bundle_ui() -> void:
	var buttons := load_library_button.get_parent()
	if buttons == null:
		return
	_import_button = Button.new()
	_import_button.name = "ImportLevelsButton"
	_import_button.text = "Import scenes (.json / .zip)"
	_import_button.tooltip_text = "Add one or more scene files, or a realm .zip, to your library. You choose what happens when a name already exists."
	_import_button.pressed.connect(_on_import_levels_pressed)
	buttons.add_child(_import_button)
	_download_dungeon_button = Button.new()
	_download_dungeon_button.name = "DownloadDungeonButton"
	_download_dungeon_button.text = "Download realm (.zip)"
	_download_dungeon_button.tooltip_text = "Downloads the selected library scene and every scene linked to it by exits, as one .zip to share."
	_download_dungeon_button.pressed.connect(_on_download_dungeon_pressed)
	buttons.add_child(_download_dungeon_button)

	_import_dialog = FileDialog.new()
	_import_dialog.name = "ImportLevelsDialog"
	_import_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILES
	_import_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_import_dialog.filters = PackedStringArray(["*.json, *.zip ; Scenes and realm zips"])
	_import_dialog.title = "Import scenes"
	_import_dialog.files_selected.connect(_on_import_files_selected)
	add_child(_import_dialog)

	_dungeon_dialog = FileDialog.new()
	_dungeon_dialog.name = "DownloadDungeonDialog"
	_dungeon_dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
	_dungeon_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_dungeon_dialog.filters = PackedStringArray(["*.zip ; Realm zip"])
	_dungeon_dialog.title = "Download realm"
	_dungeon_dialog.file_selected.connect(_on_dungeon_file_selected)
	add_child(_dungeon_dialog)


func _on_import_levels_pressed() -> void:
	if _is_busy:
		return
	_clear_error()
	if OS.has_feature("web"):
		_web_pick_cb = Bundle.web_pick_files(_on_web_import_payload)
	else:
		_import_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
		_import_dialog.popup_centered_ratio(0.6)


func _on_web_import_payload(args: Array) -> void:
	if args.is_empty():
		return
	import_files(Bundle.files_from_web_payload(str(args[0])))


func _on_import_files_selected(paths: PackedStringArray) -> void:
	var files: Array = []
	for path in paths:
		files.append({"name": path.get_file(), "bytes": FileAccess.get_file_as_bytes(path)})
	import_files(files)


## Parses the files, then imports right away or asks about name conflicts first.
func import_files(files: Array) -> void:
	var parsed := Bundle.levels_from_files(files)
	_pending_import_levels = parsed["levels"]
	_pending_import_errors = parsed["errors"]
	if _pending_import_levels.is_empty():
		_show_error("Nothing imported. %s" % " ".join(_pending_import_errors))
		return
	var plan := Bundle.plan_import(_pending_import_levels, LevelLibrary.list_level_names())
	var clashes := Bundle.conflicts(plan)
	if clashes.is_empty():
		_finish_import({})
	else:
		_ask_import_conflicts(clashes)


func _ask_import_conflicts(clashes: Array[String]) -> void:
	if _conflict_dialog:
		_conflict_dialog.queue_free()
	_pending_import_choices = {}
	_conflict_dialog = ConfirmationDialog.new()
	_conflict_dialog.name = "ImportConflictDialog"
	_conflict_dialog.title = "Some scenes already exist"
	_conflict_dialog.ok_button_text = "Import"
	_conflict_dialog.cancel_button_text = "Cancel import"
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 6)
	var intro := Label.new()
	intro.text = "These scenes are already in your library. Choose what to do with each one.\nOverwrite keeps the old copy in the scene's version history. New scenes are always added."
	intro.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	intro.custom_minimum_size = Vector2(460, 0)
	box.add_child(intro)
	var all_row := HBoxContainer.new()
	var all_over := Button.new()
	all_over.text = "Overwrite all"
	var all_skip := Button.new()
	all_skip.text = "Skip all"
	all_row.add_child(all_over)
	all_row.add_child(all_skip)
	box.add_child(all_row)
	for n in clashes:
		var row := HBoxContainer.new()
		var lbl := Label.new()
		lbl.text = n
		lbl.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		var opt := OptionButton.new()
		opt.add_item("Overwrite (new version)")
		opt.add_item("Skip")
		opt.select(1)
		row.add_child(lbl)
		row.add_child(opt)
		box.add_child(row)
		_pending_import_choices[n] = opt
	all_over.pressed.connect(func() -> void: _set_all_import_choices(0))
	all_skip.pressed.connect(func() -> void: _set_all_import_choices(1))
	_conflict_dialog.add_child(box)
	_conflict_dialog.confirmed.connect(_on_import_conflicts_confirmed)
	_conflict_dialog.canceled.connect(_on_import_conflicts_canceled)
	add_child(_conflict_dialog)
	_conflict_dialog.popup_centered()


func _set_all_import_choices(index: int) -> void:
	for n in _pending_import_choices.keys():
		(_pending_import_choices[n] as OptionButton).select(index)


func _on_import_conflicts_confirmed() -> void:
	var decisions := {}
	for n in _pending_import_choices.keys():
		var opt: OptionButton = _pending_import_choices[n]
		decisions[n] = Bundle.DECISION_OVERWRITE if opt.selected == 0 else Bundle.DECISION_SKIP
	_finish_import(decisions)


func _on_import_conflicts_canceled() -> void:
	_pending_import_levels = []
	_pending_import_errors = []
	_pending_import_choices = {}
	if status_label:
		status_label.text = "Import canceled."
		status_label.visible = true


## `decisions`: level name -> Bundle.DECISION_OVERWRITE / DECISION_SKIP for name conflicts.
func _finish_import(decisions: Dictionary) -> void:
	var result := Bundle.apply_import(
		_pending_import_levels,
		LevelLibrary.list_level_names(),
		decisions,
		func(n: String, data: Dictionary) -> bool: return LevelLibrary.save_level(n, data, "imported"),
	)
	var summary := Bundle.import_summary(result, _pending_import_errors)
	_pending_import_levels = []
	_pending_import_errors = []
	_pending_import_choices = {}
	var imported: Array = result.get("imported", [])
	_refresh_library_list(str(imported[0]) if not imported.is_empty() else "")
	_refresh_start_options()
	if status_label:
		status_label.text = summary
		status_label.visible = true


func _on_download_dungeon_pressed() -> void:
	if _is_busy:
		return
	_clear_error()
	var start := _selected_library_name()
	if start.is_empty():
		var current := level_name_edit.text.strip_edges()
		if not LevelLibrary.get_level(current).is_empty():
			start = current
	if start.is_empty():
		_show_error("Select a scene from the library first (save this scene to add it).")
		return
	var levels := {}
	for n in LevelLibrary.list_level_names():
		levels[n] = LevelLibrary.get_level(n)
	var names := Bundle.dungeon_of(start, levels)
	var picked := {}
	for n in names:
		picked[n] = levels[n]
	var bytes := Bundle.zip_bytes(picked)
	if bytes.is_empty():
		_show_error("Could not build the realm zip.")
		return
	var file_name := Bundle.dungeon_zip_name(start)
	if status_label:
		status_label.text = "Realm zip: %d scene%s (%s)." % [names.size(), "" if names.size() == 1 else "s", ", ".join(names)]
		status_label.visible = true
	if OS.has_feature("web"):
		Bundle.web_download_bytes(file_name, bytes)
	else:
		_pending_zip_bytes = bytes
		_dungeon_dialog.current_dir = OS.get_system_dir(OS.SYSTEM_DIR_DOWNLOADS)
		_dungeon_dialog.current_file = file_name
		_dungeon_dialog.popup_centered_ratio(0.6)


func _on_dungeon_file_selected(path: String) -> void:
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		_show_error("Cannot write file: %s" % path)
		return
	file.store_buffer(_pending_zip_bytes)
	file.close()
	_pending_zip_bytes = PackedByteArray()


# --- Sprite previews (button clicks only; see core/sprites/preview.py) ---

func _build_sprite_row(card: VBoxContainer) -> HBoxContainer:
	card.set_meta("sprite_versions", [])
	card.set_meta("sprite_index", -1)
	var row := HBoxContainer.new()
	row.name = "SpriteRow"
	row.add_theme_constant_override("separation", 10)
	var frame := PanelContainer.new()
	frame.custom_minimum_size = Vector2(104, 104)
	var thumb := TextureRect.new()
	thumb.name = "SpriteThumb"
	thumb.custom_minimum_size = Vector2(96, 96)
	thumb.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	thumb.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	LanczosSprites.attach(thumb)
	thumb.tooltip_text = "Click to see it bigger."
	thumb.mouse_filter = Control.MOUSE_FILTER_STOP
	thumb.gui_input.connect(func(ev: InputEvent) -> void:
		if ev is InputEventMouseButton and ev.pressed and ev.button_index == MOUSE_BUTTON_LEFT:
			_show_big_sprite(card))
	var placeholder := Label.new()
	placeholder.name = "SpritePlaceholder"
	placeholder.text = "no sprite\nyet"
	placeholder.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	placeholder.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	placeholder.add_theme_color_override("font_color", Color(0.6, 0.6, 0.65))
	placeholder.mouse_filter = Control.MOUSE_FILTER_IGNORE
	frame.add_child(thumb)
	frame.add_child(placeholder)
	row.add_child(frame)

	var side := VBoxContainer.new()
	side.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var buttons := HBoxContainer.new()
	var fetch_btn := Button.new()
	fetch_btn.name = "FetchSpriteButton"
	fetch_btn.text = "Fetch sprite"
	fetch_btn.tooltip_text = "Gets the sprite for this look: the one drawn before if there is one, otherwise a new drawing."
	fetch_btn.pressed.connect(func() -> void: request_sprite(card, false))
	var show_btn := Button.new()
	show_btn.name = "ShowSpriteButton"
	show_btn.text = "Show sprite"
	show_btn.tooltip_text = "Opens a larger view of the sprite (same as clicking the picture)."
	show_btn.pressed.connect(func() -> void: _show_big_sprite(card))
	var new_btn := Button.new()
	new_btn.name = "NewSpriteButton"
	new_btn.text = "Draw a new version"
	new_btn.tooltip_text = "Draws a fresh sprite for this look. Your pick is saved with the level, so players see it."
	new_btn.pressed.connect(func() -> void: request_sprite(card, true))
	var prev_btn := Button.new()
	prev_btn.name = "PrevSpriteButton"
	prev_btn.text = "\u25C0"
	prev_btn.tooltip_text = "Previous version"
	prev_btn.pressed.connect(func() -> void: _step_sprite_version(card, -1))
	var next_btn := Button.new()
	next_btn.name = "NextSpriteButton"
	next_btn.text = "\u25B6"
	next_btn.tooltip_text = "Next version"
	next_btn.pressed.connect(func() -> void: _step_sprite_version(card, 1))
	for b in [fetch_btn, show_btn, new_btn, prev_btn, next_btn]:
		buttons.add_child(b)
	side.add_child(buttons)
	var note := Label.new()
	note.name = "SpriteNote"
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.add_theme_color_override("font_color", Color(0.75, 0.78, 0.85))
	note.text = "No sprite shown yet. Nothing is drawn until you press a button."
	side.add_child(note)
	row.add_child(side)
	_refresh_sprite_row(card)
	return row


func _card_for_object(obj_name: String) -> VBoxContainer:
	for card in _object_cards():
		var name_edit: LineEdit = card.get_child(0).get_node_or_null("NameEdit")
		if name_edit and str(name_edit.get_meta("committed_name", name_edit.text)) == obj_name:
			return card
	return null


func _card_name(card: VBoxContainer) -> String:
	var name_edit: LineEdit = card.get_child(0).get_node("NameEdit")
	return str(name_edit.get_meta("committed_name", name_edit.text)).strip_edges()


## Asks the server for this card's sprite. Called only from the card's buttons.
func request_sprite(card: VBoxContainer, regenerate: bool) -> void:
	var sprite_edit: TextEdit = card.get_node("SpriteEdit")
	var desc := sprite_edit.text.strip_edges()
	var note: Label = card.find_child("SpriteNote", true, false)
	if desc.is_empty():
		note.text = "Write what it looks like first (the Looks box above)."
		return
	if _backend == null or not _backend.has_method("request_sprite_preview"):
		note.text = "Sprite previews need the game server."
		return
	_commit_object_rename(card)
	var extra: Dictionary = card.get_meta("extra_fields", {})
	card.set_meta("sprite_busy", true)
	_refresh_sprite_row(card)
	note.text = "Drawing a new version... (usually 10-30 seconds)" if regenerate else "Fetching the sprite... (a new drawing takes 10-30 seconds)"
	_backend.request_sprite_preview(_card_name(card), desc, regenerate, str(extra.get("sprite_id", "")), false, sprite_style_edit.text.strip_edges(), _card_fill_cell(card))


static func _image_from_b64(b64: String) -> Image:
	var img := Image.new()
	if b64.is_empty() or img.load_png_from_buffer(Marshalls.base64_to_raw(b64)) != OK:
		return null
	return img


func _on_sprite_preview_received(obj_name: String, data: Dictionary) -> void:
	var card := _card_for_object(obj_name)
	if card == null:
		return
	card.set_meta("sprite_busy", false)
	var big := _image_from_b64(str(data.get("image_png_b64", "")))
	var small := _image_from_b64(str(data.get("thumb_png_b64", "")))
	if big == null:
		_refresh_sprite_row(card)
		return
	var sprite_desc: String = (card.get_node("SpriteEdit") as TextEdit).text.strip_edges()
	var versions: Array = card.get_meta("sprite_versions", [])
	var sid := str(data.get("sprite_id", ""))
	var existing := -1
	for i in versions.size():
		if versions[i]["sprite_id"] == sid and versions[i]["for"] == sprite_desc:
			existing = i
	if existing >= 0:
		versions[existing]["big"] = ImageTexture.create_from_image(big)
		versions[existing]["full"] = true
	else:
		versions.append({"sprite_id": sid, "big": ImageTexture.create_from_image(big), "small": small, "for": sprite_desc, "source": str(data.get("source", "")), "full": true})
		existing = versions.size() - 1
	card.set_meta("sprite_versions", versions)
	_select_sprite_version(card, existing)
	card.set_meta("big_pending", false)
	_update_big_sprite(card)


func _on_sprite_preview_failed(obj_name: String, message: String, _limit_reached: bool) -> void:
	var card := _card_for_object(obj_name)
	if card == null:
		return
	if bool(card.get_meta("big_pending", false)):
		# Only the large view asked: keep the card as it is and say so in the view.
		card.set_meta("big_pending", false)
		_update_big_sprite(card, "Full-size sprite not available right now; showing the small one.")
		return
	card.set_meta("sprite_busy", false)
	_refresh_sprite_row(card)
	var note: Label = card.find_child("SpriteNote", true, false)
	note.text = message


func _on_cached_sprites_received(sprites: Dictionary) -> void:
	for obj_name in sprites.keys():
		var img := _image_from_b64(str(sprites[obj_name].get("thumb_png_b64", "")))
		if img == null:
			continue
		sprite_thumbs[obj_name] = img
		var card := _card_for_object(str(obj_name))
		if card == null or not (card.get_meta("sprite_versions", []) as Array).is_empty():
			continue
		var extra: Dictionary = card.get_meta("extra_fields", {})
		var source := str(sprites[obj_name].get("source", ""))
		var sprite_desc: String = (card.get_node("SpriteEdit") as TextEdit).text.strip_edges()
		card.set_meta("sprite_versions", [{"sprite_id": str(extra.get("sprite_id", "")) if source == "pick" else "", "big": ImageTexture.create_from_image(img), "small": img, "for": sprite_desc, "source": source}])
		card.set_meta("sprite_index", 0)
		_refresh_sprite_row(card)
	sprite_thumbs_changed.emit()


func _card_fill_cell(card: VBoxContainer) -> bool:
	var fill_check: CheckBox = card.find_child("FillCellCheck", true, false)
	if fill_check:
		return fill_check.button_pressed
	return GridRenderer.fills_cell(card.get_meta("extra_fields", {}))


func _request_cached_sprites() -> void:
	if _backend == null or not _backend.has_method("fetch_cached_sprites"):
		return
	var objects := {}
	for card in _object_cards():
		var obj_name := _card_name(card)
		var desc: String = (card.get_node("SpriteEdit") as TextEdit).text.strip_edges()
		if obj_name.is_empty() or desc.is_empty():
			continue
		var entry := {"sprite_description": desc}
		var extra: Dictionary = card.get_meta("extra_fields", {})
		if extra.has("sprite_id"):
			entry["sprite_id"] = extra["sprite_id"]
		# fill_cell sprites are cached separately (full-bleed tile), so send the card's current setting.
		entry["fill_cell"] = _card_fill_cell(card)
		objects[obj_name] = entry
	if not objects.is_empty():
		_backend.fetch_cached_sprites(objects)


func _step_sprite_version(card: VBoxContainer, delta: int) -> void:
	var versions: Array = card.get_meta("sprite_versions", [])
	if versions.is_empty():
		return
	var idx := clampi(int(card.get_meta("sprite_index", 0)) + delta, 0, versions.size() - 1)
	_select_sprite_version(card, idx)


## Makes version `idx` the one saved with the level (its sprite_id) and shown everywhere.
func _select_sprite_version(card: VBoxContainer, idx: int) -> void:
	var versions: Array = card.get_meta("sprite_versions", [])
	if idx < 0 or idx >= versions.size():
		return
	card.set_meta("sprite_index", idx)
	var v: Dictionary = versions[idx]
	var extra: Dictionary = card.get_meta("extra_fields", {})
	if str(v["sprite_id"]).is_empty():
		extra.erase("sprite_id")
	else:
		extra["sprite_id"] = v["sprite_id"]
	card.set_meta("extra_fields", extra)
	if v.get("small") is Image:
		sprite_thumbs[_card_name(card)] = v["small"]
	_refresh_sprite_row(card)
	sprite_thumbs_changed.emit()


func _on_sprite_description_edited(card: VBoxContainer) -> void:
	_refresh_sprite_row(card)


func _refresh_sprite_row(card: VBoxContainer) -> void:
	var thumb: TextureRect = card.find_child("SpriteThumb", true, false)
	if thumb == null:
		return
	var placeholder: Label = card.find_child("SpritePlaceholder", true, false)
	var note: Label = card.find_child("SpriteNote", true, false)
	var versions: Array = card.get_meta("sprite_versions", [])
	var idx := int(card.get_meta("sprite_index", -1))
	var busy := bool(card.get_meta("sprite_busy", false))
	for b in ["ShowSpriteButton", "NewSpriteButton"]:
		(card.find_child(b, true, false) as Button).disabled = busy
	(card.find_child("PrevSpriteButton", true, false) as Button).disabled = busy or idx <= 0
	(card.find_child("NextSpriteButton", true, false) as Button).disabled = busy or idx < 0 or idx >= versions.size() - 1
	if idx < 0 or idx >= versions.size():
		thumb.texture = null
		placeholder.visible = true
		return
	var v: Dictionary = versions[idx]
	thumb.texture = v["big"]
	placeholder.visible = false
	if busy:
		return
	var current_desc: String = (card.get_node("SpriteEdit") as TextEdit).text.strip_edges()
	if current_desc != str(v.get("for", current_desc)):
		note.text = "The look changed since this sprite was drawn, so players will get a new one. Press Fetch sprite to see it."
	elif str(v["sprite_id"]).is_empty():
		note.text = "This is the shared sprite for this look (version %d of %d). Draw a new version if you want a different one." % [idx + 1, versions.size()]
	else:
		note.text = "Players will see this version (%d of %d). Use the arrows to pick another one." % [idx + 1, versions.size()]


const BIG_SPRITE_PX := 256  # same size as the in-game hover preview


## The large view: the 256x256 version of the current sprite, like the game's sprite zoom.
## A card that only has the small (64 px) cached sprite asks the server for the existing 256 px
## image (existing_only: never draws, never charged) and shows the small one until it arrives.
func _show_big_sprite(card: VBoxContainer) -> void:
	var thumb: TextureRect = card.find_child("SpriteThumb", true, false)
	if thumb == null or thumb.texture == null:
		return
	var old = card.get_meta("big_dialog", null)
	if old != null and is_instance_valid(old):
		old.queue_free()
	var dialog := AcceptDialog.new()
	dialog.name = "BigSpriteDialog"
	dialog.title = _card_name(card)
	var box := VBoxContainer.new()
	var frame := PanelContainer.new()
	var bg := StyleBoxFlat.new()
	bg.bg_color = Color(0.1, 0.1, 0.12)
	frame.add_theme_stylebox_override("panel", bg)
	var big := TextureRect.new()
	big.name = "BigSprite"
	big.custom_minimum_size = Vector2(BIG_SPRITE_PX, BIG_SPRITE_PX)
	big.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	big.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	var big_fill: CheckBox = card.find_child("FillCellCheck", true, false)
	LanczosSprites.attach(big, big_fill != null and big_fill.button_pressed)
	card.set_meta("big_dialog", dialog)
	big.texture = _big_texture(card, thumb.texture)
	frame.add_child(big)
	box.add_child(frame)
	var note := Label.new()
	note.name = "BigSpriteNote"
	note.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	box.add_child(note)
	dialog.add_child(box)
	dialog.confirmed.connect(dialog.queue_free)
	dialog.canceled.connect(dialog.queue_free)
	add_child(dialog)
	card.set_meta("big_dialog", dialog)
	dialog.popup_centered()

	var versions: Array = card.get_meta("sprite_versions", [])
	var idx: int = card.get_meta("sprite_index", -1)
	var full := idx >= 0 and idx < versions.size() and bool(versions[idx].get("full", false))
	if full:
		return
	var desc: String = (card.get_node("SpriteEdit") as TextEdit).text.strip_edges()
	if desc.is_empty() or _backend == null or not _backend.has_method("request_sprite_preview"):
		return
	note.text = "Loading the full-size sprite…"
	card.set_meta("big_pending", true)
	var sid := str(versions[idx].get("sprite_id", "")) if idx >= 0 and idx < versions.size() else ""
	_backend.request_sprite_preview(_card_name(card), desc, false, sid, true, "", _card_fill_cell(card))


func _update_big_sprite(card: VBoxContainer, note_text: String = "") -> void:
	var dialog = card.get_meta("big_dialog", null)
	if dialog == null or not is_instance_valid(dialog):
		return
	var big: TextureRect = dialog.find_child("BigSprite", true, false)
	var thumb: TextureRect = card.find_child("SpriteThumb", true, false)
	if big and thumb:
		big.texture = _big_texture(card, thumb.texture)
	var note: Label = dialog.find_child("BigSpriteNote", true, false)
	if note:
		note.text = note_text


## What the large view shows: the sprite as the map draws it (scaled to cover the tile when fill_cell is ticked).
func _big_texture(card: VBoxContainer, tex: Texture2D) -> Texture2D:
	var fill_check: CheckBox = card.find_child("FillCellCheck", true, false)
	tex = LanczosSprites.source_of(tex)
	var fill := tex != null and fill_check != null and fill_check.button_pressed
	var dialog = card.get_meta("big_dialog", null)
	if dialog != null and is_instance_valid(dialog):
		var big: TextureRect = dialog.find_child("BigSprite", true, false)
		if big != null:
			LanczosSprites.attach(big, fill)
	return tex


## Redraws an open large view after the fill_cell box is toggled (its note stays).
func _refresh_big_sprite_texture(card: VBoxContainer) -> void:
	var dialog = card.get_meta("big_dialog") if card.has_meta("big_dialog") else null
	if dialog == null or not is_instance_valid(dialog):
		return
	var big: TextureRect = dialog.find_child("BigSprite", true, false)
	var thumb: TextureRect = card.find_child("SpriteThumb", true, false)
	if big and thumb:
		big.texture = _big_texture(card, thumb.texture)


# --- Grid tab: drawn room, tile inspector, palette ---

func _build_grid_ui() -> void:
	var page := _tab_pages[Tab.GRID]
	var section: Node = page.get_node("GridSection")
	var grid_title: Label = section.get_node_or_null("GridTitle")
	if grid_title:
		grid_title.text = "Grid as text (advanced)"

	var top := HBoxContainer.new()
	top.name = "GridToolbar"
	top.add_theme_constant_override("separation", 12)
	var tpl_btn := Button.new()
	tpl_btn.name = "GridLoadTemplateButton"
	tpl_btn.text = "Load template"
	tpl_btn.tooltip_text = "Start from the standard room and rules."
	tpl_btn.pressed.connect(_on_load_template_pressed)
	top.add_child(tpl_btn)
	_grid_template_button = tpl_btn
	var assistant_btn := Button.new()
	assistant_btn.name = "AskAssistantButton"
	assistant_btn.text = "Or just tell the assistant what you want…"
	assistant_btn.tooltip_text = "Opens the Smart Assistant with this level as it is now (unsaved edits included)."
	assistant_btn.add_theme_color_override("font_color", Color(0.55, 1.0, 0.6))
	assistant_btn.pressed.connect(_on_ask_assistant_pressed)
	top.add_child(assistant_btn)
	page.add_child(top)
	page.move_child(top, section.get_index())
	var to_levels := LinkButton.new()
	to_levels.name = "GoToLevelsLink"
	to_levels.text = "Save, upload, download and manage scenes in the Scenes tab →"
	to_levels.underline = LinkButton.UNDERLINE_MODE_ALWAYS
	to_levels.pressed.connect(func() -> void: tabs.current_tab = Tab.LEVELS)
	page.add_child(to_levels)
	page.move_child(to_levels, section.get_index())

	var tools_row := _build_grid_tools()
	page.add_child(tools_row)
	page.move_child(tools_row, section.get_index())

	var body := HBoxContainer.new()
	body.name = "GridBody"
	body.add_theme_constant_override("separation", 16)
	page.add_child(body)
	page.move_child(body, section.get_index())

	var left := VBoxContainer.new()
	left.name = "RoomColumn"
	body.add_child(left)
	left.add_child(_section_heading("Scene (right-click erases top, Alt+click picks)"))
	grid_view = EditorGridView.new()
	grid_view.name = "GridView"
	grid_view.max_width = 640.0
	grid_view.mouse_filter = Control.MOUSE_FILTER_STOP
	grid_view.tooltip_text = " "
	grid_view.cell_clicked.connect(_on_grid_cell_clicked)
	grid_view.object_dropped.connect(_on_grid_object_dropped)
	grid_view.cell_dragged.connect(_on_grid_cell_dragged)
	grid_view.drag_released.connect(_on_grid_drag_released)
	grid_view.cell_right_clicked.connect(_on_grid_cell_right_clicked)
	left.add_child(grid_view)

	var right := VBoxContainer.new()
	right.name = "SideColumn"
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	right.add_theme_constant_override("separation", 8)
	body.add_child(right)
	right.add_child(_section_heading("Selected tile"))
	tile_inspector = VBoxContainer.new()
	tile_inspector.name = "TileInspector"
	right.add_child(tile_inspector)
	right.add_child(HSeparator.new())
	right.add_child(_section_heading("Palette (objects on the map)"))
	_placing_label = Label.new()
	_placing_label.name = "PlacingLabel"
	_placing_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	right.add_child(_placing_label)
	palette_container = HFlowContainer.new()
	palette_container.name = "Palette"
	palette_container.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	palette_container.size_flags_vertical = Control.SIZE_EXPAND_FILL
	palette_container.custom_minimum_size = Vector2(0, 160)
	# Clicks on empty palette space (not on an item) stop placing.
	palette_container.mouse_filter = Control.MOUSE_FILTER_STOP
	palette_container.gui_input.connect(_on_palette_gui_input)
	right.add_child(palette_container)
	_update_placing_label()

	_grid_text_toggle = CheckButton.new()
	_grid_text_toggle.name = "GridTextToggle"
	_grid_text_toggle.text = "Edit as text (advanced)"
	_grid_text_toggle.toggled.connect(func(on: bool) -> void: section.visible = on)
	page.add_child(_grid_text_toggle)
	page.move_child(_grid_text_toggle, section.get_index())
	section.visible = false

	tabs.tab_changed.connect(func(t: int) -> void:
		if t == Tab.GRID:
			refresh_grid_tab())
	sprite_thumbs_changed.connect(func() -> void:
		_thumb_textures.clear()
		_queue_grid_refresh())
	refresh_grid_tab()


func _queue_grid_refresh() -> void:
	if _grid_refresh_queued or grid_view == null:
		return
	_grid_refresh_queued = true
	refresh_grid_tab.call_deferred()


## Light snapshot of the cards (no validation): name -> {z_index, in_grid, state, sprite_description}.
func _objects_snapshot() -> Dictionary:
	var out := {}
	for card in _object_cards():
		var header: Node = card.get_child(0) if card.get_child_count() > 0 else null
		var name_edit: LineEdit = header.get_node_or_null("NameEdit") if header else null
		if name_edit == null or name_edit.text.strip_edges().is_empty():
			continue
		var z_spin: SpinBox = card.find_child("ZIndexSpin", true, false)
		var in_grid_check: CheckBox = card.find_child("InGridCheck", true, false)
		var state_edit: TextEdit = card.get_node_or_null("StateEdit")
		var sprite_edit: TextEdit = card.get_node_or_null("SpriteEdit")
		var fill_check: CheckBox = card.find_child("FillCellCheck", true, false)
		out[name_edit.text.strip_edges()] = {
			"z_index": int(z_spin.value) if z_spin else 100,
			"in_grid": in_grid_check.button_pressed if in_grid_check else true,
			"fill_cell": fill_check.button_pressed if fill_check else false,
			"state": state_edit.text if state_edit else "",
			"sprite_description": sprite_edit.text if sprite_edit else "",
		}
	return out


func _thumb_texture(obj_name: String) -> Texture2D:
	if _thumb_textures.has(obj_name):
		return _thumb_textures[obj_name]
	var img: Image = sprite_thumbs.get(obj_name)
	if img == null:
		return null
	var tex := ImageTexture.create_from_image(img)
	_thumb_textures[obj_name] = tex
	return tex


func refresh_grid_tab() -> void:
	_grid_refresh_queued = false
	if grid_view == null:
		return
	var objects := _objects_snapshot()
	var textures := {}
	for obj_name in objects.keys():
		var tex := _thumb_texture(obj_name)
		if tex:
			textures[obj_name] = tex
	var grid := _grid_get()
	if focused_cell.x >= grid.size() or (focused_cell.x >= 0 and focused_cell.y >= (grid[focused_cell.x] as Array).size()):
		focused_cell = Vector2i(-1, -1)
	grid_view.selected = focused_cell
	grid_view.set_data(grid, objects, textures)
	_refresh_palette(objects)
	_refresh_tile_inspector(objects)
	_refresh_replace_options(grid, objects)
	_update_history_buttons()


func _refresh_palette(objects: Dictionary) -> void:
	for child in palette_container.get_children():
		palette_container.remove_child(child)
		child.queue_free()
	var names: Array = []
	for obj_name in objects.keys():
		if bool(objects[obj_name]["in_grid"]):
			names.append(obj_name)
	if not names.has(palette_brush):
		palette_brush = ""
	_update_placing_label()
	if names.is_empty():
		var none := Label.new()
		none.text = "No objects are on the map yet. Add one in the Objects tab."
		palette_container.add_child(none)
		return
	for obj_name in names:
		var o: Dictionary = objects[obj_name]
		var state_text := str(o["state"]).strip_edges()
		if state_text.length() > 140:
			state_text = state_text.substr(0, 140) + "…"
		var info := "%s\nLayer (z_index): %d\nState: %s\nLooks like: %s" % [
			obj_name, int(o["z_index"]), state_text if state_text != "" else "(none)",
			str(o["sprite_description"]).strip_edges().substr(0, 140)]
		var item: Button = EditorPaletteItem.new()
		item.setup(obj_name, _thumb_texture(obj_name), info)
		item.text = "%s\nz %d" % [obj_name, int(o["z_index"])]
		item.button_pressed = obj_name == palette_brush
		item.toggled.connect(func(on: bool) -> void: _set_palette_brush(obj_name if on else ""))
		palette_container.add_child(item)


func _set_palette_brush(obj_name: String) -> void:
	palette_brush = obj_name
	for item in palette_container.get_children():
		if item is Button and "obj_name" in item:
			item.set_pressed_no_signal(item.obj_name == obj_name)
	_update_placing_label()


## No palette object selected: clicking a tile only shows what is on it.
func clear_palette_brush() -> void:
	_set_palette_brush("")


func _update_placing_label() -> void:
	if _placing_label == null:
		return
	var what := palette_brush if palette_brush != "" else "the palette object"
	if grid_tool == GridTool.PICK:
		_placing_label.text = "Pick: click a tile to use its top object."
		_placing_label.add_theme_color_override("font_color", Color(1.0, 0.85, 0.35))
	elif grid_tool == GridTool.RECT:
		_placing_label.text = "Rect: drag across tiles to add %s (Shift replaces their contents; Esc to stop)." % what
		_placing_label.add_theme_color_override("font_color", Color(1.0, 0.85, 0.35))
	elif grid_tool == GridTool.FILL:
		_placing_label.text = "Fill: click a tile to turn its matching area into %s (Esc to stop)." % what
		_placing_label.add_theme_color_override("font_color", Color(1.0, 0.85, 0.35))
	elif grid_tool == GridTool.REPLACE:
		_placing_label.text = "Replace: click or drag to make tiles just %s (Esc to stop)." % what
		_placing_label.add_theme_color_override("font_color", Color(1.0, 0.85, 0.35))
	elif grid_tool == GridTool.INSPECT:
		_placing_label.text = "Inspect: click a tile to see and edit its layers."
		_placing_label.remove_theme_color_override("font_color")
	elif palette_brush != "":
		_placing_label.text = "Placing: %s (click empty palette space or Esc to stop)" % palette_brush
		_placing_label.add_theme_color_override("font_color", Color(1.0, 0.85, 0.35))
	else:
		_placing_label.text = "Click a tile to see what is on it. Pick an object below to place it."
		_placing_label.remove_theme_color_override("font_color")


func _on_palette_gui_input(ev: InputEvent) -> void:
	if ev is InputEventMouseButton and ev.pressed and ev.button_index == MOUSE_BUTTON_LEFT:
		if palette_brush != "":
			clear_palette_brush()
			palette_container.accept_event()


## Grid tab keys. Text fields handle their own Ctrl+Z first, so these only fire elsewhere.
func _unhandled_key_input(ev: InputEvent) -> void:
	if not visible or tabs == null or tabs.current_tab != Tab.GRID:
		return
	if not (ev is InputEventKey and ev.pressed):
		return
	var key := ev as InputEventKey
	if key.is_command_or_control_pressed() and not key.alt_pressed and (key.keycode == KEY_Z or key.keycode == KEY_Y):
		if key.keycode == KEY_Y or key.shift_pressed:
			grid_redo()
		else:
			grid_undo()
		get_viewport().set_input_as_handled()
		return
	if key.echo or key.keycode != KEY_ESCAPE:
		return
	if palette_brush != "" or _rect_anchor.x >= 0:
		_cancel_rect()
		clear_palette_brush()
		get_viewport().set_input_as_handled()

func _refresh_tile_inspector(objects: Dictionary) -> void:
	for child in tile_inspector.get_children():
		tile_inspector.remove_child(child)
		child.queue_free()
	if focused_cell.x < 0:
		var hint := Label.new()
		hint.name = "TileHint"
		hint.text = "Click a tile in the scene to see what is on it."
		tile_inspector.add_child(hint)
		return
	var where := Label.new()
	where.name = "TileTitle"
	where.text = "Row %d, column %d (top layer first)" % [focused_cell.x, focused_cell.y]
	tile_inspector.add_child(where)
	var layers := GridRenderer.sorted_layers(_tile_text(focused_cell), objects)
	layers.reverse()
	if layers.is_empty():
		var empty := Label.new()
		empty.text = "This tile is empty."
		tile_inspector.add_child(empty)
	for layer_name in layers:
		var row := HBoxContainer.new()
		row.name = "Layer_" + layer_name
		var icon := TextureRect.new()
		icon.custom_minimum_size = Vector2(32, 32)
		icon.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		icon.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
		LanczosSprites.attach(icon)
		icon.texture = _thumb_texture(layer_name)
		if icon.texture == null:
			icon.texture = EditorPaletteItem._placeholder_icon(layer_name)
		row.add_child(icon)
		var lbl := Label.new()
		lbl.text = layer_name if objects.has(layer_name) else "%s (not in Objects!)" % layer_name
		lbl.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		row.add_child(lbl)
		var remove := Button.new()
		remove.name = "RemoveLayer"
		remove.text = "Remove"
		remove.pressed.connect(func() -> void: remove_from_tile(focused_cell.x, focused_cell.y, layer_name))
		row.add_child(remove)
		tile_inspector.add_child(row)


# --- Grid tools: Inspect / Brush / Replace / Rect / Fill / Pick, Undo/Redo, Resize, Wall border ---

func _build_grid_tools() -> Control:
	var box := VBoxContainer.new()
	box.name = "GridTools"
	box.add_theme_constant_override("separation", 6)

	var tools := HFlowContainer.new()
	tools.name = "GridToolButtons"
	var tools_label := Label.new()
	tools_label.text = "Tools:"
	tools.add_child(tools_label)
	var group := ButtonGroup.new()
	_tool_buttons.clear()
	for i in GRID_TOOL_INFO.size():
		var b := Button.new()
		b.name = "Tool_" + str(GRID_TOOL_INFO[i][0])
		b.text = GRID_TOOL_INFO[i][0]
		b.tooltip_text = GRID_TOOL_INFO[i][1]
		b.toggle_mode = true
		b.button_group = group
		b.button_pressed = i == grid_tool
		b.pressed.connect(set_grid_tool.bind(i))
		tools.add_child(b)
		_tool_buttons.append(b)
	tools.add_child(VSeparator.new())
	_undo_button = Button.new()
	_undo_button.name = "GridUndoButton"
	_undo_button.tooltip_text = "Ctrl+Z (up to %d steps)" % GridTools.HISTORY_LIMIT
	_undo_button.pressed.connect(grid_undo)
	tools.add_child(_undo_button)
	_redo_button = Button.new()
	_redo_button.name = "GridRedoButton"
	_redo_button.tooltip_text = "Ctrl+Y / Ctrl+Shift+Z"
	_redo_button.pressed.connect(grid_redo)
	tools.add_child(_redo_button)
	tools.add_child(VSeparator.new())
	var rows_label := Label.new()
	rows_label.text = "Rows:"
	tools.add_child(rows_label)
	_rows_spin = _make_size_spin("GridRowsSpin")
	tools.add_child(_rows_spin)
	var cols_label := Label.new()
	cols_label.text = "Cols:"
	tools.add_child(cols_label)
	_cols_spin = _make_size_spin("GridColsSpin")
	tools.add_child(_cols_spin)
	var resize_btn := Button.new()
	resize_btn.name = "GridResizeButton"
	resize_btn.text = "Resize"
	resize_btn.tooltip_text = "Resize grid (1 to %d per side; tiles that fit are kept; new tiles use the palette object or Floor)" % GridTools.MAX_SIZE
	resize_btn.pressed.connect(func() -> void: resize_grid(int(_rows_spin.value), int(_cols_spin.value)))
	tools.add_child(resize_btn)
	var border := Button.new()
	border.name = "AddWallBorderButton"
	border.text = "Add Wall Border"
	border.tooltip_text = "Fill outer perimeter cells with Wall"
	border.pressed.connect(add_wall_border)
	tools.add_child(border)
	box.add_child(tools)

	var replace := HFlowContainer.new()
	replace.name = "GridReplaceRow"
	var replace_label := Label.new()
	replace_label.text = "Replace everywhere:"
	replace.add_child(replace_label)
	_replace_from = OptionButton.new()
	_replace_from.name = "ReplaceFrom"
	_replace_from.tooltip_text = "Object to swap out on every tile of this scene."
	replace.add_child(_replace_from)
	var with_label := Label.new()
	with_label.text = "with"
	replace.add_child(with_label)
	_replace_to = OptionButton.new()
	_replace_to.name = "ReplaceTo"
	_replace_to.tooltip_text = "Object to put in its place (or remove it)."
	replace.add_child(_replace_to)
	var replace_btn := Button.new()
	replace_btn.name = "ReplaceAllButton"
	replace_btn.text = "Replace all"
	replace_btn.pressed.connect(func() -> void: replace_all(_option_text(_replace_from), _option_text(_replace_to)))
	replace.add_child(replace_btn)
	box.add_child(replace)
	_sync_resize_spins()
	_update_history_buttons()
	return box


func _make_size_spin(spin_name: String) -> SpinBox:
	var spin := SpinBox.new()
	spin.name = spin_name
	spin.min_value = GridTools.MIN_SIZE
	spin.max_value = GridTools.MAX_SIZE
	spin.step = 1
	spin.rounded = true
	spin.value = 10
	return spin


func _sync_resize_spins() -> void:
	if _rows_spin == null or _cols_spin == null:
		return
	var dims := GridTools.size_of(_grid_get())
	if dims.x > 0 and dims.y > 0:
		_rows_spin.set_value_no_signal(dims.x)
		_cols_spin.set_value_no_signal(dims.y)


func _option_text(opt: OptionButton) -> String:
	if opt == null or opt.item_count == 0 or opt.selected < 0:
		return ""
	return opt.get_item_text(opt.selected)


func _refresh_replace_options(grid: Array, objects: Dictionary) -> void:
	if _replace_from == null or _replace_to == null:
		return
	var prev_from := _option_text(_replace_from)
	var prev_to := _option_text(_replace_to)
	var used := LevelObjects.usage_counts(grid).keys()
	used.sort()
	var targets: Array = []
	for obj_name in objects.keys():
		if bool(objects[obj_name]["in_grid"]):
			targets.append(obj_name)
	targets.sort()
	_fill_option(_replace_from, used, prev_from)
	targets.append(REMOVE_OPTION)
	_fill_option(_replace_to, targets, prev_to)


func _fill_option(opt: OptionButton, names: Array, keep: String) -> void:
	opt.clear()
	for n in names:
		opt.add_item(str(n))
		if str(n) == keep:
			opt.select(opt.item_count - 1)


func set_grid_tool(tool: int) -> void:
	grid_tool = tool
	_cancel_rect()
	for i in _tool_buttons.size():
		_tool_buttons[i].set_pressed_no_signal(i == tool)
	_update_placing_label()


func _cancel_rect() -> void:
	_rect_anchor = Vector2i(-1, -1)
	if grid_view:
		grid_view.set_rect_preview(Vector2i(-1, -1), Vector2i(-1, -1))


## Every grid change made by a tool goes through here, so it can be undone.
func apply_grid_edit(new_grid: Array, note: String = "") -> bool:
	var before := _grid_get()
	if GridTools.same_grid(before, new_grid):
		return false
	grid_history.record(before)
	_show_grid(new_grid)
	if note != "":
		_set_status(note)
	return true


## Puts `grid` in the editor, rebuilding the cells when the size changed.
func _show_grid(grid: Array) -> void:
	var dims := GridTools.size_of(grid)
	if dims.x != _grid_rows or dims.y != _grid_cols:
		_populate_grid(grid)
		if focused_cell.x >= dims.x or focused_cell.y >= dims.y:
			focused_cell = Vector2i(-1, -1)
	else:
		_grid_set(grid)
	_refresh_object_usage()
	_update_history_buttons()


## One brush/replace stroke (press plus drag) is a single undo step.
func _paint_tile(row: int, col: int, text: String) -> void:
	var grid := _grid_get()
	if row < 0 or row >= grid.size() or col < 0 or col >= (grid[row] as Array).size() or str(grid[row][col]) == text:
		return
	if not _stroke_recorded:
		grid_history.record(GridTools.copy_grid(grid))
		_stroke_recorded = true
	grid[row][col] = text
	_grid_set(grid)
	_refresh_object_usage()
	_update_history_buttons()


func _on_grid_cell_dragged(row: int, col: int) -> void:
	if grid_view != null and grid_view.alt_held:
		return
	match grid_tool:
		GridTool.BRUSH:
			if palette_brush != "":
				_paint_tile(row, col, GridTools.add_to_cell(_tile_text(Vector2i(row, col)), palette_brush))
				focus_tile(row, col)
		GridTool.REPLACE:
			if palette_brush != "":
				_paint_tile(row, col, palette_brush)
				focus_tile(row, col)
		GridTool.RECT:
			if _rect_anchor.x >= 0 and grid_view:
				grid_view.set_rect_preview(_rect_anchor, Vector2i(row, col))


func _on_grid_drag_released(row: int, col: int) -> void:
	_stroke_recorded = false
	if grid_tool != GridTool.RECT or _rect_anchor.x < 0:
		return
	var a := _rect_anchor
	var shift: bool = grid_view != null and grid_view.shift_held
	_cancel_rect()
	if row < 0 or col < 0:
		_update_placing_label()
		return
	if palette_brush == "":
		_set_status("Rect: pick an object in the palette first.")
	else:
		var verb := "Replaced" if shift else "Filled"
		apply_grid_edit(GridTools.rect_fill(_grid_get(), a, Vector2i(row, col), palette_brush, shift), "%s a rectangle with %s." % [verb, palette_brush])
	focus_tile(row, col)
	_update_placing_label()


## Right-click erases the top layer of a tile (any tool).
func _on_grid_cell_right_clicked(row: int, col: int) -> void:
	var layers := GridRenderer.sorted_layers(_tile_text(Vector2i(row, col)), _objects_snapshot())
	if not layers.is_empty():
		remove_from_tile(row, col, str(layers[layers.size() - 1]))
	focus_tile(row, col)


func grid_undo() -> void:
	var prev = grid_history.undo(_grid_get())
	if prev == null:
		_set_status("Nothing to undo.")
		return
	_show_grid(prev)
	_set_status("Undid the last grid change.")


func grid_redo() -> void:
	var next = grid_history.redo(_grid_get())
	if next == null:
		_set_status("Nothing to redo.")
		return
	_show_grid(next)
	_set_status("Redid the grid change.")


func _update_history_buttons() -> void:
	if _undo_button:
		_undo_button.text = "Undo (%d)" % grid_history.undo_count()
		_undo_button.disabled = not grid_history.can_undo()
	if _redo_button:
		_redo_button.text = "Redo (%d)" % grid_history.redo_count()
		_redo_button.disabled = not grid_history.can_redo()


## Eyedropper: the tile's top object becomes the palette object; the Pick tool hands over to Brush.
func pick_tile(row: int, col: int) -> void:
	var picked := GridTools.pick(_grid_get(), Vector2i(row, col), _objects_snapshot())
	if picked.is_empty():
		return
	_set_palette_brush(picked)
	if grid_tool == GridTool.PICK:
		set_grid_tool(GridTool.BRUSH)
	_set_status("Picked %s." % picked)


func replace_all(from_name: String, to_name: String) -> void:
	if from_name.is_empty():
		_set_status("Replace: choose an object that is in the scene.")
		return
	var target := "" if to_name == REMOVE_OPTION else to_name
	var n := GridTools.count_object(_grid_get(), from_name)
	var note := "Removed %s from %d tiles." % [from_name, n] if target.is_empty() else "Replaced %s with %s on %d tiles." % [from_name, target, n]
	apply_grid_edit(GridTools.replace_object(_grid_get(), from_name, target), note)


## New tiles use the palette object, else Floor (if the scene has one), else stay empty.
func resize_grid(rows: int, cols: int) -> void:
	rows = clampi(rows, GridTools.MIN_SIZE, GridTools.MAX_SIZE)
	cols = clampi(cols, GridTools.MIN_SIZE, GridTools.MAX_SIZE)
	var fill := palette_brush
	if fill.is_empty() and _objects_snapshot().has("Floor"):
		fill = "Floor"
	if apply_grid_edit(GridTools.resize(_grid_get(), rows, cols, fill), "Resized the scene to %d × %d." % [rows, cols]):
		refresh_grid_tab()
	_sync_resize_spins()


func add_wall_border() -> void:
	apply_grid_edit(GridTools.add_wall_border(_grid_get(), "Wall"), "Added a Wall border.")
	if not _objects_snapshot().has("Wall"):
		_set_status("Added a Wall border. This scene has no Wall object yet; add one in the Objects tab.")


func _tile_text(cell: Vector2i) -> String:
	var grid := _grid_get()
	if cell.x < 0 or cell.x >= grid.size() or cell.y >= (grid[cell.x] as Array).size():
		return ""
	return str(grid[cell.x][cell.y])


func _set_tile_text(row: int, col: int, text: String) -> void:
	var grid := _grid_get()
	if row < 0 or row >= grid.size() or col < 0 or col >= (grid[row] as Array).size():
		return
	if str(grid[row][col]) == text:
		return
	grid_history.record(GridTools.copy_grid(grid))
	grid[row][col] = text
	_grid_set(grid)
	_refresh_object_usage()
	_update_history_buttons()


func focus_tile(row: int, col: int) -> void:
	focused_cell = Vector2i(row, col)
	refresh_grid_tab()


func _on_grid_cell_clicked(row: int, col: int) -> void:
	_stroke_recorded = false
	if grid_tool == GridTool.PICK or (grid_view != null and grid_view.alt_held):
		pick_tile(row, col)
		focus_tile(row, col)
		return
	match grid_tool:
		GridTool.BRUSH:
			if palette_brush != "":
				_paint_tile(row, col, GridTools.add_to_cell(_tile_text(Vector2i(row, col)), palette_brush))
		GridTool.REPLACE:
			if palette_brush != "":
				_paint_tile(row, col, palette_brush)
		GridTool.RECT:
			_rect_anchor = Vector2i(row, col)
			if grid_view:
				grid_view.set_rect_preview(_rect_anchor, _rect_anchor)
			_update_placing_label()
		GridTool.FILL:
			if palette_brush == "":
				_set_status("Fill: pick an object in the palette first.")
			else:
				apply_grid_edit(GridTools.flood_fill(_grid_get(), Vector2i(row, col), palette_brush), "Filled with %s." % palette_brush)
	focus_tile(row, col)

func _on_grid_object_dropped(row: int, col: int, obj_name: String) -> void:
	add_to_tile(row, col, obj_name)
	focus_tile(row, col)


## Adds `obj_name` to a tile (once). Returns false when it is already there.
func add_to_tile(row: int, col: int, obj_name: String) -> bool:
	obj_name = obj_name.strip_edges()
	if obj_name.is_empty():
		return false
	var parts := LevelObjects.split_cell(_tile_text(Vector2i(row, col)))
	if parts.has(obj_name):
		_set_status("%s is already on that tile." % obj_name)
		return false
	parts.append(obj_name)
	_set_tile_text(row, col, LevelObjects.join_cell(parts))
	return true


func remove_from_tile(row: int, col: int, obj_name: String) -> void:
	var parts := LevelObjects.split_cell(_tile_text(Vector2i(row, col)))
	parts.erase(obj_name)
	_set_tile_text(row, col, LevelObjects.join_cell(parts))
	focus_tile(row, col)


func _set_status(text: String) -> void:
	if status_label:
		status_label.text = text
		status_label.visible = true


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
	return _is_busy


func _on_ask_assistant_pressed() -> void:
	var level := _assemble_level_dict()
	if level.has("_error"):
		return
	smart_assistant_requested.emit(level)
