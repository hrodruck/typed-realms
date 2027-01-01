extends TypewriterRichTextLabel
class_name NarrativePanel

## Player View history (client only, this session): small arrows inside the panel, beside the text,
## page back (Previous / older) and forward (Next / newer). A Latest button jumps to the newest view.
## When the player is reading a past entry, new ticks stay pinned on that entry until they navigate away.

const HISTORY_MAX := 200
const ARROW_SIZE := Vector2(20, 28)
const ARROW_INSET := 2.0
const SCROLLBAR_ROOM := 12.0
const LATEST_HEIGHT := 22.0
const LATEST_INSET := 4.0
const PlayerPrefs := preload("res://scripts/player_prefs.gd")

var _history: Array[String] = []
var _history_index := -1  # -1: nothing recorded yet
var _follow_latest := true
var _older_button: Button
var _newer_button: Button
var _latest_button: Button
var _ambient_text := ""  # latest ambient line, shown in gray inside this same scrolling box
var _main_source := ""  # the main narration as last set, before ambient lines are appended
var _last_rendered := ""  # what this panel last wrote, to tell outside writes apart


func _ready() -> void:
	super()
	_make_room_for_arrows()
	_older_button = _make_arrow("‹", "Previous Player View")
	_newer_button = _make_arrow("›", "Next Player View")
	_latest_button = _make_latest()
	_older_button.pressed.connect(func() -> void: _show_history(_history_index - 1))
	_newer_button.pressed.connect(func() -> void: _show_history(_history_index + 1))
	_latest_button.pressed.connect(show_newest)
	resized.connect(_place_controls)
	_place_controls()
	_update_arrows()


## Narrow the text area so the arrows and Latest sit beside the text, not over it.
## RichTextLabel draws its text inside the "normal" style box, so every style it can show gets the room.
func _make_room_for_arrows() -> void:
	var room := ARROW_SIZE.x + ARROW_INSET + 2.0
	for style_name in ["normal", "focus", "read_only"]:
		var base := get_theme_stylebox(style_name)
		var box: StyleBox = base.duplicate() if base != null else StyleBoxEmpty.new()
		box.content_margin_left = maxf(box.content_margin_left, 0.0) + room
		box.content_margin_right = maxf(box.content_margin_right, 0.0) + room + SCROLLBAR_ROOM
		box.content_margin_bottom = maxf(box.content_margin_bottom, 0.0) + LATEST_HEIGHT + LATEST_INSET + 8.0
		add_theme_stylebox_override(style_name, box)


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


func _make_latest() -> Button:
	var b := Button.new()
	b.name = "LatestButton"
	b.flat = true
	b.focus_mode = Control.FOCUS_NONE
	b.custom_minimum_size = Vector2(72, LATEST_HEIGHT)
	b.add_theme_font_size_override("font_size", 13)
	b.add_theme_color_override("font_color", Color(1, 0.84, 0.35, 0.95))
	b.add_theme_color_override("font_disabled_color", Color(1, 1, 1, 0.22))
	b.mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND
	b.z_index = 1
	add_child(b)
	return b


func _place_controls() -> void:
	if _older_button == null:
		return
	var y := (size.y - ARROW_SIZE.y) / 2.0
	_older_button.position = Vector2(ARROW_INSET, y)
	_newer_button.position = Vector2(size.x - ARROW_SIZE.x - ARROW_INSET, y)
	if _latest_button:
		var latest_w := maxf(_latest_button.get_combined_minimum_size().x, 72.0)
		var latest_h := maxf(_latest_button.get_combined_minimum_size().y, LATEST_HEIGHT)
		_latest_button.size = Vector2(latest_w, latest_h)
		_latest_button.position = Vector2(
			maxf(ARROW_INSET, size.x - latest_w - LATEST_INSET),
			maxf(0.0, size.y - latest_h - LATEST_INSET)
		)
func set_ambient_narrative(text: String) -> void:
	var clean := text.strip_edges().replace("\n", " ")
	if clean == _ambient_text:
		return
	_ambient_text = clean
	if is_pinned():
		return
	_sync_main_source()
	super.set_text_instant(_compose(_main_source))
	_last_rendered = text


## If something set the text directly, that text is the new main narration.
func _sync_main_source() -> void:
	if text != _last_rendered:
		_main_source = text


## Main narration followed by the latest ambient line in gray, in the same box.
func _compose(main: String) -> String:
	if _ambient_text.is_empty():
		return main
	var ambient := "[color=#8f949c]" + _ambient_text + "[/color]"
	if main.strip_edges().is_empty():
		return ambient
	return main + "\n\n" + ambient


func set_text_with_typing(new_text: String) -> void:
	_main_source = new_text
	super.set_text_with_typing(_compose(new_text))
	_last_rendered = text


func set_text_instant(new_text: String) -> void:
	_main_source = new_text
	super.set_text_instant(_compose(new_text))
	_last_rendered = text


func update_narrative(text: String) -> void:
	if is_pinned():
		return
	set_text_with_typing(text)


## True when the player is reading a past Player View, not the newest entry.
func is_pinned() -> bool:
	return not _follow_latest and _history_index >= 0 and _history_index < _history.size() - 1


## Live streamed text: only replace the display when following the newest entry.
func show_live_text(text: String) -> void:
	if is_pinned():
		_update_arrows()
		return
	modulate = Color(1, 1, 1)
	set_text_instant(text)


## A finished Player View (not a streaming partial): keep it. Stay pinned if the player is reading the past.
func record_player_view(text: String) -> void:
	if text.strip_edges().is_empty():
		if _follow_latest:
			_history_index = _history.size() - 1
		_update_arrows()
		return
	var appended := false
	if _history.is_empty() or _history[-1] != text:
		_history.append(text)
		appended = true
		if _history.size() > HISTORY_MAX:
			_history.pop_front()
			if _history_index > 0:
				_history_index -= 1
	if _follow_latest or _history_index < 0:
		_history_index = _history.size() - 1
		_follow_latest = true
	elif appended:
		_history_index = clampi(_history_index, 0, _history.size() - 1)
	_update_arrows()


## Jump to the newest entry and resume auto-follow.
func show_newest() -> void:
	_follow_latest = true
	_history_index = _history.size() - 1
	if _history_index >= 0:
		modulate = Color(1, 1, 1)
		set_text_instant(_history[_history_index])
	_update_arrows()


func _show_history(index: int) -> void:
	if index < 0 or index >= _history.size():
		return
	_history_index = index
	_follow_latest = index >= _history.size() - 1
	modulate = Color(1, 1, 1)
	if _follow_latest:
		set_text_instant(_history[index])
	else:
		# A past entry is shown as it was, without the current ambient line.
		_main_source = _history[index]
		super.set_text_instant(_history[index])
		_last_rendered = text
	_update_arrows()


func _newer_count() -> int:
	if _history_index < 0:
		return 0
	return maxi(0, _history.size() - 1 - _history_index)


func _latest_label() -> String:
	var newer := _newer_count()
	var portuguese := PlayerPrefs.language() == "Português (BR)"
	var base := "Mais recente" if portuguese else "Latest"
	if newer > 0:
		return "%s (%d)" % [base, newer]
	return base


func _update_arrows() -> void:
	if _older_button == null:
		return
	_older_button.disabled = _history_index <= 0
	_newer_button.disabled = _history_index < 0 or _history_index >= _history.size() - 1
	if _latest_button:
		var on_latest := _history_index < 0 or _history_index >= _history.size() - 1
		_latest_button.disabled = on_latest
		_latest_button.text = _latest_label()
		_latest_button.tooltip_text = "Mais recente Player View" if PlayerPrefs.language() == "Português (BR)" else "Jump to the latest Player View"
		_latest_button.modulate = Color(1, 1, 1, 0.45) if on_latest else Color(1, 1, 1, 1)
		_place_controls()
