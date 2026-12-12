extends SceneTree

## Headless test: the debug panel's per-run log (kept in the browser) and the panel itself.
##   godot --headless --path thin_godot --script res://tests/test_debug_log.gd

const DebugLog := preload("res://scripts/debug_log.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	DebugLog.clear()
	_check(DebugLog.all().is_empty(), "a new run starts with an empty log")

	# A response carries its own calls; missed ticks come first, and the state is left without "debug".
	var state := {
		"turn_number": 4,
		"debug": [{"kind": "tick", "role": "router", "command": "go east", "model": "m-r", "prompt": "P1", "response": "R1",
			"latency_ms": 420.0, "escalated": false, "usage": {"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 2}, "error": ""}],
		"missed_ticks": [{"turn_number": 3, "debug": [{"kind": "tick", "role": "solver", "command": "wait", "prompt": "P0", "response": "R0"}]}],
	}
	DebugLog.take_from_state(state)
	var calls := DebugLog.all()
	_check(calls.size() == 2, "both responses' calls are kept, got %d" % calls.size())
	_check(calls[0]["turn"] == 3 and calls[0]["role"] == "solver", "missed ticks come first")
	_check(calls[1]["turn"] == 4 and calls[1]["prompt"] == "P1", "the state's own calls come last")
	_check(not state.has("debug") and not state["missed_ticks"][0].has("debug"), "debug is taken out of the state")
	DebugLog.take_from_state({"turn_number": 5})
	_check(DebugLog.all().size() == 2, "a response without debug adds nothing")

	_check(DebugLog.label(calls[1]) == "T4 · router · go east", "list label is turn, role and command, got %s" % DebugLog.label(calls[1]))
	var detail := DebugLog.detail(calls[1])
	_check(detail.contains("Model: m-r") and detail.contains("Latency: 420 ms") and detail.contains("reasoning 2"), "detail has model, latency and tokens")
	_check(detail.find("R1") < detail.find("P1"), "the reply comes before the prompt")

	# It survives a reload (saved in user://), and the calls of the newest MAX_TURNS turns are kept.
	DebugLog._loaded = false
	_check(DebugLog.all().size() == 2, "the log is restored from storage")
	for i in range(DebugLog.MAX_TURNS + 5):
		DebugLog.add([{"kind": "tick", "command": "c%d" % i, "response": "resp%d" % i},
			{"kind": "tick", "command": "c%d" % i, "response": "resp%d" % i}], 9 + i)
	var kept_calls := DebugLog.all()
	_check(kept_calls.size() == DebugLog.MAX_TURNS * 2 and kept_calls[0]["turn"] == 9 + 5
		and kept_calls[-1]["command"] == "c%d" % (DebugLog.MAX_TURNS + 4), "only the newest turns are kept, every call of each")

	var scene: PackedScene = load("res://scenes/panels/DebugScreen.tscn")
	var screen = scene.instantiate()
	root.add_child(screen)
	await process_frame
	screen.open()
	_check(screen.turn_list.item_count == DebugLog.MAX_TURNS * 2, "the panel lists the run's calls")
	_check(screen.response_edit.text.contains("resp%d" % (DebugLog.MAX_TURNS + 4)), "the newest call is shown")
	# A refresh keeps an earlier pick; it follows the newest call only while that one is selected.
	screen.turn_list.select(3)
	screen._on_call_selected(3)
	var picked_call = screen._calls[3]
	DebugLog.add([{"kind": "tick", "command": "late", "response": "resp-late"}], 99)
	screen.refresh_if_open()
	var kept: Array = screen.turn_list.get_selected_items()
	_check(kept.size() == 1 and is_same(screen._calls[kept[0]], picked_call), "an earlier pick stays selected after a new tick, got %s" % [kept])
	_check(screen.response_edit.text.contains("resp") and not screen.response_edit.text.contains("resp-late"), "its text stays")
	screen.turn_list.select(screen.turn_list.item_count - 1)
	screen._on_call_selected(screen.turn_list.item_count - 1)
	DebugLog.add([{"kind": "tick", "command": "later", "response": "resp-later"}], 100)
	screen.refresh_if_open()
	_check(screen.response_edit.text.contains("resp-later"), "on the newest call, a new tick is followed")
	DebugLog.clear()
	screen.open()
	_check(screen.turn_list.item_count == 0 and screen.status_label.visible, "an empty log says so")

	print("debug log test failures: %d" % _failures)
	quit(1 if _failures > 0 else 0)
