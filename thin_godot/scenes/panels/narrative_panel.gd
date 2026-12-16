extends TypewriterRichTextLabel
class_name NarrativePanel

## Player View history (client only, this session): small arrows inside the panel, beside the text,
## page back (left, older) and forward (right, newer). A new Player View jumps back to the newest.

const HISTORY_MAX := 200
const ARROW_SIZE := Vector2(20, 28)
const ARROW_INSET := 2.0

var _history: Array[String] = []
var _history_index := -1  # -1: nothing recorded yet
var _older_button: Button
var _newer_button: Button


func _ready() -> void:
	super()
	_make_room_for_arrows()
	_older_button = _make_arrow("‹", "Older Player View")
	_newer_button = _make_arrow("›", "Newer Player View")
	_older_button.pressed.connect(func() -> void: _show_history(_history_index - 1))
	_newer_button.pressed.connect(func() -> void: _show_history(_history_index + 1))
	resized.connect(_place_arrows)
	_place_arrows()
	_update_arrows()


## Narrow the text area so the arrows sit beside the text, not over it.
func _make_room_for_arrows() -> void:
	var base := get_theme_stylebox("normal")
	var box: StyleBox = base.duplicate() if base != null else StyleBoxEmpty.new()
	var room := ARROW_SIZE.x + ARROW_INSET + 2.0
	box.content_margin_left = maxf(box.content_margin_left, 0.0) + room
	box.content_margin_right = maxf(box.content_margin_right, 0.0) + room
	add_theme_stylebox_override("normal", box)


func _make_arrow(label: String, tip: String) -> Button:
	var b := Button.new()
	b.text = label
	b.tooltip_text = tip
	b.flat = true
	b.focus_mode = Control.FOCUS_NONE
	b.custom_minimum_size = ARROW_SIZE
	b.size = ARROW_SIZE
	b.add_theme_font_size_override("font_size", 22)
	b.add_theme_color_override("font_color", Color(1, 0.84, 0.35, 0.9))
	b.add_theme_color_override("font_disabled_color", Color(1, 1, 1, 0.18))
	b.mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND
	b.z_index = 1  # draw above the panel text
	add_child(b)
	return b


func _place_arrows() -> void:
	if _older_button == null:
		return
	var y := (size.y - ARROW_SIZE.y) / 2.0
	_older_button.position = Vector2(ARROW_INSET, y)
	_newer_button.position = Vector2(size.x - ARROW_SIZE.x - ARROW_INSET, y)


func update_narrative(text: String) -> void:
	set_text_with_typing(text)


## A finished Player View (not a streaming partial): keep it and show it as the newest.
func record_player_view(text: String) -> void:
	if text.strip_edges().is_empty():
		_history_index = _history.size() - 1
		_update_arrows()
		return
	if _history.is_empty() or _history[-1] != text:
		_history.append(text)
		if _history.size() > HISTORY_MAX:
			_history.pop_front()
	_history_index = _history.size() - 1
	_update_arrows()


## Back to the newest entry (a new Player View is streaming in).
func show_newest() -> void:
	_history_index = _history.size() - 1
	_update_arrows()


func _show_history(index: int) -> void:
	if index < 0 or index >= _history.size():
		return
	_history_index = index
	modulate = Color(1, 1, 1)
	set_text_instant(_history[index])
	_update_arrows()


func _update_arrows() -> void:
	if _older_button == null:
		return
	_older_button.disabled = _history_index <= 0
	_newer_button.disabled = _history_index < 0 or _history_index >= _history.size() - 1
