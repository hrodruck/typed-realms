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
	_refresh()


## New ticks while the panel is open show up right away.
func refresh_if_open() -> void:
	if visible:
		_refresh()


func _refresh() -> void:
	_calls = DebugLog.all()
	turn_list.clear()
	response_edit.text = ""
	if _calls.is_empty():
		_set_status("No model calls recorded for this run yet. Play a turn, then open this again.")
		return
	for call in _calls:
		turn_list.add_item(DebugLog.label(call))
	_set_status("%d model call(s) from your run, kept in this browser." % _calls.size())
	var last := _calls.size() - 1
	turn_list.select(last)
	turn_list.ensure_current_is_visible()
	_show_call(last)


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
