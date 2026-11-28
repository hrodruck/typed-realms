extends TypewriterRichTextLabel
# class_name NarrativePanel   # REMOVED: duplicate of scenes/panels/narrative_panel.gd (caused "hides a global script class" error)

func update_narrative(text: String) -> void:
	set_text_with_typing(text)
