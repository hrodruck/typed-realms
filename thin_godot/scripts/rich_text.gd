extends RefCounted

## Safe rich text for model-written narrative (Player View, intro, outro).
##
## The engine never decides what to highlight; it only renders a small
## whitelisted BBCode subset and escapes everything else:
##   [b] [i] [u] [color=<name or #rgb / #rrggbb>]
## Bare palette names ([orange]) are treated as [color=orange].
## Paired markdown **text** is treated as [b]text[/b]. Single asterisks are left alone.
## An unclosed color that opens directly against a formatting span ([b], [i], [u],
## markdown ** or *) ends where that span closes. Any other unclosed color ends at
## the next blank line, or at the end of the text. A closed color ([/color], a
## palette closer such as [/purple], or </color>) is left as written.
## HTML closers (</b>, </orange>) are read as [/b], [/orange].
## Unknown or malformed tags are shown as literal text, stray closers are
## dropped, and anything left open is closed at the end, so model output
## cannot break layout or inject [url], [img], [font_size] and the like.
## Colors are mapped to a palette readable on the game's gray background;
## too-dark hex colors are lightened.

const MAX_DEPTH := 4
const MAX_TAG_LEN := 32
const MIN_LUMINANCE := 0.55

const PALETTE := {
	"red": "#ff6b6b",
	"orange": "#ffa94d",
	"yellow": "#ffe066",
	"gold": "#ffd43b",
	"green": "#8ce99a",
	"lime": "#c0eb75",
	"cyan": "#66d9e8",
	"teal": "#63e6be",
	"blue": "#74c0fc",
	"purple": "#d0a2ff",
	"violet": "#d0a2ff",
	"magenta": "#f783ac",
	"pink": "#faa2c1",
	"white": "#ffffff",
	"silver": "#dee2e6",
	"gray": "#ced4da",
	"grey": "#ced4da",
}

const SIMPLE_TAGS := ["b", "i", "u"]


static func sanitize(text: String) -> String:
	text = _markdown_bold_to_bbcode(text)
	text = _html_closers_to_bbcode(text)
	var out := ""
	var stack: Array[String] = []
	var i := 0
	var n := text.length()
	while i < n:
		var ch := text[i]
		if ch == "[":
			var close := text.find("]", i + 1)
			var inner := ""
			if close != -1 and close - i - 1 <= MAX_TAG_LEN:
				inner = text.substr(i + 1, close - i - 1)
			if inner != "" and not inner.contains("["):
				var handled: Variant = _handle_tag(inner, stack)
				if handled != null:
					out += handled
					i = close + 1
					continue
			out += "[lb]"
		elif ch == "]":
			out += "[rb]"
		else:
			out += ch
		i += 1
	while not stack.is_empty():
		out += "[/" + stack.pop_back() + "]"
	return out


## Plain text with all whitelisted tags removed (for places that need plain text).
static func strip(text: String) -> String:
	text = _markdown_bold_to_bbcode(text)
	text = _html_closers_to_bbcode(text)
	var names: PackedStringArray = PackedStringArray()
	for key in PALETTE.keys():
		names.append("/?" + str(key))
	var re := RegEx.new()
	re.compile("(?i)\\[(?:/?[biu]|color=[^\\[\\]]{1,24}|/color|" + "|".join(names) + ")\\]")
	return re.sub(text, "", true)


## Convert paired markdown **text** into [b]text[/b]. Unpaired ** and
## single asterisks are left unchanged.
## Unclosed colors are closed first, while ** is still visible, so a color
## glued to **bold** ends where that bold ends. [b], [i], [u], and * are the
## same kind of span. A closer such as [/color], [/red], or </color> is left
## as written.
static func _markdown_bold_to_bbcode(text: String) -> String:
	text = _close_unclosed_colors(text)
	var re := RegEx.new()
	re.compile("\\*\\*([^*]+)\\*\\*")
	return re.sub(text, "[b]$1[/b]", true)


## Close colors the model left open. A color that already has a closer is unchanged.
## One that opens directly on [b], [i], [u], ** or * ends where that span closes.
## Anything else ends at the next blank line, or at the end of the text.
static func _close_unclosed_colors(text: String) -> String:
	var cuts: Array[int] = []
	var i := 0
	var n := text.length()
	while i < n:
		var open_end := _color_open_end(text, i)
		if open_end != -1:
			if not _color_opened_here_is_closed(text, open_end):
				var span_end := _format_span_end(text, open_end)
				cuts.append(span_end if span_end != -1 else _paragraph_end(text, open_end))
			i = open_end
			continue
		i += 1
	cuts.sort()
	var out := text
	for k in range(cuts.size() - 1, -1, -1):
		var at: int = cuts[k]
		out = out.substr(0, at) + "[/color]" + out.substr(at)
	return out


## Index just past a formatting span opening at `at`, or -1.
## ** is checked before *, and [b] / [i] / [u] (closed by [/b] or </b>) after that.
static func _format_span_end(text: String, at: int) -> int:
	var bold := _bold_span_end(text, at)
	if bold != -1:
		return bold
	var italic := _markdown_italic_end(text, at)
	if italic != -1:
		return italic
	return _bbcode_span_end(text, at)


## Index just past a paired *italic* span opening at `at`, or -1.
## Single asterisks stay as text; this only marks where the span ends.
static func _markdown_italic_end(text: String, at: int) -> int:
	if at >= text.length() or text[at] != "*":
		return -1
	if text.substr(at, 2) == "**":
		return -1
	var i := at + 1
	var n := text.length()
	if i >= n or text[i] == "*":
		return -1
	while i < n and text[i] != "*":
		i += 1
	if i < n and text[i] == "*" and (i + 1 >= n or text[i + 1] != "*"):
		return i + 1
	return -1


## Index just past a [b], [i], or [u] span opening at `at`, or -1 when it does not close.
## Closers are [/b] and </b> (and the same for i and u), with nesting counted.
static func _bbcode_span_end(text: String, at: int) -> int:
	if at >= text.length() or text[at] != "[":
		return -1
	var close := text.find("]", at + 1)
	if close == -1 or close - at - 1 > MAX_TAG_LEN or close == at + 1:
		return -1
	var inner := text.substr(at + 1, close - at - 1)
	if inner != inner.strip_edges() or inner.contains("["):
		return -1
	var tag := inner.to_lower()
	if not (tag in SIMPLE_TAGS):
		return -1
	var depth := 1
	var i := close + 1
	var n := text.length()
	while i < n:
		var opened := _wrapped_tag_len(text, i, tag)
		if opened != -1:
			depth += 1
			i += opened
			continue
		var closed := _wrapped_tag_len(text, i, "/" + tag)
		if closed == -1:
			closed = _html_format_close_len(text, i, tag)
		if closed != -1:
			depth -= 1
			if depth == 0:
				return i + closed
			i += closed
			continue
		i += 1
	return -1


static func _wrapped_tag_len(text: String, at: int, body: String) -> int:
	var want := "[" + body + "]"
	if at + want.length() > text.length():
		return -1
	if text.substr(at, want.length()).to_lower() != want:
		return -1
	return want.length()


static func _html_format_close_len(text: String, at: int, tag: String) -> int:
	var want := "</" + tag + ">"
	if at + want.length() > text.length():
		return -1
	if text.substr(at, want.length()).to_lower() != want:
		return -1
	return want.length()


## Index of the next blank line after `from`, or the end of the text.
## The closer belongs at the end of the paragraph, before the break.
static func _paragraph_end(text: String, from: int) -> int:
	var i := from
	var n := text.length()
	while i < n:
		var br := _newline_len(text, i)
		if br == 0:
			i += 1
			continue
		var j := i + br
		while j < n and (text[j] == " " or text[j] == "\t"):
			j += 1
		if _newline_len(text, j) != 0:
			return i
		i += 1
	return n


static func _newline_len(text: String, at: int) -> int:
	if at >= text.length():
		return 0
	if text[at] == "\r" and at + 1 < text.length() and text[at + 1] == "\n":
		return 2
	if text[at] == "\n":
		return 1
	return 0


## Index just past a color tag the renderer would open at `at`, or -1.
static func _color_open_end(text: String, at: int) -> int:
	if at >= text.length() or text[at] != "[":
		return -1
	var close := text.find("]", at + 1)
	if close == -1 or close - at - 1 > MAX_TAG_LEN or close == at + 1:
		return -1
	var inner := text.substr(at + 1, close - at - 1)
	if inner != inner.strip_edges() or inner.contains("["):
		return -1
	var tag := inner.to_lower()
	if tag.begins_with("color="):
		var value := tag.substr(6).strip_edges().replace("\"", "").replace("'", "")
		if _color_hex(value) == "":
			return -1
		return close + 1
	if PALETTE.has(tag):
		return close + 1
	return -1


## Index just past a paired **bold** span opening at `at`, or -1.
## Matches the same spans as **text** with no asterisk inside.
static func _bold_span_end(text: String, at: int) -> int:
	if text.substr(at, 2) != "**":
		return -1
	var i := at + 2
	var n := text.length()
	if i >= n or text[i] == "*":
		return -1
	while i < n and text[i] != "*":
		i += 1
	if i + 1 < n and text.substr(i, 2) == "**":
		return i + 2
	return -1


## True when the color opened just before `from` is closed later, counting
## nested colors. Closers are [/color], [/red] and the other palette names,
## plus the HTML forms </color> and </red>.
static func _color_opened_here_is_closed(text: String, from: int) -> bool:
	var depth := 1
	var i := from
	var n := text.length()
	while i < n:
		var ch := text[i]
		if ch == "[":
			var open_end := _color_open_end(text, i)
			if open_end != -1:
				depth += 1
				i = open_end
				continue
			var closer := _bbcode_color_closer_len(text, i)
			if closer != -1:
				depth -= 1
				if depth == 0:
					return true
				i += closer
				continue
		elif ch == "<":
			var html_closer := _html_color_closer_len(text, i)
			if html_closer != -1:
				depth -= 1
				if depth == 0:
					return true
				i += html_closer
				continue
		i += 1
	return false


static func _bbcode_color_closer_len(text: String, at: int) -> int:
	if at >= text.length() or text[at] != "[":
		return -1
	var close := text.find("]", at + 1)
	if close == -1 or close - at - 1 > MAX_TAG_LEN or close == at + 1:
		return -1
	var inner := text.substr(at + 1, close - at - 1)
	if inner != inner.strip_edges() or not inner.begins_with("/"):
		return -1
	var name := inner.substr(1).to_lower()
	if name == "color" or PALETTE.has(name):
		return close + 1 - at
	return -1


static func _html_color_closer_len(text: String, at: int) -> int:
	var re := RegEx.new()
	re.compile("^</([A-Za-z][A-Za-z0-9]{0,31})>")
	var found := re.search(text.substr(at))
	if found == null:
		return -1
	var name := found.get_string(1).to_lower()
	if name == "color" or PALETTE.has(name):
		return found.get_string(0).length()
	return -1


## Convert HTML closers such as </b> or </orange> into BBCode [/b], [/orange]
## so the normal closer logic can handle them.
static func _html_closers_to_bbcode(text: String) -> String:
	var re := RegEx.new()
	re.compile("</([A-Za-z][A-Za-z0-9]{0,31})>")
	return re.sub(text, "[/$1]", true)


## Returns the BBCode to emit for a recognized tag, "" to drop it silently,
## or null when it is not a whitelisted tag (caller escapes it as text).
static func _handle_tag(inner: String, stack: Array[String]) -> Variant:
	if inner != inner.strip_edges():
		return null
	var tag := inner.to_lower()
	if tag.begins_with("/"):
		var name := tag.substr(1)
		if PALETTE.has(name):
			name = "color"
		if not (name in SIMPLE_TAGS or name == "color"):
			return null
		var idx := stack.rfind(name)
		if idx == -1:
			return ""
		var closing := ""
		while stack.size() > idx:
			closing += "[/" + stack.pop_back() + "]"
		return closing
	if tag in SIMPLE_TAGS:
		if stack.size() >= MAX_DEPTH:
			return ""
		stack.append(tag)
		return "[" + tag + "]"
	if tag.begins_with("color="):
		var value := tag.substr(6).strip_edges().replace("\"", "").replace("'", "")
		var hex := _color_hex(value)
		if hex == "":
			return null
		if stack.size() >= MAX_DEPTH:
			return ""
		stack.append("color")
		return "[color=" + hex + "]"
	if PALETTE.has(tag):
		if stack.size() >= MAX_DEPTH:
			return ""
		stack.append("color")
		return "[color=" + PALETTE[tag] + "]"
	return null


static func _color_hex(value: String) -> String:
	if PALETTE.has(value):
		return PALETTE[value]
	var re := RegEx.new()
	re.compile("^#(?:[0-9a-f]{3}|[0-9a-f]{6})$")
	if re.search(value) == null:
		return ""
	var c := Color.html(value)
	var steps := 0
	while c.get_luminance() < MIN_LUMINANCE and steps < 10:
		c = c.lerp(Color.WHITE, 0.2)
		steps += 1
	return "#" + c.to_html(false)
