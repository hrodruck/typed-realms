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


func _initialize() -> void:
	# Display names
	_check(Picker.display_name("00_one_tool") == "The One Tool", "one_tool name")
	_check(Picker.display_name("01_treasure_dungeon") == "Treasure Realm", "treasure name")
	_check(Picker.display_name("99_level_template") == "Scene Template", "template name")
	_check(Picker.display_name("03_chess") == "Chess", "chess name")
	_check(Picker.display_name("05_poem") == "(prototype) Poems", "poem name")
	_check(Picker.display_name("02_dont_wake_the_dragon") == "(prototype) Don't Wake the Dragon", "dragon name")
	_check(Picker.display_name("08_bramble_hollow") == "(prototype) Bramble Hollow", "hollow name")
	_check(Picker.display_name("97_sundered_gate") == "(prototype) The Sundered Gate", "sundered gate name")
	_check(Picker.display_name("07_hall_of_inspiration") == "(prototype) Hall of Inspiration", "hall name")
	_check(Picker.display_name("10_oakhaven_square") == "(prototype) Oakhaven Square", "oakhaven name")
	_check(Picker.display_name("my_cool_level") == "My Cool Level", "fallback prettify")
	_check(Picker.display_name("07_ghost_castle_v2") == "Ghost Castle", "fallback strips number and v2")
	_check(Picker.display_name("00_one_tool_pt_br") == "The One Tool (pt-BR)", "pt-br suffix")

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
		{"name": "00_one_tool", "entrypoint": true},
		{"name": "01_treasure_dungeon", "entrypoint": true},
		{"name": "02_gate_walk", "entrypoint": false},
	])
	var labels: Array = []
	for i in range(picker.level_option.item_count):
		labels.append(picker.level_option.get_item_text(i))
	print("picker labels: ", labels)
	_check("The One Tool" in labels, "picker lists The One Tool")
	_check("Treasure Realm" in labels, "picker lists Treasure Realm")
	_check("Scene Template" in labels, "picker keeps Scene Template")
	_check(not ("00_one_tool" in labels), "no raw file names")
	var order: Array[String] = ["01_treasure_dungeon", "02_dont_wake_the_dragon", "03_chess", "99_level_template", "05_poem", "my_room", "07_hall_of_inspiration", "08_bramble_hollow", "00_one_tool"]
	order.sort_custom(Picker.picker_before)
	_check(order == ["00_one_tool", "03_chess", "99_level_template", "01_treasure_dungeon", "my_room", "02_dont_wake_the_dragon", "05_poem", "07_hall_of_inspiration", "08_bramble_hollow"], "picker order: %s" % [order])
	_check(labels.find("The One Tool") < labels.find("Scene Template") and labels.find("Scene Template") < labels.find("Treasure Realm"), "dropdown follows the picker order: %s" % [labels])
	picker.level_option.select(labels.find("Treasure Realm"))
	picker._on_play_pressed()
	_check(requested == ["01_treasure_dungeon"], "picker emits real file name, got %s" % [requested])

	# Continue only shows when the saved run belongs to the selected realm.
	picker._backend = null  # keep the real saved-run file out of this check
	picker.open_picker()
	picker.level_option.select(labels.find("The One Tool"))
	picker.set_saved_realm("01_treasure_dungeon")
	picker.set_continue_available(true)
	_check(not picker.continue_button.is_visible_in_tree(), "no Continue for another realm's saved run")
	picker.level_option.item_selected.emit(labels.find("Treasure Realm"))
	picker.level_option.select(labels.find("Treasure Realm"))
	picker.level_option.item_selected.emit(labels.find("Treasure Realm"))
	_check(picker.continue_button.is_visible_in_tree(), "Continue shown once the saved run's realm is selected")
	picker.level_option.select(labels.find("The One Tool"))
	picker.level_option.item_selected.emit(labels.find("The One Tool"))
	_check(not picker.continue_button.is_visible_in_tree(), "Continue hides again when another realm is selected")
	picker.set_saved_realm("")
	_check(picker.continue_button.is_visible_in_tree(), "a saved run of unknown realm continues from any selection")

	# Play starts the selected realm.
	picker.quick_play_button.pressed.emit()
	_check(requested.size() == 2 and requested[1] == "00_one_tool", "Play starts the selected realm (00_one_tool), got %s" % [requested])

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
