extends Control

## Full-screen debug viewer — per-turn inner simulator response bodies.

signal closed

@onready var title_label: Label = $Panel/Margin/VBox/TitleLabel
@onready var turn_list: ItemList = $Panel/Margin/VBox/ContentRow/TurnList
@onready var response_edit: TextEdit = $Panel/Margin/VBox/ContentRow/ResponseEdit
@onready var status_label: Label = $Panel/Margin/VBox/StatusLabel
@onready var close_button: Button = $Panel/Margin/VBox/ButtonRow/CloseButton

var _backend
var _turns: Array = []
var _is_busy := false


func _ready() -> void:
	_backend = BackendClient
	hide()
	visible = false

	turn_list.item_selected.connect(_on_turn_selected)
	close_button.pressed.connect(_on_close_pressed)

	if _backend:
		if _backend.has_signal("debug_turns_received"):
			_backend.debug_turns_received.connect(_on_debug_turns_received)
		if _backend.has_signal("error_occurred"):
			_backend.error_occurred.connect(_on_backend_error)


func open() -> void:
	move_to_front()
	show()
	visible = true
	_turns.clear()
	turn_list.clear()
	response_edit.text = ""
	_set_status("Turn logs are on the server disk (llm_logs), not in this client.")


func _fetch_turns() -> void:
	if _is_busy:
		return
	if _backend == null or not _backend.has_method("fetch_debug_turns"):
		_set_status("Debug API unavailable.")
		return
	if _backend.session_id.is_empty():
		_set_status("No active session.")
		return
	_is_busy = true
	_backend.fetch_debug_turns()


func _on_debug_turns_received(data: Dictionary) -> void:
	_is_busy = false
	_turns = data.get("turns", [])
	turn_list.clear()
	response_edit.text = ""

	if _turns.is_empty():
		_set_status("No simulator turns recorded yet.")
		return

	for i in range(_turns.size()):
		var turn: Dictionary = _turns[i]
		var turn_no: int = int(turn.get("turn_number", i + 1))
		var cmd: String = str(turn.get("command", ""))
		var kind: String = str(turn.get("kind", "turn"))
		var label := "Turn %d — %s" % [turn_no, cmd]
		if kind == "recompute":
			label += " [recompute]"
		elif kind == "start":
			label = "Start — %s" % cmd
		var tag := _routing_tag(turn)
		if not tag.is_empty():
			label += " [%s]" % tag
		turn_list.add_item(label)

	_set_status("%d turn(s)" % _turns.size())
	var last_idx := _turns.size() - 1
	turn_list.select(last_idx)
	_show_turn(last_idx)


func _on_turn_selected(index: int) -> void:
	_show_turn(index)


func _show_turn(index: int) -> void:
	if index < 0 or index >= _turns.size():
		response_edit.text = ""
		return
	var turn: Dictionary = _turns[index]
	var body := str(turn.get("response_body", ""))
	var routing := _routing_line(turn)
	response_edit.text = (routing + "\n\n" + body) if not routing.is_empty() else body


func _routing_tag(turn: Dictionary) -> String:
	if not turn.has("escalated") or turn["escalated"] == null:
		return ""
	return "escalated" if bool(turn["escalated"]) else "router"


func _routing_line(turn: Dictionary) -> String:
	if not turn.has("escalated") or turn["escalated"] == null:
		return ""
	var parts: PackedStringArray = []
	parts.append("Escalated: yes" if bool(turn["escalated"]) else "Escalated: no")
	var model := str(turn.get("model", "")).strip_edges()
	if not model.is_empty():
		parts.append("Model: %s" % model)
	if turn.get("router_ms") != null:
		parts.append("Router: %.0f ms" % float(turn["router_ms"]))
	return "  ".join(parts)


func _on_backend_error(message: String) -> void:
	if not visible:
		return
	_is_busy = false
	_set_status(message)


func _on_close_pressed() -> void:
	hide()
	visible = false
	closed.emit()


func _set_status(text: String) -> void:
	if status_label:
		status_label.text = text
		status_label.visible = not text.is_empty()