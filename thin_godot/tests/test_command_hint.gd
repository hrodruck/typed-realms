extends SceneTree

## Headless test: the command box suggestion and what an empty Enter sends, in single-player and
## multiplayer; the guest's Multiplayer settings dialog and Save name.
##   godot --headless --path thin_godot --script res://tests/test_command_hint.gd

var _failures := 0
var _sent: Array = []


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _dialog_has_label(dialog: Node, text: String) -> bool:
	for n in dialog.find_children("*", "Label", true, false):
		if (n as Label).text == text:
			return true
	return false


func _invite_separator_index(main: Node) -> int:
	var box: Node = main._invite_box
	if box == null:
		return -1
	for i in box.get_child_count():
		if box.get_child(i) is HSeparator:
			return i
	return -1


func _invite_child_index(main: Node, node: Node) -> int:
	var box: Node = main._invite_box
	if box == null or node == null:
		return -1
	var cur: Node = node
	while cur != null and cur.get_parent() != box:
		cur = cur.get_parent()
	if cur == null:
		return -1
	return cur.get_index()


class FakeBackend extends Node:
	signal state_received(state)
	signal poll_received(state)
	signal session_gone(message)
	signal member_name_saved(name)
	var session_id := "sid1"
	var member_id := "m1"
	var sent: Array = []
	var saved_names: Array = []

	func send_player_command(cmd: String, _chain: bool = false) -> void:
		sent.append(cmd)

	func is_turn_busy() -> bool:
		return false

	func set_member_name(n: String) -> void:
		saved_names.append(n)


func _state(extra: Dictionary) -> Dictionary:
	var s := {"turn_number": 2, "chain_tick": 1, "grid": [["Floor"]], "objects": {"Floor": {}}, "level_name": "x",
		"members": [{"name": "Ana", "host": true}], "multiplayer": false, "world_version": 3}
	s.merge(extra, true)
	return s


func _initialize() -> void:
	var main = load("res://scenes/main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	await process_frame
	var fake := FakeBackend.new()
	root.add_child(fake)
	main._backend = fake

	# Single-player: the queued next action is the hint, and empty Enter plays it now.
	main._on_state_received(_state({"pending_actions": "Continue walking north", "reaction_window_ms": 30000}))
	_check(main.input_buffer.placeholder_text == "Continue walking north", "single-player hint is the queued action: " + main.input_buffer.placeholder_text)
	main.input_buffer.text = ""
	main._submit_command()
	_check(fake.sent == ["Continue walking north"], "empty Enter plays the queued action: %s" % [fake.sent])

	# Single-player, nothing queued: the hint is "I wait" and empty Enter sends it.
	fake.sent.clear()
	main._on_state_received(_state({"turn_number": 3, "world_version": 4, "pending_actions": "", "chain_tick": 0}))
	_check(main.input_buffer.placeholder_text == "I wait", "no queued action: I wait")
	main._submit_command()
	_check(fake.sent == ["I wait"], "empty Enter sends the hint: %s" % [fake.sent])

	# The opening instruction is never sent as such: before the first tick an empty Enter sends "wait".
	fake.sent.clear()
	main._past_first_tick = false
	main.input_buffer.placeholder_text = main.FIRST_TICK_PLACEHOLDER
	main._submit_command()
	_check(fake.sent == ["wait"], "empty Enter before the first tick sends wait: %s" % [fake.sent])

	# Multiplayer: each player's own line; the shared text is not shown.
	var mp_state := _state({"turn_number": 4, "world_version": 5, "multiplayer": true,
		"members": [{"name": "Ana", "host": true}, {"name": "Bo", "host": false}],
		"pending_actions": "Ana: open the chest\nBo: knock", "suggestion": "knock",
		"you": {"name": "Bo", "body": "Bo", "host": false}, "objects": {"Floor": {}, "Bo": {}}})
	main._on_state_received(mp_state)
	_check(main.input_buffer.placeholder_text == "knock", "multiplayer hint is the player's own line: " + main.input_buffer.placeholder_text)
	fake.sent.clear()
	main._submit_command()
	_check(fake.sent == ["knock"], "multiplayer empty Enter sends the player's suggestion: %s" % [fake.sent])
	main._on_state_received(_state({"turn_number": 5, "world_version": 6, "multiplayer": true,
		"members": [{"name": "Ana", "host": true}, {"name": "Bo", "host": false}], "pending_actions": "walk", "suggestion": "",
		"you": {"name": "Bo", "body": "Bo", "host": false}, "objects": {"Floor": {}, "Bo": {}}}))
	_check(main.input_buffer.placeholder_text == "I wait", "no line for this player: I wait")
	fake.sent.clear()
	main._submit_command()
	_check(fake.sent == ["I wait"], "multiplayer empty Enter sends I wait: %s" % [fake.sent])

	# A guest opens Multiplayer settings and saves a name.
	_check(main.play_together_button != null, "the Multiplayer settings button exists")
	_check(main.play_together_button.text == "Multiplayer settings", "the button is labeled Multiplayer settings")
	main._mp_my_name = "Bo"
	main._mp_invited = false
	main._invite_name_edit.text = ""
	main._open_invite_dialog()
	await process_frame
	_check(main._invite_dialog.visible, "the guest can open Multiplayer settings")
	_check(main._invite_dialog.title == "Multiplayer settings", "the dialog title is Multiplayer settings")
	_check(_dialog_has_label(main._invite_dialog, "Invite friends"), "the dialog has an Invite friends heading")
	_check(_dialog_has_label(main._invite_dialog, "Your character"), "the dialog has a Your character heading")
	_check(main._invite_intro_label.text.contains("Send this link to a friend"), "non-persistent helper text is about the invite link")
	_check(not main._invite_resume_row.visible, "non-persistent worlds hide the resume code")
	_check(_invite_child_index(main, main._invite_copy_button) < _invite_separator_index(main), "Copy link sits in the invite section above the separator")
	_check(_invite_child_index(main, main._invite_name_edit) > _invite_separator_index(main), "the name editor sits in Your character below the separator")
	_check(main._invite_name_edit.text == "Bo", "the dialog shows the guest's own name: " + main._invite_name_edit.text)
	main._invite_name_edit.text = "Cy"
	for b in main._invite_dialog.find_children("*", "Button", true, false):
		if (b as Button).text == "Save name":
			(b as Button).pressed.emit()
	_check(fake.saved_names == ["Cy"], "Save name sends the guest's name: %s" % [fake.saved_names])
	main._on_member_name_saved("Cy")  # what the backend signal calls
	_check(main._mp_my_name == "Cy", "the saved name is kept")

	# Persistent worlds keep the resume code with the player's own info, not next to the realm link.
	main._on_state_received(_state({"turn_number": 6, "world_version": 7, "persistent_world": "oakhaven",
		"resume_code": "OAK-TEST", "level_name": "10_oakhaven_square",
		"objects": {"Floor": {}, "Bo": {"state": "warrior; ControlledBy: Cy"}}}))
	main._open_invite_dialog()
	await process_frame
	_check(main._invite_intro_label.text == "Send this realm link to a friend so they can join the shared world.",
		"persistent helper text is only about the realm link")
	_check(main._invite_link_edit.text.contains("level=10_oakhaven_square"), "persistent share uses the realm link")
	_check(not main._invite_link_edit.text.contains("join="), "persistent share link has no join id")
	_check(main._invite_resume_hint.visible, "persistent worlds show the private resume-code hint")
	_check(main._invite_resume_hint.text.contains("don't share"), "resume-code hint says the code is private")
	_check(main._invite_resume_row.visible, "persistent worlds show the resume code")
	_check(main._invite_resume_label.text == "OAK-TEST", "resume code is shown without looking like a share field: " + main._invite_resume_label.text)
	_check(_invite_child_index(main, main._invite_copy_button) < _invite_separator_index(main), "the realm link stays in Invite friends")
	_check(_invite_child_index(main, main._invite_resume_copy) > _invite_separator_index(main), "Copy code sits with Your character")
	_check(_invite_child_index(main, main._invite_resume_copy) > _invite_child_index(main, main._invite_name_edit), "the resume code is grouped after the name editor")
	_check(_invite_child_index(main, main._invite_members_label) > _invite_child_index(main, main._invite_resume_copy), "the players list sits after the personal resume code")

	main.queue_free()
	fake.queue_free()
	await process_frame
	print("command hint test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)
