extends SceneTree

## Headless test: NDJSON narration lines are split, partial lines kept for the next chunk.
##   godot --headless --path thin_godot --script res://tests/test_narration_stream.gd

const NarrationStream := preload("res://scripts/narration_stream.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	var a := NarrationStream.parse_lines('{"text": "You"}\n{"text": "You st'.to_utf8_buffer())
	_check(a["texts"] == ["You"], "complete line parsed")
	_check(not a["done"], "not done yet")
	var rest: PackedByteArray = a["rest"]
	rest.append_array('ep in."}\n{"done": true}\n'.to_utf8_buffer())
	var b := NarrationStream.parse_lines(rest)
	_check(b["texts"] == ["You step in."], "partial line completed by the next chunk")
	_check(b["done"], "done line seen")
	_check((b["rest"] as PackedByteArray).is_empty(), "nothing left over")
	var c := NarrationStream.parse_lines('{"text": "Á é"}\n'.to_utf8_buffer())
	_check(c["texts"] == ["Á é"], "utf-8 kept")
	var d := NarrationStream.parse_lines("not json\n\n".to_utf8_buffer())
	_check(d["texts"].is_empty() and not d["done"], "junk ignored")
	if _failures == 0:
		print("test_narration_stream: OK")
	quit(1 if _failures > 0 else 0)
