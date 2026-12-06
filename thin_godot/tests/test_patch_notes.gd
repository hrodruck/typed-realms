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
	# The last good server answer is cached, and an empty or unreadable one never replaces it.
	var tmp := "user://patch_notes_test.json"
	DirAccess.remove_absolute(ProjectSettings.globalize_path(tmp))
	_check(PatchNotes.load_data(tmp)["entries"].is_empty(), "no cache gives empty notes")
	PatchNotes.save_cache(shuffled, tmp)
	var sorted := PatchNotes.load_data(tmp)
	var versions: Array = []
	for entry in sorted["entries"]:
		versions.append(entry["version"])
	_check(sorted["client_version"] == "1.2.0", "client version is read")
	_check(versions == ["1.2.0", "1.1.0", "1.0.0"], "newest first, got %s" % [versions])
	_check(PatchNotes.heading(sorted["entries"][0]) == "1.2.0 — 28 Nov 2026", "heading is version and date")
	PatchNotes.save_cache({"client_version": "", "entries": []}, tmp)
	_check(PatchNotes.load_data(tmp)["entries"].size() == 3, "an empty answer keeps the cached notes")
	_check(PatchNotes.parse("not a dictionary")["entries"].is_empty(), "unreadable notes are empty")
	DirAccess.remove_absolute(ProjectSettings.globalize_path(tmp))
	var data := sorted

	var scene: PackedScene = load("res://scenes/panels/PlayLevelPicker.tscn")
	_check(scene != null, "picker scene loads")
	var picker = scene.instantiate()
	root.add_child(picker)
	# A headless window is only 64x64, so give the picker the web export's default size by hand.
	picker.set_anchors_preset(Control.PRESET_TOP_LEFT)
	picker.size = Vector2(1600, 700)
	await process_frame
	picker.open_picker()
	picker.show_patch_notes(data)
	_check(picker.visible and picker.patch_notes_panel != null and picker.patch_notes_panel.is_visible_in_tree(), "patch notes panel is on the start card")
	_check(picker.client_version_label != null and picker.client_version_label.is_visible_in_tree(), "client version is visible")
	_check(str(picker.client_version_label.text).contains(str(data["client_version"])), "visible version matches the notes")
	var notes_list = picker.patch_notes_panel.find_child("NotesList", true, false)
	_check(notes_list != null and notes_list.get_child_count() >= 3, "the notes are listed")
	# No notes at all (server out of reach, nothing cached): a short line instead of an empty box.
	picker.show_patch_notes(PatchNotes.parse(null))
	await process_frame
	_check(notes_list.get_child_count() == 1 and notes_list.get_child(0) is Label, "empty notes show an unavailable line")
	picker.show_patch_notes(data)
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
