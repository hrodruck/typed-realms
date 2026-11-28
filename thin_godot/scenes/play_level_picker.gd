extends Control

## First screen: one big Play button (starts the default dungeon), with the level picker
## behind "More levels". Everything new is built in code; PlayLevelPicker.tscn is unchanged.

signal play_requested(level_name: String)
## "Continue run" pressed: the saved run should be loaded.
signal continue_requested()

const DEFAULT_LEVEL := "00_one_tool"

## Player-friendly names for the published entrypoints. Anything else gets a tidied-up file name.
const DISPLAY_NAMES := {
	"00_one_tool": "The One Tool",
	"01_treasure_dungeon": "Treasure Dungeon",
	"03_chess": "Chess",
	"05_poem": "Poems",
	"07_hall_of_inspiration": "Hall of Inspiration",
	"99_level_template": "Level Template",
}

## Order of the published entrypoints in the picker; any other entrypoint follows, alphabetically.
const PICKER_ORDER := ["00_one_tool", "07_hall_of_inspiration", "05_poem", "03_chess", "99_level_template"]

@onready var level_option: OptionButton = $Panel/Margin/VBox/LevelOption
@onready var play_button: Button = $Panel/Margin/VBox/PlayButton
@onready var status_label: Label = $Panel/Margin/VBox/StatusLabel
@onready var _picker_panel: PanelContainer = $Panel
@onready var _picker_title: Label = $Panel/Margin/VBox/TitleLabel

var _backend
var _catalog_entrypoints: Array[String] = []

# Start view, built in code.
var _start_view: CenterContainer
var quick_play_button: Button
var continue_button: Button
var more_levels_button: Button
var _start_status_label: Label
var _back_button: Button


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


func _ready() -> void:
	_backend = get_node_or_null("/root/BackendClient")  # autoload; null-safe for headless tests
	play_button.pressed.connect(_on_play_pressed)
	if _backend and _backend.has_signal("catalog_received"):
		if not _backend.catalog_received.is_connected(_on_catalog_received):
			_backend.catalog_received.connect(_on_catalog_received)
	_picker_title.text = "More levels"
	_build_start_view()
	_build_back_button()
	hide()
	LevelLibrary.migrate_from_legacy_draft()
	_refresh_options()
	_show_start_view()


func open_picker() -> void:
	status_label.text = ""
	continue_button.visible = false  # until check_saved_session answers
	_start_status_label.text = ""
	_refresh_options()
	_show_start_view()
	if _backend and _backend.has_method("fetch_levels_catalog"):
		_backend.fetch_levels_catalog()
	show()


func _build_start_view() -> void:
	_start_view = CenterContainer.new()
	_start_view.name = "StartView"
	_start_view.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(_start_view)

	var panel := PanelContainer.new()
	panel.custom_minimum_size = Vector2(520, 0)
	_start_view.add_child(panel)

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
	tagline.text = "A dungeon that listens."
	tagline.add_theme_font_size_override("font_size", 18)
	tagline.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(tagline)

	continue_button = Button.new()
	continue_button.name = "ContinueButton"
	continue_button.text = "Continue run"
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
	quick_play_button.pressed.connect(_on_quick_play_pressed)
	vbox.add_child(quick_play_button)

	more_levels_button = Button.new()
	more_levels_button.name = "MoreLevelsButton"
	more_levels_button.text = "More levels"
	more_levels_button.custom_minimum_size = Vector2(0, 40)
	more_levels_button.add_theme_font_size_override("font_size", 18)
	more_levels_button.pressed.connect(_on_more_levels_pressed)
	vbox.add_child(more_levels_button)

	_start_status_label = Label.new()
	_start_status_label.add_theme_color_override("font_color", Color(1, 0.84, 0.35, 1))
	_start_status_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_start_status_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	vbox.add_child(_start_status_label)

	quick_play_button.grab_focus.call_deferred()


func _build_back_button() -> void:
	_back_button = Button.new()
	_back_button.name = "BackButton"
	_back_button.text = "Back"
	_back_button.custom_minimum_size = Vector2(0, 36)
	_back_button.pressed.connect(_show_start_view)
	$Panel/Margin/VBox.add_child(_back_button)


func _show_start_view() -> void:
	_start_view.visible = true
	_picker_panel.visible = false


func _show_picker_view() -> void:
	_start_view.visible = false
	_picker_panel.visible = true


func _on_quick_play_pressed() -> void:
	hide()
	play_requested.emit(DEFAULT_LEVEL)


## Shows "Continue run" only while a saved run is still valid on the server.
func set_continue_available(available: bool) -> void:
	continue_button.visible = available


func _on_continue_pressed() -> void:
	hide()
	continue_requested.emit()


func _on_more_levels_pressed() -> void:
	_refresh_options()
	_show_picker_view()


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
		play_button.disabled = true
		return

	play_button.disabled = false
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


func _on_catalog_received(catalog: Array) -> void:
	_catalog_entrypoints.clear()
	for item in catalog:
		if item is Dictionary and bool(item.get("entrypoint", false)):
			_catalog_entrypoints.append(str(item.get("name", "")))
	_refresh_options()


func _on_play_pressed() -> void:
	if level_option.item_count == 0 or play_button.disabled:
		return
	var level_name := str(level_option.get_item_metadata(level_option.selected))
	if level_name.is_empty() or level_name == "<null>":
		return
	LevelLibrary.set_last_entrypoint(level_name)
	hide()
	play_requested.emit(level_name)


func set_status(message: String) -> void:
	status_label.text = message
	if _start_status_label:
		_start_status_label.text = message
