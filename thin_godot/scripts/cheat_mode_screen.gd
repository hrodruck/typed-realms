extends Control

## Full-screen cheat-mode overlay for viewing/editing session behaviors.

signal closed

@onready var title_label: Label = $Panel/Margin/VBox/TitleLabel
@onready var rules_container: VBoxContainer = $Panel/Margin/VBox/Scroll/RulesContainer
@onready var error_label: Label = $Panel/Margin/VBox/ErrorLabel
@onready var status_label: Label = $Panel/Margin/VBox/StatusLabel
@onready var save_button: Button = $Panel/Margin/VBox/ButtonRow/SaveButton
@onready var reset_button: Button = $Panel/Margin/VBox/ButtonRow/ResetButton
@onready var cancel_button: Button = $Panel/Margin/VBox/ButtonRow/CancelButton
@onready var add_rule_button: Button = $Panel/Margin/VBox/AddRuleButton

var _backend  # BackendClient autoload
var _is_busy := false


func _ready() -> void:
	_backend = BackendClient
	hide()
	visible = false

	save_button.pressed.connect(_on_save_pressed)
	reset_button.pressed.connect(_on_reset_pressed)
	cancel_button.pressed.connect(_on_cancel_pressed)
	add_rule_button.pressed.connect(_on_add_rule_pressed)

	if _backend:
		if _backend.has_signal("behaviors_received"):
			_backend.behaviors_received.connect(_on_behaviors_received)
		if _backend.has_signal("behaviors_updated"):
			_backend.behaviors_updated.connect(_on_behaviors_updated)
		if _backend.has_signal("behaviors_rejected"):
			_backend.behaviors_rejected.connect(_on_behaviors_rejected)
		if _backend.has_signal("error_occurred"):
			_backend.error_occurred.connect(_on_backend_error)


func open() -> void:
	_clear_error()
	_set_busy(true, "Loading behaviors...")
	_clear_rules()
	show()
	visible = true

	if _backend and _backend.has_method("fetch_behaviors"):
		_backend.fetch_behaviors()
	else:
		_show_error("Backend client does not support cheat mode.")
		_set_busy(false)


func close() -> void:
	hide()
	visible = false
	_set_busy(false)
	closed.emit()


func _on_behaviors_received(data: Dictionary) -> void:
	_set_busy(false)
	var level_name: String = str(data.get("level_name", "unknown"))
	title_label.text = "Cheat Mode — %s" % level_name

	var behaviors: Dictionary = data.get("behaviors", {})
	_populate_rules(behaviors)


func _on_behaviors_updated(_data: Dictionary) -> void:
	_set_busy(false)
	close()


func _on_behaviors_rejected(detail: String) -> void:
	_set_busy(false)
	_show_error("Rejected: %s" % detail)


func _on_backend_error(message: String) -> void:
	if not visible:
		return
	_set_busy(false)
	_show_error(message)


func _on_save_pressed() -> void:
	if _is_busy:
		return

	var assembled := _assemble_behaviors_from_rows()
	if assembled.has("_error"):
		return

	_set_busy(true, "Checking content safety...")
	if _backend and _backend.has_method("update_behaviors"):
		_backend.update_behaviors(assembled)


func _on_reset_pressed() -> void:
	if _is_busy:
		return

	_set_busy(true, "Restoring original behaviors...")
	if _backend and _backend.has_method("reset_behaviors"):
		_backend.reset_behaviors()


func _on_cancel_pressed() -> void:
	if _is_busy:
		return
	close()


func _on_add_rule_pressed() -> void:
	if _is_busy:
		return
	_add_rule_row("", "")
	var rows = rules_container.get_children()
	if rows.size() > 0:
		var last_row = rows[rows.size() - 1]
		var key_edit = last_row.get_node_or_null("KeyEdit")
		if key_edit:
			key_edit.grab_focus()


func _populate_rules(behaviors: Dictionary) -> void:
	_clear_rules()
	for key in behaviors.keys():
		_add_rule_row(str(key), str(behaviors[key]))


func _clear_rules() -> void:
	DictEditorRows.clear_container(rules_container)


func _add_rule_row(key_text: String, value_text: String) -> void:
	DictEditorRows.add_rule_row(rules_container, key_text, value_text)


func _assemble_behaviors_from_rows() -> Dictionary:
	_clear_error()
	var result := DictEditorRows.assemble_behaviors(rules_container)
	if not result.get("ok", false):
		_show_error(str(result.get("error", "")))
		return {"_error": true}
	return result.get("behaviors", {})


func _set_busy(busy: bool, status_text: String = "") -> void:
	_is_busy = busy
	save_button.disabled = busy
	reset_button.disabled = busy
	cancel_button.disabled = busy
	add_rule_button.disabled = busy
	status_label.text = status_text
	status_label.visible = not status_text.is_empty()


func _show_error(message: String) -> void:
	error_label.text = message
	error_label.visible = not message.is_empty()


func _clear_error() -> void:
	_show_error("")