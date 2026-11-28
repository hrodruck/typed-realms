extends SceneTree

## Headless test: the project UI font covers the symbols the UI uses, so they
## do not render blank in the web export (which has no system font fallback).
##   godot --headless --path thin_godot --script res://tests/test_ui_font_fallbacks.gd

const FONT_PATH := "res://fonts/ui_font.tres"

# Symbols used in UI strings, plus ones common in level rules and narration.
const SYMBOLS := "🔄✕◀▶•…—–→←↔⇒↻≤≥≠≈×✓✔✗✅❌⚠⚙★☐☑─═🎉💀🗡🔑"

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_check(str(ProjectSettings.get_setting("gui/theme/custom_font", "")) == FONT_PATH, "custom_font setting")
	var font: Font = load(FONT_PATH)
	_check(font != null, "ui font loads")
	if font != null:
		_check(font.get_fallbacks().size() == 3, "three fallbacks")
		for ch in SYMBOLS:
			_check(font.has_char(ch.unicode_at(0)), "glyph U+%X %s" % [ch.unicode_at(0), ch])
		for ch in "AZaz09çãéõ":
			_check(font.has_char(ch.unicode_at(0)), "base glyph " + ch)
	var theme_font := ThemeDB.fallback_font
	_check(theme_font != null and theme_font.resource_path == FONT_PATH, "theme default font is the UI font")
	if _failures == 0:
		print("PASS: test_ui_font_fallbacks")
	quit(1 if _failures > 0 else 0)