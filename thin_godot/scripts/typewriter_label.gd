extends RichTextLabel
class_name TypewriterRichTextLabel

# =============================================================================
# TYPEWRITER EFFECT
# Direct port/adaptation of legacy_godot/TypewriterRichTextLabel.gd
# for use in the thin client.
# Text is passed through RichText.sanitize so only the whitelisted markup
# ([b], [i], [u], [color]) renders; anything else shows as literal text.
# =============================================================================

const RichText := preload("res://scripts/rich_text.gd")

var _typing_tween: Tween = null


func _ready() -> void:
	scroll_following = false


## Every text update starts reading from the top, not where the old text was scrolled.
func _scroll_to_top() -> void:
	scroll_following = false
	scroll_to_line(0)
	get_v_scroll_bar().value = 0


## Call this instead of setting .text directly when you want the typing animation.
func set_text_with_typing(new_text: String) -> void:
	var sanitized := RichText.sanitize(new_text)
	# Same text again (e.g. a world update with no new narration): keep it as is, no replay.
	if sanitized == text:
		return
	if _typing_tween and _typing_tween.is_valid():
		_typing_tween.kill()
	
	text = sanitized
	_scroll_to_top()
	call_deferred("_scroll_to_top")
	
	if new_text.is_empty():
		visible_characters = -1
		return
	
	visible_characters = 0
	
	# Count visible characters only, so markup tags don't slow the typing down.
	var total := get_total_character_count()
	if total <= 0:
		total = RichText.strip(new_text).length()
	
	# Natural typing speed (tuned for game feel)
	var chars_per_sec := 180.0
	var duration = max(0.6, total / chars_per_sec)
	
	_typing_tween = create_tween()
	_typing_tween.tween_property(self, "visible_characters", total, duration)
	_typing_tween.tween_callback(func(): visible_characters = -1)


## Optional: set text instantly (no animation)
func set_text_instant(new_text: String) -> void:
	if _typing_tween and _typing_tween.is_valid():
		_typing_tween.kill()
	text = RichText.sanitize(new_text)
	visible_characters = -1
	_scroll_to_top()
	call_deferred("_scroll_to_top")
