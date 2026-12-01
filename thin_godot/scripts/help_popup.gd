extends Control

## "How to play" popup opened by the big "?" button. Built entirely in code.
## Shows the current level's instructions (the text that used to sit in the lower-right corner)
## plus a plain-language explanation of the Recompute button.

const TITLE := "How to play"
const NO_INSTRUCTIONS := "Type what you want to do in the box at the bottom and press Enter."
const CHAIN_TEXT := "[b]Chains[/b]\nDescribe a goal and the game plays it out as a chain of actions. Any key pauses the chain. Press Enter on an empty prompt to continue, Enter with a new command to replace it, or Esc to stop."
const RECOMPUTE_TEXT := "[b]Recompute[/b]\nDidn't like how your last action played out? Press Recompute to undo it and have the game play that same action again. The game works it out from scratch, so the result can be different.\n\n• It only redoes your most recent action.\n• If that action took you into another scene, you are put back in the previous scene first.\n• It doesn't change what you typed. To try something different, just type a new action instead."

var _instructions := ""
var _body: RichTextLabel
var _close_button: Button


static func build_bbcode(instructions: String) -> String:
	var level_text := instructions.strip_edges()
	if level_text.is_empty():
		level_text = NO_INSTRUCTIONS
	return CHAIN_TEXT + "\n\n[b]This scene[/b]\n" + level_text + "\n\n" + RECOMPUTE_TEXT


func _ready() -> void:
	name = "HelpPopup"
	set_anchors_preset(Control.PRESET_FULL_RECT)
	visible = false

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
	vbox.add_theme_constant_override("separation", 14)
	margin.add_child(vbox)

	var title := Label.new()
	title.text = TITLE
	title.add_theme_font_size_override("font_size", 30)
	vbox.add_child(title)

	var scroll := ScrollContainer.new()
	scroll.custom_minimum_size = Vector2(640, 340)
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	vbox.add_child(scroll)

	_body = RichTextLabel.new()
	_body.bbcode_enabled = true
	_body.fit_content = true
	_body.scroll_active = false
	_body.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_body.add_theme_font_size_override("normal_font_size", 18)
	_body.add_theme_font_size_override("bold_font_size", 20)
	scroll.add_child(_body)

	_close_button = Button.new()
	_close_button.text = "Got it"
	_close_button.custom_minimum_size = Vector2(0, 44)
	_close_button.add_theme_font_size_override("font_size", 20)
	_close_button.pressed.connect(close)
	vbox.add_child(_close_button)

	_refresh()


func set_instructions(text: String) -> void:
	_instructions = text
	_refresh()


func open() -> void:
	_refresh()
	visible = true
	if _close_button:
		_close_button.grab_focus()


func close() -> void:
	visible = false


func _refresh() -> void:
	if _body:
		_body.text = build_bbcode(_instructions)


func _on_dimmer_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed:
		close()


func _unhandled_input(event: InputEvent) -> void:
	if visible and event.is_action_pressed("ui_cancel"):
		close()
		get_viewport().set_input_as_handled()
