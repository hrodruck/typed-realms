extends SceneTree

## Headless test: z_index and in_grid on an object card survive assemble.
##   godot --headless --path thin_godot --script res://tests/test_level_editor_assemble_objects.gd

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	var scene: PackedScene = load("res://scenes/panels/LevelEditorScreen.tscn")
	_check(scene != null, "scene loads")
	if scene == null:
		quit(1)
		return
	var editor = scene.instantiate()
	root.add_child(editor)
	await process_frame
	_check(editor.objects_container != null, "objects_container ready")
	editor._clear_objects()
	editor._add_object_card("Poltergeist", 1, false, "invisible", "shimmer")
	var result: Dictionary = editor._assemble_objects()
	_check(not result.has("_error"), "assemble ok")
	var objects: Dictionary = result.get("Objects", {})
	_check(objects.has("Poltergeist"), "poltergeist present")
	if objects.has("Poltergeist"):
		var obj: Dictionary = objects["Poltergeist"]
		_check(int(obj.get("z_index", -1)) == 1, "z_index survives (got %s)" % str(obj.get("z_index")))
		_check(bool(obj.get("in_grid", true)) == false, "in_grid survives (got %s)" % str(obj.get("in_grid")))
	editor.queue_free()
	print("level editor assemble objects test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)
