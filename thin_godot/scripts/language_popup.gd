extends Control

## Mid-game language picker. Same presets and custom field as the start card.

signal applied(language: String)

const PlayerPrefs := preload("res://scripts/player_prefs.gd")

var _option: OptionButton
var _custom: LineEdit
var _apply_button: Button
var _cancel_button: Button


func _ready() -> void:
	name = "LanguagePopup"
	set_anchors_preset(Control.PRESET_FULL_RECT)
	visible = false
	mouse_filter = Control.MOUSE_FILTER_STOP

	var dimmer := ColorRect.new()
	dimmer.color = Color(0, 0, 0, 0.6)
	dimmer.set_anchors_preset(Control.PRESET_FULL_RECT)
	dimmer.gui_input.connect(_on_dimmer_input)
	add_child(dimmer)

	var center := CenterContainer.new()
	center.set_anchors_preset(Control.PRESET_FULL_RECT)
	center.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(center)

	var panel := PanelContainer.new()
	center.add_child(panel)

	var margin := MarginContainer.new()
	for side in ["left", "right", "top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 24)
	panel.add_child(margin)

	var vbox := VBoxContainer.new()
	vbox.add_theme_constant_override("separation", 12)
	vbox.custom_minimum_size = Vector2(360, 0)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = "Language"
	title.add_theme_font_size_override("font_size", 28)
	vbox.add_child(title)

	var hint := Label.new()
	hint.text = "Player View, instructions, and Sprite View use this language."
	hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	hint.add_theme_font_size_override("font_size", 15)
	vbox.add_child(hint)

	_option = OptionButton.new()
	_option.name = "LanguageOption"
	_option.custom_minimum_size = Vector2(0, 40)
	_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_option.add_theme_font_size_override("font_size", 16)
	for preset in PlayerPrefs.PRESET_LANGUAGES:
		_option.add_item(preset)
	_option.add_item("Custom…")
	_option.item_selected.connect(_on_language_selected)
	vbox.add_child(_option)

	_custom = LineEdit.new()
	_custom.name = "CustomLanguageEdit"
	_custom.placeholder_text = "Custom language"
	_custom.max_length = PlayerPrefs.MAX_LANGUAGE_LENGTH
	_custom.visible = false
	_custom.custom_minimum_size = Vector2(0, 36)
	_custom.text_submitted.connect(func(_t: String) -> void: _apply())
	vbox.add_child(_custom)

	_apply_button = Button.new()
	_apply_button.text = "Apply"
	_apply_button.custom_minimum_size = Vector2(0, 44)
	_apply_button.add_theme_font_size_override("font_size", 20)
	_apply_button.pressed.connect(_apply)
	vbox.add_child(_apply_button)

	_cancel_button = Button.new()
	_cancel_button.text = "Cancel"
	_cancel_button.custom_minimum_size = Vector2(0, 40)
	_cancel_button.add_theme_font_size_override("font_size", 18)
	_cancel_button.pressed.connect(close)
	vbox.add_child(_cancel_button)


func open() -> void:
	_restore_choice()
	visible = true
	if _option:
		_option.grab_focus()


func close() -> void:
	visible = false


func chosen_language() -> String:
	if _option == null:
		return PlayerPrefs.language()
	var index := _option.selected
	if index >= 0 and index < PlayerPrefs.PRESET_LANGUAGES.size():
		return PlayerPrefs.PRESET_LANGUAGES[index]
	var custom := _custom.text.strip_edges() if _custom else ""
	return custom if not custom.is_empty() else "English"


func _restore_choice() -> void:
	if _option == null:
		return
	var current := PlayerPrefs.language()
	var idx := PlayerPrefs.PRESET_LANGUAGES.find(current)
	if idx >= 0:
		_option.select(idx)
		if _custom:
			_custom.visible = false
			_custom.text = ""
		return
	_option.select(PlayerPrefs.PRESET_LANGUAGES.size())
	if _custom:
		_custom.visible = true
		_custom.text = current


func _on_language_selected(index: int) -> void:
	if _custom:
		_custom.visible = index >= PlayerPrefs.PRESET_LANGUAGES.size()
		if _custom.visible:
			_custom.grab_focus()


func _apply() -> void:
	var language := chosen_language()
	PlayerPrefs.save_language(language)
	applied.emit(language)
	close()


func _on_dimmer_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed:
		close()


func _unhandled_input(event: InputEvent) -> void:
	if visible and event.is_action_pressed("ui_cancel"):
		close()
		get_viewport().set_input_as_handled()
