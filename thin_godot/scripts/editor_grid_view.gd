extends Control

## The Level Editor's mini-grid: the room drawn like the game (same layer order and placeholder
## colors as grid_renderer.gd), at a size that fits the tab. Click a tile to focus it; drop a
## palette object on a tile to add it there. Drag, release and right-click feed the Grid tools.

signal cell_clicked(row: int, col: int)
signal object_dropped(row: int, col: int, obj_name: String)
## Left button held and moved onto another tile (paint strokes, rect drag).
signal cell_dragged(row: int, col: int)
## Left button released; (-1, -1) when outside the scene.
signal drag_released(row: int, col: int)
signal cell_right_clicked(row: int, col: int)

const DRAG_TYPE := "pw_editor_object"
const MAX_CELL_PX := 56
const MIN_CELL_PX := 16

var grid: Array = []
var objects: Dictionary = {}
var textures: Dictionary = {}  # object name -> Texture2D
var selected := Vector2i(-1, -1)
var max_width := 600.0
var cell_px := 48
## Modifiers of the last mouse event, read by the editor's tools (Alt = pick, Shift = rect replace).
var alt_held := false
var shift_held := false
## Rect tool preview, corners as (row, col); x < 0 hides it.
var rect_from := Vector2i(-1, -1)
var rect_to := Vector2i(-1, -1)
var _pressing := false
var _last_drag_cell := Vector2i(-1, -1)
const Lanczos := preload("res://scripts/lanczos_sprites.gd")
var _last_pixel := 0


func set_data(new_grid: Array, new_objects: Dictionary, new_textures: Dictionary) -> void:
	grid = new_grid
	objects = new_objects
	textures = new_textures
	var rows := grid.size()
	var cols: int = (grid[0] as Array).size() if rows > 0 and grid[0] is Array else 0
	cell_px = clampi(int(max_width / maxi(cols, 1)), MIN_CELL_PX, MAX_CELL_PX)
	custom_minimum_size = Vector2(cols * cell_px, rows * cell_px)
	queue_redraw()


func _pixel_size() -> int:
	return maxi(1, roundi(float(cell_px) * Lanczos.pixel_scale(self).x))


func _process(_delta: float) -> void:
	if is_visible_in_tree() and _pixel_size() != _last_pixel:
		_last_pixel = _pixel_size()
		queue_redraw()


func rows() -> int:
	return grid.size()


func cols() -> int:
	return (grid[0] as Array).size() if rows() > 0 and grid[0] is Array else 0


func cell_at(pos: Vector2) -> Vector2i:
	if cell_px <= 0:
		return Vector2i(-1, -1)
	var c := int(pos.x / cell_px)
	var r := int(pos.y / cell_px)
	if pos.x < 0 or pos.y < 0 or r >= rows() or c >= cols():
		return Vector2i(-1, -1)
	return Vector2i(r, c)


func _draw() -> void:
	texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	var px := _pixel_size()
	_last_pixel = px
	var font := get_theme_default_font()
	for r in rows():
		var row: Array = grid[r]
		for c in row.size():
			var rect := Rect2(c * cell_px, r * cell_px, cell_px, cell_px)
			draw_rect(rect, Color(0.1, 0.1, 0.12))
			for layer in GridRenderer.sorted_layers(str(row[c]), objects):
				var tex: Texture2D = textures.get(layer)
				if tex and GridRenderer.fills_cell(objects.get(layer)):
					draw_texture_rect(Lanczos.texture_for(tex, Vector2i(px, px), true), rect, false)
				elif tex:
					draw_texture_rect(Lanczos.texture_for(tex, Vector2i(px, px)), rect, false)
				else:
					draw_rect(rect.grow(-1), GridRenderer.fallback_color(layer))
					if cell_px >= 24 and font:
						draw_string(font, rect.position + Vector2(3, cell_px * 0.62), layer.substr(0, 2), HORIZONTAL_ALIGNMENT_LEFT, cell_px - 4, maxi(9, cell_px / 3), Color(0, 0, 0, 0.75))
			draw_rect(rect, Color(0, 0, 0, 0.35), false, 1.0)
	if rect_from.x >= 0 and rect_to.x >= 0:
		var r0 := mini(rect_from.x, rect_to.x)
		var c0 := mini(rect_from.y, rect_to.y)
		var pr := Rect2(c0 * cell_px, r0 * cell_px, (absi(rect_to.y - rect_from.y) + 1) * cell_px, (absi(rect_to.x - rect_from.x) + 1) * cell_px)
		draw_rect(pr, Color(0.35, 0.8, 1.0, 0.18))
		draw_rect(pr, Color(0.35, 0.8, 1.0), false, 2.0)
	if selected.x >= 0 and selected.x < rows() and selected.y < cols():
		var sel := Rect2(selected.y * cell_px, selected.x * cell_px, cell_px, cell_px)
		draw_rect(sel, Color(1.0, 0.85, 0.2), false, 3.0)


func set_rect_preview(from_cell: Vector2i, to_cell: Vector2i) -> void:
	rect_from = from_cell
	rect_to = to_cell
	queue_redraw()


func _gui_input(event: InputEvent) -> void:
	if event is InputEventWithModifiers:
		alt_held = event.alt_pressed
		shift_held = event.shift_pressed
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		var cell := cell_at(event.position)
		if event.pressed:
			if cell.x >= 0:
				_pressing = true
				_last_drag_cell = cell
				cell_clicked.emit(cell.x, cell.y)
				accept_event()
		elif _pressing:
			_pressing = false
			drag_released.emit(cell.x, cell.y)
			accept_event()
	elif event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_RIGHT:
		var cell := cell_at(event.position)
		if cell.x >= 0:
			cell_right_clicked.emit(cell.x, cell.y)
			accept_event()
	elif event is InputEventMouseMotion and _pressing:
		if not (event.button_mask & MOUSE_BUTTON_MASK_LEFT):
			_pressing = false
			drag_released.emit(-1, -1)
			return
		var cell := cell_at(event.position)
		if cell.x >= 0 and cell != _last_drag_cell:
			_last_drag_cell = cell
			cell_dragged.emit(cell.x, cell.y)
			accept_event()


func _can_drop_data(at_position: Vector2, data) -> bool:
	return data is Dictionary and data.get("type") == DRAG_TYPE and cell_at(at_position).x >= 0


func _drop_data(at_position: Vector2, data) -> void:
	var cell := cell_at(at_position)
	if cell.x >= 0:
		object_dropped.emit(cell.x, cell.y, str(data.get("name", "")))


func _get_tooltip(at_position: Vector2) -> String:
	var cell := cell_at(at_position)
	if cell.x < 0:
		return ""
	var layers := GridRenderer.sorted_layers(str(grid[cell.x][cell.y]), objects)
	layers.reverse()
	return "Row %d, column %d: %s" % [cell.x, cell.y, ", ".join(layers) if not layers.is_empty() else "empty"]
