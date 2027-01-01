extends Control

## Small "Hotkeys" menu: edit the texts of number slots 1-9 (Save / Reset to defaults).
## The arrow keys are listed as fixed. Opened by the Hotkeys button on the play screen.
## Save and Reset go to the server (the slots belong to this seat for this session).

signal save_requested(values: Array)
signal reset_requested

var hotkeys  # Hotkeys logic/storage object (scripts/hotkeys.gd)
var _fields: Array[LineEdit] = []


func setup(hotkeys_logic) -> void:
	hotkeys = hotkeys_logic


func _ready() -> void:
	name = "HotkeysMenu"
	set_anchors_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_STOP
	visible = false

	var dimmer := ColorRect.new()
	dimmer.color = Color(0, 0, 0, 0.6)
	dimmer.set_anchors_preset(Control.PRESET_FULL_RECT)
	dimmer.gui_input.connect(_on_dimmer_input)  # a click outside the panel closes it
	add_child(dimmer)

	var center := CenterContainer.new()
	center.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(center)

	var panel := PanelContainer.new()
	panel.custom_minimum_size = Vector2(min(520.0, get_viewport_rect().size.x - 40.0), 0)
	var box := StyleBoxFlat.new()
	box.bg_color = Color(0.1, 0.09, 0.07)
	box.border_color = Color(1, 0.84, 0.35)
	box.set_border_width_all(2)
	box.set_corner_radius_all(10)
	box.set_content_margin_all(12)
	panel.add_theme_stylebox_override("panel", box)
	center.add_child(panel)

	var col := VBoxContainer.new()
	col.add_theme_constant_override("separation", 6)
	panel.add_child(col)

	var title := Label.new()
	title.text = "Hotkeys"
	title.add_theme_font_size_override("font_size", 22)
	title.add_theme_color_override("font_color", Color(1, 0.84, 0.35))
	col.add_child(title)

	var arrows := Label.new()
	arrows.text = "↑ ↓ ← →  Step one tile in Timeline (hold to keep moving). Shift + ↑ ↓ ← →  Move the target tile (Enter sends it, Esc clears it)."
	arrows.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	arrows.add_theme_font_size_override("font_size", 14)
	col.add_child(arrows)

	var note := Label.new()
	note.text = "Number keys 1-9 fill the prompt with the text below; press Enter to send it. They act while the prompt is empty, holds a target coordinate, or holds another slot's text. Empty slots are ignored. They last for this game."
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.add_theme_font_size_override("font_size", 14)
	col.add_child(note)

	# The slot list scrolls on short windows, so the buttons below always stay on screen.
	var scroll := ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	scroll.custom_minimum_size = Vector2(0, min(400.0, max(160.0, get_viewport_rect().size.y - 300.0)))
	col.add_child(scroll)
	var rows := VBoxContainer.new()
	rows.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	rows.add_theme_constant_override("separation", 4)
	scroll.add_child(rows)

	for i in 9:
		var row := HBoxContainer.new()
		row.add_theme_constant_override("separation", 10)
		var num := Label.new()
		num.text = str(i + 1)
		num.custom_minimum_size = Vector2(24, 0)
		num.add_theme_font_size_override("font_size", 15)
		row.add_child(num)
		var field := LineEdit.new()
		field.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		field.placeholder_text = "(empty)"
		field.add_theme_font_size_override("font_size", 14)
		row.add_child(field)
		_fields.append(field)
		rows.add_child(row)

	var buttons := HBoxContainer.new()
	buttons.alignment = BoxContainer.ALIGNMENT_END
	buttons.add_theme_constant_override("separation", 10)
	col.add_child(buttons)
	var reset := Button.new()
	reset.text = "Reset to defaults"
	reset.pressed.connect(_on_reset)
	buttons.add_child(reset)
	var close := Button.new()
	close.text = "Close"
	close.pressed.connect(close_menu)
	buttons.add_child(close)
	var save := Button.new()
	save.text = "Save"
	save.pressed.connect(_on_save)
	buttons.add_child(save)


func open() -> void:
	_fill_fields()
	visible = true
	if not _fields.is_empty():
		_fields[0].grab_focus()


func close_menu() -> void:
	visible = false


## Esc closes the menu even while one of its fields has focus.
func _input(event: InputEvent) -> void:
	if visible and event is InputEventKey and event.pressed and not event.echo and event.keycode == KEY_ESCAPE:
		close_menu()
		get_viewport().set_input_as_handled()


func _on_dimmer_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed:
		close_menu()


func _fill_fields() -> void:
	if hotkeys == null:
		return
	for i in _fields.size():
		_fields[i].text = hotkeys.slot_text(i + 1)


func _on_save() -> void:
	if hotkeys == null:
		return
	var values: Array[String] = []
	for f in _fields:
		values.append(f.text.strip_edges())
	hotkeys.slots = values  # at once, so the keys use the new texts before the server answers
	save_requested.emit(values)
	close_menu()


func _on_reset() -> void:
	if hotkeys == null:
		return
	hotkeys.reset_to_defaults()  # the server answers with the realm's defaults
	_fill_fields()
	reset_requested.emit()
