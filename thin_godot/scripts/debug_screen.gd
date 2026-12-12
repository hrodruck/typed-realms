extends Control

## Full-screen debug viewer: the model calls of this player's own run (prompts, replies with their
## reasoning sections, timings). The data comes with each turn's response and is kept in the
## browser (see debug_log.gd); nothing is read from server logs.

signal closed

const DebugLog := preload("res://scripts/debug_log.gd")

@onready var title_label: Label = $Panel/Margin/VBox/TitleLabel
@onready var turn_list: ItemList = $Panel/Margin/VBox/ContentRow/TurnList
@onready var response_edit: TextEdit = $Panel/Margin/VBox/ContentRow/ResponseEdit
@onready var status_label: Label = $Panel/Margin/VBox/StatusLabel
@onready var close_button: Button = $Panel/Margin/VBox/ButtonRow/CloseButton

var _calls: Array = []


func _ready() -> void:
	hide()
	visible = false
	turn_list.item_selected.connect(_on_call_selected)
	close_button.pressed.connect(_on_close_pressed)


func open() -> void:
	move_to_front()
	show()
	visible = true
	turn_list.clear()  # opening shows the newest call; later refreshes keep the player's pick
	_calls = []
	_refresh()


## New ticks while the panel is open show up right away.
func refresh_if_open() -> void:
	if visible:
		_refresh()


func _refresh() -> void:
	var old_calls := _calls
	var old_selected := -1
	var picked := turn_list.get_selected_items()
	if not picked.is_empty():
		old_selected = picked[0]
	_calls = DebugLog.all().duplicate()
	if _calls.is_empty():
		turn_list.clear()
		response_edit.text = ""
		_set_status("No model calls recorded for this run yet. Play a turn, then open this again.")
		return
	var selected := selection_after_refresh(old_calls, old_selected, _calls)
	var appended := turn_list.item_count > 0 and turn_list.item_count <= _calls.size() \
			and turn_list.item_count == old_calls.size() and old_calls.size() > 0 and is_same(old_calls[0], _calls[0])
	if appended:
		for i in range(turn_list.item_count, _calls.size()):
			turn_list.add_item(DebugLog.label(_calls[i]))  # the list keeps its scroll position
	else:
		turn_list.clear()
		for call in _calls:
			turn_list.add_item(DebugLog.label(call))
	_set_status("%d model call(s) from your run, kept in this browser." % _calls.size())
	turn_list.select(selected)
	var same_call := old_selected >= 0 and old_selected < old_calls.size() and is_same(old_calls[old_selected], _calls[selected])
	if not same_call:
		turn_list.ensure_current_is_visible()
		_show_call(selected)


## Which call stays selected after the list is refreshed: the latest only while the latest was
## selected (or nothing was); otherwise the same call the player picked (found again if older
## calls were dropped; the oldest if it is gone). Pure, for tests.
static func selection_after_refresh(old_calls: Array, old_selected: int, new_calls: Array) -> int:
	if new_calls.is_empty():
		return -1
	if old_selected < 0 or old_selected >= old_calls.size() or old_selected == old_calls.size() - 1:
		return new_calls.size() - 1
	for i in new_calls.size():
		if is_same(new_calls[i], old_calls[old_selected]):
			return i
	return 0


func _on_call_selected(index: int) -> void:
	_show_call(index)


func _show_call(index: int) -> void:
	if index < 0 or index >= _calls.size():
		response_edit.text = ""
		return
	response_edit.text = DebugLog.detail(_calls[index])


func _on_close_pressed() -> void:
	hide()
	visible = false
	closed.emit()


func _set_status(text: String) -> void:
	if status_label:
		status_label.text = text
		status_label.visible = not text.is_empty()
