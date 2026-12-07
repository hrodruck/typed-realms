extends RefCounted
class_name DictEditorRows

## Shared key/value row helpers for cheat mode and level editor behavior sections.

const LevelData := preload("res://scripts/level_data.gd")


static func clear_container(container: VBoxContainer) -> void:
	for child in container.get_children():
		# Detach now so code that reads the rows in the same frame (assistant Accept) sees only new ones.
		container.remove_child(child)
		child.queue_free()


static func add_rule_row(container: VBoxContainer, key_text: String, value_text: String, extra: Dictionary = {}, text_key: String = "") -> HBoxContainer:
	var row := HBoxContainer.new()
	row.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_theme_constant_override("separation", 8)

	var key_edit := LineEdit.new()
	key_edit.name = "KeyEdit"
	key_edit.custom_minimum_size = Vector2(180, 0)
	key_edit.placeholder_text = "Rule name"
	key_edit.text = key_text
	key_edit.size_flags_vertical = Control.SIZE_SHRINK_CENTER

	var value_edit := TextEdit.new()
	value_edit.name = "ValueEdit"
	value_edit.placeholder_text = "Rule text..."
	value_edit.text = value_text
	value_edit.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	value_edit.custom_minimum_size = Vector2(0, 72)
	value_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	value_edit.size_flags_vertical = Control.SIZE_EXPAND_FILL

	var remove_btn := Button.new()
	remove_btn.name = "RemoveBtn"
	remove_btn.text = "✕"
	remove_btn.tooltip_text = "Remove this rule"
	remove_btn.custom_minimum_size = Vector2(36, 36)
	remove_btn.pressed.connect(func() -> void: row.queue_free())

	row.add_child(key_edit)
	row.add_child(value_edit)
	row.add_child(remove_btn)
	# The name this rule had when the row was built. A rename follows this, not the text box.
	row.set_meta("rule_source_key", key_text)
	if text_key != "" or not extra.is_empty():
		row.set_meta("rule_extra", extra.duplicate(true))
		row.set_meta("rule_text_key", text_key)
	container.add_child(row)
	return row


static func assemble_behaviors(container: VBoxContainer) -> Dictionary:
	var result := {}
	var seen: Dictionary = {}
	var renames := {}

	for row in container.get_children():
		if not row is HBoxContainer:
			continue
		var key_edit: LineEdit = row.get_node_or_null("KeyEdit")
		var value_edit: TextEdit = row.get_node_or_null("ValueEdit")
		if key_edit == null or value_edit == null:
			continue

		var key := key_edit.text.strip_edges()
		var value := value_edit.text.strip_edges()
		var extra: Dictionary = row.get_meta("rule_extra", {}) if row.has_meta("rule_extra") else {}
		var text_key := str(row.get_meta("rule_text_key", "")) if row.has_meta("rule_text_key") else ""
		var source := str(row.get_meta("rule_source_key", key)) if row.has_meta("rule_source_key") else key

		if key.is_empty() and value.is_empty() and extra.is_empty():
			continue
		if key.is_empty():
			return {"ok": false, "error": "Every rule needs a name (key)."}
		# An object rule that never had prose can be saved without inventing a text field.
		if value.is_empty() and not (text_key == "" and not extra.is_empty()):
			return {"ok": false, "error": "Rule '%s' needs text." % key}
		if seen.has(key):
			return {"ok": false, "error": "Duplicate rule name '%s'." % key}

		seen[key] = true
		result[key] = LevelData.join_rule(value, extra, text_key)
		renames[source] = key

	if result.is_empty():
		return {"ok": false, "error": "Add at least one behavior rule."}

	return {"ok": true, "behaviors": result, "renames": renames}