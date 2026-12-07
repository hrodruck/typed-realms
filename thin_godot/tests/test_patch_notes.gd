extends SceneTree

## Headless test: patch notes data (newest first) and the start-card panel.
##   godot --headless --path thin_godot --script res://tests/test_patch_notes.gd

const PatchNotes := preload("res://scripts/patch_notes.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_check(PatchNotes.format_date("2026-11-28") == "28 Nov 2026", "ISO date is shown compactly")
	_check(PatchNotes.format_date("soon") == "soon", "unknown dates are left as written")

	# Out-of-order input is sorted newest first (date, then version).
	var shuffled := {"client_version": "1.2.0", "entries": [
		{"version": "1.0.0", "date": "2026-01-01", "items": ["old"]},
		{"version": "1.1.0", "date": "2026-11-28", "items": ["mid"]},
		{"version": "1.2.0", "date": "2026-11-28", "items": ["new"]},
		{"version": "", "date": "2026-11-28", "items": ["ignored"]},
	]}
	var tmp := "user://patch_notes_test.json"
	var file := FileAccess.open(tmp, FileAccess.WRITE)
	file.store_string(JSON.stringify(shuffled))
	file.close()
	var sorted := PatchNotes.load_data(tmp)
	var versions: Array = []
	for entry in sorted["entries"]:
		versions.append(entry["version"])
	_check(sorted["client_version"] == "1.2.0", "client version is read")
	_check(versions == ["1.2.0", "1.1.0", "1.0.0"], "newest first, got %s" % [versions])
	_check(PatchNotes.heading(sorted["entries"][0]) == "1.2.0 — 28 Nov 2026", "heading is version and date")

	var data := PatchNotes.load_data()
	_check(not str(data.get("client_version", "")).is_empty(), "shipped notes have a client version")
	_check(data["entries"].size() >= 2, "shipped notes have more than one entry")
	var prev := {"date": "9999-99-99", "version": "999.0.0"}
	var blob := ""
	for i in range(data["entries"].size()):
		var entry: Dictionary = data["entries"][i]
		_check(str(entry.get("version", "")) != "" and str(entry.get("date", "")) != "", "entry %d has version and date" % i)
		_check(entry["items"].size() > 0, "entry %s has items" % entry.get("version"))
		_check(PatchNotes._newer_first(prev, entry) or i == 0, "shipped notes are newest first at %s" % entry.get("version"))
		prev = entry
		for line in entry["items"]:
			blob += str(line).to_lower() + "\n"
	_check(str(data.get("client_version", "")) == "0.5.4", "visible client version is 0.5.4")
	_check(data["entries"][0]["version"] == "0.5.4", "0.5.4 is listed first")
	_check(blob.contains("prototype"), "notes mention the prototype realms")
	_check(blob.contains("instead of an arch"), "notes mention the Gallery darkness fix")
	_check(blob.contains("discord"), "notes mention the Discord button")
	_check(blob.contains("grid") and blob.contains("brush") and blob.contains("undo"), "notes mention the grid tools")
	_check(blob.contains("start screen"), "notes mention the redesigned start screen")
	_check(blob.contains("4000"), "notes mention the 4000-character rule limit")
	_check(not blob.contains("2000"), "notes no longer mention the old 2000-character cap")
	_check(blob.contains("command history"), "notes mention command history")
	_check(blob.contains("realm picker") or blob.contains("start-card"), "notes mention the start-card realm picker")
	_check(blob.contains("long-rule") or blob.contains("long rule") or blob.contains("very long rules"), "notes mention long-rule levels")
	_check(blob.contains("realm") and blob.contains("scene"), "notes mention realm/scene wording")
	_check(blob.contains("combat") and blob.contains("action"), "notes mention the combat damage cap")
	_check(blob.contains("bold") or blob.contains("**bold**"), "notes mention bold rendering")

	var scene: PackedScene = load("res://scenes/panels/PlayLevelPicker.tscn")
	_check(scene != null, "picker scene loads")
	var picker = scene.instantiate()
	root.add_child(picker)
	# A headless window is only 64x64, so give the picker the web export's default size by hand.
	picker.set_anchors_preset(Control.PRESET_TOP_LEFT)
	picker.size = Vector2(1600, 700)
	await process_frame
	picker.open_picker()
	_check(picker.visible and picker.patch_notes_panel != null and picker.patch_notes_panel.is_visible_in_tree(), "patch notes panel is on the start card")
	_check(picker.client_version_label != null and picker.client_version_label.is_visible_in_tree(), "client version is visible")
	_check(str(picker.client_version_label.text).contains(str(data["client_version"])), "visible version matches the data file")
	var scroll = picker.patch_notes_panel.find_child("NotesScroll", true, false)
	_check(scroll is ScrollContainer, "notes are in a scroll container")
	_check(picker.find_child("HoverPreview", true, false) == null, "no hover preview on the start screen")
	# The notes sit beside the start card, not stacked over it.
	var card := picker.find_child("StartCard", true, false)
	_check(card != null and picker.patch_notes_panel.get_parent() == card.get_parent(), "notes sit beside the start card")
	_check(picker.patch_notes_panel.get_index() < card.get_index(), "notes are to the left of the start card")

	# Wide window: notes and card side by side without overlap.
	await process_frame
	var notes_rect: Rect2 = picker.patch_notes_panel.get_global_rect()
	var card_rect: Rect2 = card.get_global_rect()
	_check(notes_rect.end.x <= card_rect.position.x, "notes do not overlap the card")
	# Narrow window: the notes give way and the card stays whole.
	picker.size = Vector2(600, 600)
	await process_frame
	await process_frame
	_check(not picker.patch_notes_panel.visible, "notes hide in a narrow window")
	_check(card.get_global_rect().position.x >= 0.0 and card.get_global_rect().end.x <= 600.0, "card fits a narrow window")

	print("patch notes test failures: %d" % _failures)
	quit(1 if _failures > 0 else 0)
