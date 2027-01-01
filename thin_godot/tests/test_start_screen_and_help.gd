extends SceneTree

## Headless test: the start card (realm dropdown, Play, Continue), display names, help popup text.
##   godot --headless --path thin_godot --script res://tests/test_start_screen_and_help.gd

const Picker := preload("res://scenes/play_level_picker.gd")
const HelpPopup := preload("res://scripts/help_popup.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _title_texts(node: Node) -> Array:
	var out: Array = []
	if node is Label and (node as Label).get_theme_font_size("font_size") >= 30:
		out.append((node as Label).text)
	for c in node.get_children():
		out.append_array(_title_texts(c))
	return out


func _initialize() -> void:
	# Display names
	_check(Picker.display_name("00_prompt_warrior") == "Prompt Warrior", "prompt warrior name")
	_check(Picker.display_name("01_treasure_dungeon") == "Treasure Dungeon", "treasure name")
	_check(Picker.display_name("99_level_template") == "Scene Template", "template name")
	_check(Picker.display_name("03_chess") == "Chess", "chess name")
	_check(Picker.display_name("10_oakhaven_square") == "Oakhaven Square", "oakhaven name")
	_check(Picker.display_name("my_cool_level") == "My Cool Level", "fallback prettify")
	_check(Picker.display_name("07_ghost_castle_v2") == "Ghost Castle", "fallback strips number and v2")
	_check(Picker.display_name("00_prompt_warrior_pt_br") == "Prompt Warrior (pt-BR)", "pt-br suffix")

	# Picker scene
	var scene: PackedScene = load("res://scenes/panels/PlayLevelPicker.tscn")
	_check(scene != null, "picker scene loads")
	var picker = scene.instantiate()
	root.add_child(picker)
	await process_frame
	var requested: Array = []
	picker.play_requested.connect(func(n): requested.append(n))
	picker.open_picker()
	_check(picker.visible, "picker visible after open")
	_check(picker.quick_play_button.is_visible_in_tree(), "Play button visible first")
	_check(picker.level_option.is_visible_in_tree(), "realm dropdown is on the start card")
	_check(picker.get("more_levels_button") == null, "no More realms screen any more")
	_check(not picker.continue_button.is_visible_in_tree(), "no Continue without a saved run")
	var continued: Array = []
	picker.continue_requested.connect(func(): continued.append(true))
	picker.set_continue_available(true)
	_check(picker.continue_button.is_visible_in_tree(), "Continue shown for a saved run")
	picker.continue_button.pressed.emit()
	_check(continued.size() == 1 and not picker.visible, "Continue asks to load the run")
	picker.open_picker()
	picker.set_continue_available(false)
	_check(not picker.continue_button.is_visible_in_tree(), "Continue hidden once the run is gone")
	picker._on_catalog_received([
		{"name": "99_level_template", "entrypoint": true},
		{"name": "00_prompt_warrior", "entrypoint": true},
		{"name": "10_oakhaven_square", "entrypoint": true},
		{"name": "03_chess", "entrypoint": true},
		{"name": "02_gate_walk", "entrypoint": false},
	])
	var labels: Array = []
	for i in range(picker.level_option.item_count):
		labels.append(picker.level_option.get_item_text(i))
	print("picker labels: ", labels)
	_check("Prompt Warrior" in labels, "picker lists Prompt Warrior")
	_check("Oakhaven Square" in labels, "picker lists Oakhaven Square")
	_check("Typed Realms" in _title_texts(picker), "main menu title is Typed Realms")
	_check(not "Prompt Warrior" in _title_texts(picker), "main menu title is not Prompt Warrior")
	_check("Scene Template" in labels, "picker keeps Scene Template")
	_check(not ("00_prompt_warrior" in labels), "no raw file names")
	var order: Array[String] = ["99_level_template", "my_room", "03_chess", "10_oakhaven_square", "00_prompt_warrior"]
	order.sort_custom(Picker.picker_before)
	_check(order == ["00_prompt_warrior", "10_oakhaven_square", "03_chess", "99_level_template", "my_room"], "picker order: %s" % [order])
	_check(labels == ["Prompt Warrior", "Oakhaven Square", "Chess", "Scene Template"], "dropdown follows the picker order: %s" % [labels])
	picker.level_option.select(labels.find("Oakhaven Square"))
	picker._on_play_pressed()
	_check(requested == ["10_oakhaven_square"], "picker emits real file name, got %s" % [requested])

	# Continue only shows when the saved run belongs to the selected realm.
	picker._backend = null  # keep the real saved-run file out of this check
	picker.open_picker()
	picker.level_option.select(labels.find("Prompt Warrior"))
	picker.set_saved_realm("10_oakhaven_square")
	picker.set_continue_available(true)
	_check(not picker.continue_button.is_visible_in_tree(), "no Continue for another realm's saved run")
	picker.level_option.item_selected.emit(labels.find("Oakhaven Square"))
	picker.level_option.select(labels.find("Oakhaven Square"))
	picker.level_option.item_selected.emit(labels.find("Oakhaven Square"))
	_check(picker.continue_button.is_visible_in_tree(), "Continue shown once the saved run's realm is selected")
	picker.level_option.select(labels.find("Prompt Warrior"))
	picker.level_option.item_selected.emit(labels.find("Prompt Warrior"))
	_check(not picker.continue_button.is_visible_in_tree(), "Continue hides again when another realm is selected")
	picker.set_saved_realm("")
	_check(picker.continue_button.is_visible_in_tree(), "a saved run of unknown realm continues from any selection")

	# Play starts the selected realm.
	picker.quick_play_button.pressed.emit()
	_check(requested.size() == 2 and requested[1] == "00_prompt_warrior", "Play starts the selected realm (00_prompt_warrior), got %s" % [requested])

	# Help popup
	var popup = HelpPopup.new()
	root.add_child(popup)
	await process_frame
	popup.set_instructions("Move with arrows.")
	popup.open()
	_check(popup.visible, "popup opens")
	var text: String = HelpPopup.build_bbcode("Move with arrows.")
	_check(text.contains("Move with arrows."), "popup has level help")
	_check(not text.contains("Recompute"), "popup no longer describes Recompute")
	_check(text.contains("chain of actions"), "popup explains chains")
	_check(text.contains("Any key pauses"), "popup explains pausing a chain")
	_check(text.contains("Click a tile") and text.contains("Arrow keys"), "popup explains grid clicks and keys")
	_check(HelpPopup.build_bbcode("").contains(HelpPopup.NO_INSTRUCTIONS), "fallback text")
	popup.close()
	_check(not popup.visible, "popup closes")

	print("start/help test failures: %d" % _failures)
	quit(1 if _failures > 0 else 0)
