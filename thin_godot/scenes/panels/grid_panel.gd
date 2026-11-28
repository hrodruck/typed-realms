extends TextureRect
class_name GridPanel

@onready var renderer: GridRenderer = $GridRenderer

func _ready() -> void:
	# Pass the autoload directly (consistent with how main.gd obtains BackendClient).
	# The previous Engine.has_singleton guard was preventing the renderer from ever
	# receiving the client, so _request_missing_sprites always early-returned.
	renderer.setup(self, BackendClient)

func update_from_state(state: Dictionary) -> void:
	var grid = state.get("grid", [])
	var objects = state.get("objects", {})
	var sprite_urls = state.get("sprite_urls", {})
	renderer.render_grid(grid, objects, sprite_urls)
