extends Control

## Start card: title, the realm dropdown, Continue (only when the selected realm has a saved run)
## and Play, with versioned patch notes beside it. Everything is built in code; PlayLevelPicker.tscn only holds the dimmer.

signal play_requested(level_name: String)
## "Continue" pressed: the saved run should be loaded.
signal continue_requested()

const DEFAULT_LEVEL := "00_one_tool"
const DISCORD_URL := "https://discord.gg/ux3dG2xz23"

# Start-screen layout and palette (the card and patch notes share one look).
const CARD_WIDTH := 400.0
const MIN_CARD_WIDTH := 280.0
const NOTES_MIN_WIDTH := 260.0
const NOTES_MAX_WIDTH := 380.0
const NOTES_MIN_HEIGHT := 340.0
const GAP := 24
const SIDE_MARGIN := 24.0
const PANEL_BG := Color(0.1, 0.105, 0.14, 1)
const PANEL_BORDER := Color(0.26, 0.28, 0.36, 1)
const BUTTON_BG := Color(0.17, 0.18, 0.24, 1)
const BUTTON_BORDER := Color(0.34, 0.37, 0.48, 1)
const PLAY_BG := Color(0.2, 0.3, 0.48, 1)
const PLAY_BORDER := Color(0.55, 0.66, 0.88, 1)
const ACCENT_GOLD := Color(1, 0.84, 0.35, 1)
const ACCENT_BLUE := Color(0.69, 0.76, 0.88, 1)
const BODY_TEXT := Color(0.8, 0.82, 0.86, 1)
const MUTED_TEXT := Color(0.73, 0.75, 0.8, 1)
const FAINT_TEXT := Color(0.53, 0.55, 0.6, 1)

## Player-friendly names for the published entrypoints. Anything else gets a tidied-up file name.
const DISPLAY_NAMES := {
	"00_one_tool": "The One Tool",
	"01_treasure_dungeon": "Treasure Realm",
	"02_dont_wake_the_dragon": "(prototype) Don't Wake the Dragon",
	"03_chess": "Chess",
	"05_poem": "(prototype) Poems",
	"07_hall_of_inspiration": "(prototype) Hall of Inspiration",
	"08_bramble_hollow": "(prototype) Bramble Hollow",
	"10_oakhaven_square": "(prototype) Oakhaven Square",
	"99_level_template": "Scene Template",
	"98_magic_template": "(prototype) Hall of Three Lamps",
	"11_one_tool_2": "(prototype) One Tool 2",
	"one_tool_2_east": "(prototype) One Tool 2 East",
	"one_tool_2_exit": "(prototype) One Tool 2 Exit",
	"one_tool_2_medusa": "(prototype) One Tool 2 Medusa",
	"one_tool_2_west": "(prototype) One Tool 2 West",
	"12_timeline": "(prototype) Timeline",
	"13_lockstep": "(prototype) Lockstep",
	"14_one_tool_3": "(prototype) One Tool 3",
	"one_tool_3_east": "(prototype) One Tool 3 East",
	"one_tool_3_exit": "(prototype) One Tool 3 Exit",
	"one_tool_3_medusa": "(prototype) One Tool 3 Medusa",
	"one_tool_3_west": "(prototype) One Tool 3 West",
	"timeline_east": "(prototype) Timeline East",
	"timeline_exit": "(prototype) Timeline Exit",
	"timeline_medusa": "(prototype) Timeline Medusa",
	"timeline_west": "(prototype) Timeline West",
}

## Order of the published entrypoints in the picker; any other entrypoint follows, alphabetically.
const PICKER_ORDER := ["00_one_tool", "03_chess", "99_level_template"]

## Prototype realms always come last, in this order.
const PROTOTYPE_ORDER := ["02_dont_wake_the_dragon", "05_poem", "07_hall_of_inspiration", "08_bramble_hollow", "98_magic_template", "10_oakhaven_square", "11_one_tool_2", "12_timeline", "13_lockstep", "14_one_tool_3"]


## Sort group: 0 = PICKER_ORDER, 1 = any other entrypoint, 2 = PROTOTYPE_ORDER.
static func _picker_group(realm: String) -> int:
	if PICKER_ORDER.has(realm):
		return 0
	return 2 if PROTOTYPE_ORDER.has(realm) else 1


## Sort for the picker: PICKER_ORDER, then the rest by name, then the prototypes.
static func picker_before(a: String, b: String) -> bool:
	var ga := _picker_group(a)
	var gb := _picker_group(b)
	if ga != gb:
		return ga < gb
	if ga == 0:
		return PICKER_ORDER.find(a) < PICKER_ORDER.find(b)
	if ga == 2:
		return PROTOTYPE_ORDER.find(a) < PROTOTYPE_ORDER.find(b)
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
const PlayerPrefs := preload("res://scripts/player_prefs.gd")

var level_option: OptionButton
var quick_play_button: Button
var continue_button: Button
var discord_button: Button
var status_label: Label
var patch_notes_panel: Control
var start_card: PanelContainer
var client_version_label: Label
var language_option: OptionButton
var custom_language_edit: LineEdit
var resume_code_edit: LineEdit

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
	if _backend and _backend.has_signal("patch_notes_received"):
		if not _backend.patch_notes_received.is_connected(_on_patch_notes_received):
			_backend.patch_notes_received.connect(_on_patch_notes_received)
	_build_start_view()
	hide()
	LevelLibrary.migrate_from_legacy_draft()
	_refresh_options()


func open_picker() -> void:
	_continue_available = false  # until check_saved_session answers
	_update_continue()
	set_status("")
	_refresh_options()
	_restore_language_choice()
	if _backend and _backend.has_method("fetch_levels_catalog"):
		_backend.fetch_levels_catalog()
	if _backend and _backend.has_method("fetch_patch_notes"):
		_backend.fetch_patch_notes()
	show()
	_apply_layout()


func _build_start_view() -> void:
	_start_view = CenterContainer.new()
	_start_view.name = "StartView"
	_start_view.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(_start_view)

	var row := HBoxContainer.new()
	row.name = "StartRow"
	row.add_theme_constant_override("separation", GAP)
	_start_view.add_child(row)

	# Patch notes on the left, the start card on the right; both are as tall as the row.
	row.add_child(_build_patch_notes_panel())

	start_card = PanelContainer.new()
	start_card.name = "StartCard"
	start_card.custom_minimum_size = Vector2(CARD_WIDTH, 0)
	start_card.add_theme_stylebox_override("panel", _panel_style())
	row.add_child(start_card)

	var margin := MarginContainer.new()
	for side in ["left", "right"]:
		margin.add_theme_constant_override("margin_" + side, 28)
	for side in ["top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 24)
	start_card.add_child(margin)

	var vbox := VBoxContainer.new()
	vbox.alignment = BoxContainer.ALIGNMENT_CENTER
	vbox.add_theme_constant_override("separation", 12)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = "Prompt Warrior"
	title.add_theme_font_size_override("font_size", 38)
	title.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(title)

	var tagline := Label.new()
	tagline.text = "A realm that listens."
	tagline.add_theme_font_size_override("font_size", 16)
	tagline.add_theme_color_override("font_color", MUTED_TEXT)
	tagline.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	vbox.add_child(tagline)

	var gap := Control.new()
	gap.custom_minimum_size = Vector2(0, 4)
	vbox.add_child(gap)

	level_option = OptionButton.new()
	level_option.name = "LevelOption"
	level_option.custom_minimum_size = Vector2(0, 44)
	level_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	level_option.add_theme_font_size_override("font_size", 17)
	level_option.fit_to_longest_item = false
	_style_button(level_option, BUTTON_BG, BUTTON_BORDER)
	level_option.item_selected.connect(func(_index: int) -> void: _update_continue())
	vbox.add_child(level_option)

	language_option = OptionButton.new()
	language_option.name = "LanguageOption"
	language_option.custom_minimum_size = Vector2(0, 36)
	language_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	language_option.add_theme_font_size_override("font_size", 15)
	_style_button(language_option, BUTTON_BG, BUTTON_BORDER)
	for preset in PlayerPrefs.PRESET_LANGUAGES:
		language_option.add_item(preset)
	language_option.add_item("Custom…")
	language_option.item_selected.connect(_on_language_selected)
	vbox.add_child(language_option)

	custom_language_edit = LineEdit.new()
	custom_language_edit.name = "CustomLanguageEdit"
	custom_language_edit.placeholder_text = "Custom language"
	custom_language_edit.max_length = PlayerPrefs.MAX_LANGUAGE_LENGTH
	custom_language_edit.visible = false
	custom_language_edit.text_submitted.connect(func(_t: String) -> void: _save_language_choice())
	custom_language_edit.focus_exited.connect(_save_language_choice)
	vbox.add_child(custom_language_edit)

	resume_code_edit = LineEdit.new()
	resume_code_edit.name = "ResumeCodeEdit"
	resume_code_edit.placeholder_text = "Resume code (optional)"
	var url_resume := ""
	if _backend and "page_resume" in _backend:
		url_resume = str(_backend.page_resume).strip_edges()
	resume_code_edit.text = url_resume if not url_resume.is_empty() else PlayerPrefs.resume_code()
	resume_code_edit.text_submitted.connect(func(_t: String) -> void: _save_resume_code())
	resume_code_edit.focus_exited.connect(_save_resume_code)
	vbox.add_child(resume_code_edit)
	_restore_language_choice()

	continue_button = Button.new()
	continue_button.name = "ContinueButton"
	continue_button.text = "Continue"
	continue_button.custom_minimum_size = Vector2(0, 48)
	continue_button.add_theme_font_size_override("font_size", 20)
	_style_button(continue_button, BUTTON_BG, BUTTON_BORDER)
	continue_button.visible = false  # shown once the server confirms the saved run exists
	continue_button.pressed.connect(_on_continue_pressed)
	vbox.add_child(continue_button)

	quick_play_button = Button.new()
	quick_play_button.name = "QuickPlayButton"
	quick_play_button.text = "Play"
	quick_play_button.custom_minimum_size = Vector2(0, 60)
	quick_play_button.add_theme_font_size_override("font_size", 28)
	_style_button(quick_play_button, PLAY_BG, PLAY_BORDER)
	quick_play_button.pressed.connect(_on_play_pressed)
	vbox.add_child(quick_play_button)

	discord_button = Button.new()
	discord_button.name = "DiscordButton"
	discord_button.text = "Join our Discord"
	discord_button.tooltip_text = DISCORD_URL
	discord_button.custom_minimum_size = Vector2(0, 44)
	discord_button.add_theme_font_size_override("font_size", 18)
	_style_button(discord_button, BUTTON_BG, BUTTON_BORDER)
	discord_button.pressed.connect(func() -> void: OS.shell_open(DISCORD_URL))
	vbox.add_child(discord_button)

	status_label = Label.new()
	status_label.add_theme_font_size_override("font_size", 14)
	status_label.add_theme_color_override("font_color", ACCENT_GOLD)
	status_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	status_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	status_label.custom_minimum_size = Vector2(CARD_WIDTH - 56, 0)
	vbox.add_child(status_label)

	client_version_label = Label.new()
	client_version_label.name = "ClientVersionLabel"
	client_version_label.add_theme_font_size_override("font_size", 12)
	client_version_label.add_theme_color_override("font_color", FAINT_TEXT)
	client_version_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	vbox.add_child(client_version_label)

	_populate_patch_notes()
	resized.connect(_apply_layout)
	_apply_layout()
	quick_play_button.grab_focus.call_deferred()


## Narrow windows: the notes shrink first, then disappear, so they never sit over the card.
func _apply_layout() -> void:
	if start_card == null or patch_notes_panel == null:
		return
	var avail := size.x - 2.0 * SIDE_MARGIN
	start_card.custom_minimum_size.x = clampf(avail, MIN_CARD_WIDTH, CARD_WIDTH)
	var notes_w := avail - CARD_WIDTH - GAP
	patch_notes_panel.visible = notes_w >= NOTES_MIN_WIDTH
	patch_notes_panel.custom_minimum_size.x = clampf(notes_w, NOTES_MIN_WIDTH, NOTES_MAX_WIDTH)


func _panel_style() -> StyleBoxFlat:
	var box := StyleBoxFlat.new()
	box.bg_color = PANEL_BG
	box.border_color = PANEL_BORDER
	box.set_border_width_all(1)
	box.set_corner_radius_all(10)
	return box


func _button_style(bg: Color, border: Color, border_width := 1) -> StyleBoxFlat:
	var box := StyleBoxFlat.new()
	box.bg_color = bg
	box.border_color = border
	box.set_border_width_all(border_width)
	box.set_corner_radius_all(6)
	box.content_margin_left = 14
	box.content_margin_right = 14
	box.content_margin_top = 6
	box.content_margin_bottom = 6
	return box


func _style_button(button: Button, bg: Color, border: Color) -> void:
	button.add_theme_stylebox_override("normal", _button_style(bg, border))
	button.add_theme_stylebox_override("hover", _button_style(bg.lightened(0.12), border.lightened(0.2)))
	button.add_theme_stylebox_override("pressed", _button_style(bg.darkened(0.15), border))
	button.add_theme_stylebox_override("disabled", _button_style(bg.darkened(0.3), border.darkened(0.4)))
	var focus := _button_style(Color(0, 0, 0, 0), Color(0.92, 0.94, 1.0, 0.9), 2)
	button.add_theme_stylebox_override("focus", focus)


func _build_patch_notes_panel() -> Control:
	patch_notes_panel = PanelContainer.new()
	patch_notes_panel.name = "PatchNotesPanel"
	patch_notes_panel.custom_minimum_size = Vector2(NOTES_MAX_WIDTH, 0)
	patch_notes_panel.add_theme_stylebox_override("panel", _panel_style())

	var margin := MarginContainer.new()
	for side in ["left", "right"]:
		margin.add_theme_constant_override("margin_" + side, 20)
	for side in ["top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 18)
	patch_notes_panel.add_child(margin)

	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 8)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = "Patch notes"
	title.add_theme_font_size_override("font_size", 22)
	vbox.add_child(title)
	vbox.add_child(HSeparator.new())

	var scroll := ScrollContainer.new()
	scroll.name = "NotesScroll"
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.custom_minimum_size = Vector2(0, NOTES_MIN_HEIGHT)
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	vbox.add_child(scroll)

	var notes := VBoxContainer.new()
	notes.name = "NotesList"
	notes.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	notes.add_theme_constant_override("separation", 6)
	scroll.add_child(notes)
	return patch_notes_panel


## The notes come from the server (BackendClient.fetch_patch_notes); until they arrive, or when
## the server cannot be reached, the copy from the last successful fetch is shown.
func _populate_patch_notes() -> void:
	show_patch_notes(PatchNotes.load_data())


func _on_patch_notes_received(data: Dictionary) -> void:
	show_patch_notes(PatchNotes.parse(data))


## Show parsed notes ({client_version, entries}); with no entries, a short unavailable line.
func show_patch_notes(data: Dictionary) -> void:
	var ver := str(data.get("client_version", "")).strip_edges()
	if client_version_label:
		client_version_label.text = "v%s" % ver if not ver.is_empty() else ""
		client_version_label.visible = not ver.is_empty()
	var list := patch_notes_panel.find_child("NotesList", true, false) if patch_notes_panel else null
	if list == null:
		return
	for child in list.get_children():
		child.queue_free()
	if (data.get("entries", []) as Array).is_empty():
		var none := Label.new()
		none.text = "Patch notes are not available right now."
		none.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		none.add_theme_color_override("font_color", FAINT_TEXT)
		list.add_child(none)
		return
	var index := 0
	for entry in data.get("entries", []):
		if index > 0:
			list.add_child(HSeparator.new())
		var head := Label.new()
		head.text = PatchNotes.heading(entry)
		head.add_theme_font_size_override("font_size", 16)
		head.add_theme_color_override("font_color", ACCENT_GOLD if index == 0 else ACCENT_BLUE)
		list.add_child(head)
		var body := RichTextLabel.new()
		body.bbcode_enabled = true
		body.fit_content = true
		body.scroll_active = false
		body.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		body.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		body.add_theme_font_size_override("normal_font_size", 14)
		body.add_theme_font_size_override("bold_font_size", 14)
		body.add_theme_color_override("default_color", BODY_TEXT)
		var lines: PackedStringArray = []
		for item in entry.get("items", []):
			lines.append(RichText.sanitize(str(item)))
		body.text = "[ul]" + "\n".join(lines) + "[/ul]"
		list.add_child(body)
		index += 1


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
	_save_language_choice()
	_save_resume_code()
	var level_name := selected_realm()
	if level_name.is_empty():
		return
	LevelLibrary.set_last_entrypoint(level_name)
	hide()
	play_requested.emit(level_name)


func _restore_language_choice() -> void:
	if language_option == null:
		return
	var current := PlayerPrefs.language()
	var idx := PlayerPrefs.PRESET_LANGUAGES.find(current)
	if idx >= 0:
		language_option.select(idx)
		if custom_language_edit:
			custom_language_edit.visible = false
		return
	language_option.select(PlayerPrefs.PRESET_LANGUAGES.size())
	if custom_language_edit:
		custom_language_edit.visible = true
		custom_language_edit.text = current


func _on_language_selected(index: int) -> void:
	if custom_language_edit:
		custom_language_edit.visible = index >= PlayerPrefs.PRESET_LANGUAGES.size()
	_save_language_choice()
	if _backend and _backend.has_method("save_language"):
		_backend.save_language(PlayerPrefs.language())


func _save_language_choice() -> void:
	if language_option == null:
		return
	var index := language_option.selected
	if index >= 0 and index < PlayerPrefs.PRESET_LANGUAGES.size():
		PlayerPrefs.save_language(PlayerPrefs.PRESET_LANGUAGES[index])
		return
	var custom := custom_language_edit.text.strip_edges() if custom_language_edit else ""
	PlayerPrefs.save_language(custom if not custom.is_empty() else "English")


func _save_resume_code() -> void:
	if resume_code_edit == null:
		return
	var typed := resume_code_edit.text.strip_edges()
	var url_resume := ""
	if _backend and "page_resume" in _backend:
		url_resume = str(_backend.page_resume).strip_edges()
	# Keep an unvalidated ?resume= code out of storage until /start accepts it.
	if not url_resume.is_empty() and typed.to_upper() == url_resume.to_upper():
		return
	PlayerPrefs.save_resume_code(typed)


func set_status(message: String) -> void:
	if status_label:
		status_label.text = message
