extends RefCounted

## Prompts sent this session, for Up/Down in the command box. Pure logic (no nodes) so it is
## easy to test.

const MAX_ENTRIES := 100

var _entries: Array[String] = []
var _cursor := -1  # -1: not browsing; otherwise the index of the entry being shown
var _draft := ""   # what was typed before the first Up


## Remember a sent command (ignored when empty or the same as the last one); stops browsing.
func push(text: String) -> void:
	var cmd := text.strip_edges()
	if not cmd.is_empty() and (_entries.is_empty() or _entries[_entries.size() - 1] != cmd):
		_entries.append(cmd)
		if _entries.size() > MAX_ENTRIES:
			_entries.pop_front()
	reset()


func reset() -> void:
	_cursor = -1
	_draft = ""


func is_browsing() -> bool:
	return _cursor >= 0


func size() -> int:
	return _entries.size()


## Up: the next older command (the oldest stays once reached). `current` is the text in the box;
## it is kept as the draft on the first step. Returns null when there is no history.
func previous(current: String) -> Variant:
	if _entries.is_empty():
		return null
	if _cursor < 0:
		_draft = current
		_cursor = _entries.size() - 1
	elif _cursor > 0:
		_cursor -= 1
	return _entries[_cursor]


## Down: the next newer command; past the newest, the draft is restored. Returns null when not browsing.
func next() -> Variant:
	if _cursor < 0:
		return null
	if _cursor < _entries.size() - 1:
		_cursor += 1
		return _entries[_cursor]
	var draft := _draft
	reset()
	return draft


## True when the caret is on the top (or bottom) visual row of the box, counting rows made by
## word wrap. Only there do Up / Down recall history; elsewhere they move the caret a row, as
## in a multi-line terminal prompt.
static func caret_on_edge_row(edit: TextEdit, top: bool) -> bool:
	var line := edit.get_caret_line()
	var row := edit.get_caret_wrap_index()
	if top:
		return line == 0 and row == 0
	var last := edit.get_line_count() - 1
	return line == last and row >= edit.get_line_wrap_count(last)
