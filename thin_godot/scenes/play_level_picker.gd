extends Control

## Start card: title, the realm dropdown, Continue (only when the selected realm has a saved run)
## and Play, with versioned patch notes beside it. Everything is built in code; PlayLevelPicker.tscn only holds the dimmer.

signal play_requested(level_name: String)
## "Continue" pressed: the saved run should be loaded.
signal continue_requested()

const DEFAULT_LEVEL := "00_one_tool"

## Player-friendly names for the published entrypoints. Anything else gets a tidied-up file name.
const DISPLAY_NAMES := {
	"00_one_tool": "The One Tool",
	"01_treasure_dungeon": "Treasure Realm",
	"03_chess": "Chess",
	"05_poem": "Poems",
	"07_hall_of_inspiration": "Hall of Inspiration",
	"99_level_template": "Scene Template",
}

## Order of the published entrypoints in the picker; any other entrypoint follows, alphabetically.
const PICKER_ORDER := ["00_one_tool", "07_hall_of_inspiration", "05_poem", "03_chess", "99_level_template"]

## Sort for the picker: PICKER_ORDER first, then the rest by name.
static func picker_before(a: String, b: String) -> bool:
	var ia := PICKER_ORDER.find(a)
	var ib := PICKER_ORDER.find(b)
	if ia >= 0 or ib >= 0:
		return ib < 0 or (ia >= 0 and ia < ib)
	return a < b


## "00_one_tool" -> "The One Tool"; unknown names are tidied ("my_cool_level" -> "My Cool Level").
static func display_name(level_name: String) -> String:
	var key := level_name.strip_edges()
	if DISPLAY_NAMES.has(key):
		return DISPLAY_NAMES[key]
	var suffix := ""
	if key.ends_with("_pt_br"):
		key = key.trim_suffix("_pt_br")
		suffix = " (pt-BR)"
		if DISPLAY_NAMES.has(key):
			return str(DISPLAY_NAMES[key]) + suffix
	var words: PackedStringArray = []
	var parts := key.split("_", false)
	for i in range(parts.size()):
		var part := parts[i]
		if i == 0 and part.is_valid_int():
			continue
		if part == "v2" and i == parts.size() - 1:
			continue
		words.append(part.capitalize())
	var pretty := " ".join(words).strip_edges()
	if pretty.is_empty():
		pretty = level_name
	return pretty + suffix


const PatchNotes := preload("res://scripts/patch_notes.gd")
const RichText := preload("res://scripts/rich_text.gd")

var level_option: OptionButton
var quick_play_button: Button
var continue_button: Button
var status_label: Label
var patch_notes_panel: Control
var client_version_label: Label

## The realm the saved run started in ("" = unknown, e.g. a run saved by an older build).
var saved_realm := ""

var _backend
var _catalog_entrypoints: Array[String] = []
var _continue_available := false
var _start_view: CenterContainer


func _ready() -> void:
	_backend = get_node_or_null("/root/BackendClient")  # autoload; null-safe for headless tests
	if _backend and _backend.has_signal("catalog_received"):
		if not _backend.catalog_received.is_connected(_on_catalog_received):
			_backend.catalog_received.connect(_on_catalog_received)
	_build_start_view()
	hide()
	LevelLibrary.migrate_from_legacy_draft()
	_refresh_options()


func open_picker() -> void:
	_continue_available = false  # until check_saved_session answers
	_update_continue()
	set_status("")
	_refresh_options()
	if _backend and _backend.has_method("fetch_levels_catalog"):
		_backend.fetch_levels_catalog()
	show()


func _build_start_view() -> void:
	_start_view = CenterContainer.new()
	_start_view.name = "StartView"
	_start_view.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(_start_view)

	var row := HBoxContainer.new()
	row.name = "StartRow"
	row.add_theme_constant_override("separation", 24)
	_start_view.add_child(row)

	var panel := PanelContainer.new()
	panel.name = "StartCard"
	panel.custom_minimum_size = Vector2(520, 0)
	row.add_child(panel)

	var margin := MarginContainer.new()
	for side in ["left", "right"]:
		margin.add_theme_constant_override("margin_" + side, 32)
	for side in ["top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 28)
	panel.add_child(margin)

	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 16)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = "Prompt Warrior"
	title.add_theme_font_size_override("font_size", 44)
	title.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(title)

	var tagline := Label.new()
	tagline.text = "A realm that listens."
	tagline.add_theme_font_size_override("font_size", 18)
	tagline.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(tagline)

	client_version_label = Label.new()
	client_version_label.name = "ClientVersionLabel"
	client_version_label.add_theme_font_size_override("font_size", 14)
	client_version_label.add_theme_color_override("font_color", Color(0.75, 0.75, 0.8, 1))
	client_version_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(client_version_label)

	var realm_label := Label.new()
	realm_label.text = "Starting realm"
	realm_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(realm_label)

	level_option = OptionButton.new()
	level_option.name = "LevelOption"
	level_option.custom_minimum_size = Vector2(0, 40)
	level_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	level_option.item_selected.connect(func(_index: int) -> void: _update_continue())
	vbox.add_child(level_option)

	continue_button = Button.new()
	continue_button.name = "ContinueButton"
	continue_button.text = "Continue"
	continue_button.custom_minimum_size = Vector2(0, 56)
	continue_button.add_theme_font_size_override("font_size", 26)
	continue_button.visible = false  # shown once the server confirms the saved run exists
	continue_button.pressed.connect(_on_continue_pressed)
	vbox.add_child(continue_button)

	quick_play_button = Button.new()
	quick_play_button.name = "QuickPlayButton"
	quick_play_button.text = "Play"
	quick_play_button.custom_minimum_size = Vector2(0, 80)
	quick_play_button.add_theme_font_size_override("font_size", 36)
	quick_play_button.pressed.connect(_on_play_pressed)
	vbox.add_child(quick_play_button)

	status_label = Label.new()
	status_label.add_theme_color_override("font_color", Color(1, 0.84, 0.35, 1))
	status_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	status_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	vbox.add_child(status_label)

	row.add_child(_build_patch_notes_panel())
	_populate_patch_notes()
	quick_play_button.grab_focus.call_deferred()


func _build_patch_notes_panel() -> Control:
	patch_notes_panel = PanelContainer.new()
	patch_notes_panel.name = "PatchNotesPanel"
	patch_notes_panel.custom_minimum_size = Vector2(380, 0)
	patch_notes_panel.size_flags_vertical = Control.SIZE_EXPAND_FILL

	var margin := MarginContainer.new()
	for side in ["left", "right"]:
		margin.add_theme_constant_override("margin_" + side, 20)
	for side in ["top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 16)
	patch_notes_panel.add_child(margin)

	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 8)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = "Patch notes"
	title.add_theme_font_size_override("font_size", 22)
	vbox.add_child(title)

	var scroll := ScrollContainer.new()
	scroll.name = "NotesScroll"
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.custom_minimum_size = Vector2(0, 360)
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	vbox.add_child(scroll)

	var notes := VBoxContainer.new()
	notes.name = "NotesList"
	notes.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	notes.add_theme_constant_override("separation", 12)
	scroll.add_child(notes)
	return patch_notes_panel


func _populate_patch_notes() -> void:
	var data := PatchNotes.load_data()
	var ver := str(data.get("client_version", "")).strip_edges()
	if client_version_label:
		client_version_label.text = "Version %s" % ver if not ver.is_empty() else ""
		client_version_label.visible = not ver.is_empty()
	var list := patch_notes_panel.find_child("NotesList", true, false) if patch_notes_panel else null
	if list == null:
		return
	for child in list.get_children():
		child.queue_free()
	for entry in data.get("entries", []):
		var head := Label.new()
		head.text = PatchNotes.heading(entry)
		head.add_theme_font_size_override("font_size", 16)
		list.add_child(head)
		var body := RichTextLabel.new()
		body.bbcode_enabled = true
		body.fit_content = true
		body.scroll_active = false
		body.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		body.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		var lines: PackedStringArray = []
		for item in entry.get("items", []):
			lines.append("• " + RichText.sanitize(str(item)))
		body.text = "\n".join(lines)
		list.add_child(body)


## The realm picked in the dropdown ("" when there is none).
func selected_realm() -> String:
	if level_option.item_count == 0 or level_option.selected < 0:
		return ""
	var meta = level_option.get_item_metadata(level_option.selected)
	return "" if meta == null else str(meta)


## Continue shows only when a saved run is still valid on the server AND it belongs to the
## selected realm (a run of unknown realm counts for every realm).
func _update_continue() -> void:
	if continue_button:
		continue_button.visible = _continue_available and (saved_realm.is_empty() or saved_realm == selected_realm())


## Called when the server answers whether the saved run can still be continued.
func set_continue_available(available: bool) -> void:
	_continue_available = available
	if _backend and _backend.has_method("saved_session_realm"):
		saved_realm = _backend.saved_session_realm()
	_update_continue()


func set_saved_realm(realm: String) -> void:
	saved_realm = realm
	_update_continue()


func _on_continue_pressed() -> void:
	hide()
	continue_requested.emit()


func _refresh_options() -> void:
	level_option.clear()
	var seen: Dictionary = {}
	var names: Array[String] = []

	# Server catalog is the source of truth for disk entrypoints.
	for entry_name in _catalog_entrypoints:
		if entry_name != "" and not seen.has(entry_name):
			seen[entry_name] = true
			names.append(entry_name)

	# Add library-only custom entrypoints (saved in browser, not on server disk).
	for entry_name in LevelLibrary.list_entrypoints():
		if entry_name == "" or seen.has(entry_name):
			continue
		var lib_data := LevelLibrary.get_level(entry_name)
		if lib_data.has("Grid") and lib_data.has("Objects") and lib_data.has("Behaviors"):
			seen[entry_name] = true
			names.append(entry_name)

	# Fallback when catalog has not loaded yet (offline / slow network).
	if names.is_empty():
		for entry_name in LevelLibrary.list_entrypoints():
			if entry_name != "" and not seen.has(entry_name):
				seen[entry_name] = true
				names.append(entry_name)

	names.sort_custom(picker_before)
	if names.is_empty():
		level_option.add_item("(no entrypoint levels — mark one in the editor)")
		quick_play_button.disabled = true
		_update_continue()
		return

	quick_play_button.disabled = false
	var shown: Dictionary = {}
	for entry_name in names:
		var label := display_name(entry_name)
		shown[label] = int(shown.get(label, 0)) + 1
	var last := LevelLibrary.get_last_entrypoint()
	var select_idx := 0
	for i in range(names.size()):
		var label := display_name(names[i])
		if int(shown[label]) > 1:
			label = "%s (%s)" % [label, names[i]]
		level_option.add_item(label)
		level_option.set_item_metadata(i, names[i])
		if names[i] == last:
			select_idx = i
	level_option.select(select_idx)
	_update_continue()


func _on_catalog_received(catalog: Array) -> void:
	_catalog_entrypoints.clear()
	for item in catalog:
		if item is Dictionary and bool(item.get("entrypoint", false)):
			_catalog_entrypoints.append(str(item.get("name", "")))
	_refresh_options()


## Play starts the realm selected in the dropdown (a new run; it replaces any saved one).
func _on_play_pressed() -> void:
	if quick_play_button.disabled:
		return
	var level_name := selected_realm()
	if level_name.is_empty():
		return
	LevelLibrary.set_last_entrypoint(level_name)
	hide()
	play_requested.emit(level_name)


func set_status(message: String) -> void:
	if status_label:
		status_label.text = message
