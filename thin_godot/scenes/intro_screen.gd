extends Control

signal restart_requested

const RichText := preload("res://scripts/rich_text.gd")

@onready var title_label: Label = $VBoxContainer/TitleLabel
@onready var result_label: Label = $VBoxContainer/ScrollContainer/MiddleContent/ResultLabel
@onready var narrative_label: RichTextLabel = $VBoxContainer/ScrollContainer/MiddleContent/NarrativeLabel
@onready var start_button: Button = $VBoxContainer/StartButton

func _ready() -> void:
	result_label.hide()
	narrative_label.hide()
	start_button.pressed.connect(_on_start_button_pressed)
	hide()


func show_outro(won: bool, final_message: String = "", persistent_fresh_start: bool = false) -> void:
	title_label.text = "PROMPT WARRIOR"
	result_label.text = "VICTORY!" if won else "DEFEAT!"
	result_label.modulate = Color.LIME if won else Color.CRIMSON
	result_label.show()

	narrative_label.text = RichText.sanitize(final_message)
	narrative_label.show()

	start_button.text = "START FRESH IN TOWN" if persistent_fresh_start and not won else "PLAY AGAIN!"
	show()


func _on_start_button_pressed() -> void:
	hide()
	restart_requested.emit()