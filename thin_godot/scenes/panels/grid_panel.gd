extends TextureRect
class_name GridPanel

@onready var renderer: GridRenderer = $GridRenderer

var _active_tweens: Dictionary = {}  # actor -> {"tween": Tween, "node": TextureRect}
var _queued_hint_node: TextureRect = null


func _ready() -> void:
	# Pass the autoload directly (consistent with how main.gd obtains BackendClient).
	# The previous Engine.has_singleton guard was preventing the renderer from ever
	# receiving the client, so _request_missing_sprites always early-returned.
	renderer.setup(self, BackendClient)


func update_from_state(state: Dictionary) -> void:
	var grid = state.get("grid", [])
	var objects = state.get("objects", {})
	var sprite_urls = state.get("sprite_urls", {})
	var anims: Array = state.get("step_animations", [])
	var valid_anims: Array = []
	if anims is Array and not anims.is_empty() and grid is Array and not grid.is_empty():
		for item in anims:
			if item is Dictionary:
				var actor := str(item.get("actor", ""))
				if not actor.is_empty():
					valid_anims.append(item)
					renderer.set_actor_hidden(actor, true)
	renderer.render_grid(grid, objects, sprite_urls)
	if not valid_anims.is_empty():
		_play_step_animations(grid, valid_anims)


func _rendered_grid_rect(grid: Array) -> Rect2:
	var rows := grid.size()
	if rows <= 0 or not (grid[0] is Array):
		return Rect2(Vector2.ZERO, size)
	var cols: int = (grid[0] as Array).size()
	if cols <= 0 or size.x <= 0.0 or size.y <= 0.0:
		return Rect2(Vector2.ZERO, size)
	var aspect := float(cols) / float(rows)
	var panel_aspect := size.x / size.y
	if panel_aspect > aspect:
		var h := size.y
		var w := h * aspect
		return Rect2(Vector2((size.x - w) * 0.5, 0.0), Vector2(w, h))
	var w2 := size.x
	var h2 := w2 / aspect
	return Rect2(Vector2(0.0, (size.y - h2) * 0.5), Vector2(w2, h2))


func _clear_actor_tween(actor: String) -> void:
	if not _active_tweens.has(actor):
		return
	var rec: Dictionary = _active_tweens[actor]
	_active_tweens.erase(actor)
	var tw: Tween = rec.get("tween")
	if tw and tw.is_valid():
		tw.kill()
	var node: Control = rec.get("node")
	if node and is_instance_valid(node):
		node.queue_free()


func _play_step_animations(grid: Array, anims: Array) -> void:
	var rows := grid.size()
	var cols: int = (grid[0] as Array).size() if rows > 0 and grid[0] is Array else 0
	if rows <= 0 or cols <= 0:
		return
	var rect := _rendered_grid_rect(grid)
	var cell_sz := Vector2(rect.size.x / float(cols), rect.size.y / float(rows))

	for item in anims:
		var actor := str(item.get("actor", ""))
		var src = item.get("from", [])
		var dst = item.get("to", [])
		if actor.is_empty() or not (src is Array) or not (dst is Array) or src.size() < 2 or dst.size() < 2:
			renderer.set_actor_hidden(actor, false)
			continue
		var from_pos := rect.position + Vector2(float(src[1]) * cell_sz.x, float(src[0]) * cell_sz.y)
		var to_pos := rect.position + Vector2(float(dst[1]) * cell_sz.x, float(dst[0]) * cell_sz.y)
		var anim_kind := str(item.get("animation", "walk")).strip_edges().to_lower()
		var raw_dur := float(item.get("duration_s", 0.18))
		var dur := clampf(raw_dur * 0.18, 0.15, 0.20)

		_clear_actor_tween(actor)
		var sprite_node := TextureRect.new()
		sprite_node.texture = renderer.get_actor_sprite_texture(actor)
		sprite_node.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
		sprite_node.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		sprite_node.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
		sprite_node.mouse_filter = Control.MOUSE_FILTER_IGNORE
		sprite_node.size = cell_sz
		sprite_node.pivot_offset = cell_sz * 0.5
		sprite_node.position = from_pos
		sprite_node.z_index = 2
		add_child(sprite_node)

		var tw := create_tween()
		_active_tweens[actor] = {"tween": tw, "node": sprite_node}

		if anim_kind == "leap":
			var arc_h := cell_sz.y * 0.65
			tw.tween_method(func(t: float) -> void:
				if not is_instance_valid(sprite_node):
					return
				var p := from_pos.lerp(to_pos, t)
				p.y -= sin(t * PI) * arc_h
				sprite_node.position = p
				var sc := 1.0 + 0.16 * sin(t * PI)
				sprite_node.scale = Vector2(sc, sc)
			, 0.0, 1.0, clampf(dur * 1.15, 0.20, 0.40)).set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_IN_OUT)
		elif anim_kind == "dash":
			var delta := (to_pos - from_pos).normalized()
			var stretch := Vector2(1.18, 0.86) if absf(delta.x) >= absf(delta.y) else Vector2(0.86, 1.18)
			sprite_node.scale = stretch
			var dash_dur := clampf(dur * 0.65, 0.10, 0.20)
			tw.set_parallel(true)
			tw.tween_property(sprite_node, "position", to_pos, dash_dur).set_trans(Tween.TRANS_EXPO).set_ease(Tween.EASE_OUT)
			tw.tween_property(sprite_node, "scale", Vector2.ONE, dash_dur).set_trans(Tween.TRANS_QUAD).set_ease(Tween.EASE_OUT)
			tw.set_parallel(false)
		elif anim_kind == "scurry":
			var dir := (to_pos - from_pos).normalized()
			var perp := Vector2(-dir.y, dir.x) * (cell_sz.x * 0.12)
			tw.tween_method(func(t: float) -> void:
				if not is_instance_valid(sprite_node):
					return
				var wiggle := sin(t * PI * 4.0) * (1.0 - t)
				sprite_node.position = from_pos.lerp(to_pos, t) + perp * wiggle
			, 0.0, 1.0, clampf(dur * 0.85, 0.12, 0.26)).set_trans(Tween.TRANS_QUAD).set_ease(Tween.EASE_OUT)
		else:
			# walk (and fallback for unknown animation kinds)
			tw.tween_property(sprite_node, "position", to_pos, dur).set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_OUT)

		tw.finished.connect(func() -> void:
			_active_tweens.erase(actor)
			if is_instance_valid(sprite_node):
				sprite_node.queue_free()
			renderer.set_actor_hidden(actor, false)
			renderer.redraw()
		)


func predict_step(state: Dictionary, actor: String, from_rc: Vector2i, to_rc: Vector2i) -> void:
	var grid = state.get("grid", [])
	if not (grid is Array) or grid.is_empty():
		return
	var anim := [{"actor": actor, "from": [from_rc.x, from_rc.y], "to": [to_rc.x, to_rc.y], "animation": "walk", "duration_s": 0.17}]
	update_from_state({
		"grid": grid,
		"objects": state.get("objects", {}),
		"sprite_urls": state.get("sprite_urls", {}),
		"step_animations": anim,
	})


func set_queued_step_hint(grid: Array, queued_step) -> void:
	if _queued_hint_node != null and is_instance_valid(_queued_hint_node):
		_queued_hint_node.queue_free()
		_queued_hint_node = null
	if not (queued_step is Dictionary) or queued_step.is_empty():
		return
	if not (grid is Array) or grid.is_empty():
		return
	var actor := str(queued_step.get("actor", ""))
	var dst = queued_step.get("to", [])
	if actor.is_empty() or not (dst is Array) or dst.size() < 2:
		return
	var rows := grid.size()
	var cols: int = (grid[0] as Array).size() if grid[0] is Array else 0
	if rows <= 0 or cols <= 0:
		return
	var rect := _rendered_grid_rect(grid)
	var cell_sz := Vector2(rect.size.x / float(cols), rect.size.y / float(rows))
	var ghost := TextureRect.new()
	ghost.texture = renderer.get_actor_sprite_texture(actor)
	ghost.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	ghost.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	ghost.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	ghost.mouse_filter = Control.MOUSE_FILTER_IGNORE
	ghost.size = cell_sz
	ghost.position = rect.position + Vector2(float(dst[1]) * cell_sz.x, float(dst[0]) * cell_sz.y)
	ghost.modulate = Color(1.0, 1.0, 1.0, 0.38)
	ghost.z_index = 1
	add_child(ghost)
	_queued_hint_node = ghost
