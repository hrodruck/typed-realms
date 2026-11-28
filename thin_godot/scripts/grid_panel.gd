extends TextureRect
# class_name GridPanel   # REMOVED: duplicate of scenes/panels/grid_panel.gd (caused "hides a global script class" error)

@onready var renderer: GridRenderer = $GridRenderer

func _ready() -> void:
	renderer.setup(self)

func update_from_state(state: Dictionary) -> void:
	var grid = state.get("grid", [])
	var objects = state.get("objects", {})
	renderer.render_grid(grid, objects)
