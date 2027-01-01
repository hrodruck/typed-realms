extends Node
class_name GridRenderer

## Real sprite-based grid renderer.
## Downloads low-res sprites via BackendClient and composites them
## using z_index order from the objects dictionary (matching legacy behavior).

@export var cell_size: int = 64   # Now matches the low-res sprite size from backend

var _texture_rect: TextureRect
var _current_grid: Array = []
var _current_objects: Dictionary = {}
var _sprite_urls: Dictionary = {}   # object_name -> low-res url

# Local cache: object_name -> loaded low-res Image (64x64)
var _sprite_cache: Dictionary = {}

# Track last seen sprite_description per object so we can detect visual changes
# (e.g. goblin alive -> goblin corpse) and invalidate the cache entry.
var _sprite_descriptions: Dictionary = {}  # object_name -> last requested sprite_description
# object_name -> the description the cached image was requested for. When the description
# changes, the old image stays on the map until the new one arrives (a new sprite can take
# minutes when the image service is slow), instead of a placeholder square.
var _cached_for: Dictionary = {}
var _retry_pending: Dictionary = {}  # object_name -> true while a retry timer is waiting
# object_name -> the sprite cropped to its art and stretched to the whole cell (fill_cell objects).
var _fill_cache: Dictionary = {}
var _hidden_actors: Dictionary = {}  # actor_name -> true while mid-tween overlay draws it

# Reference to BackendClient (set by parent)
var backend_client: Node = null

func setup(texture_rect: TextureRect, client: Node = null) -> void:
	_texture_rect = texture_rect
	_texture_rect.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	_texture_rect.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	backend_client = client

	if not backend_client:
		push_error("GridRenderer.setup: received null client — sprite requests for the grid will not work.")
	elif not backend_client.has_signal("sprite_loaded"):
		push_error("GridRenderer.setup: client has no sprite_loaded signal.")
	else:
		if not backend_client.sprite_loaded.is_connected(_on_sprite_loaded):
			backend_client.sprite_loaded.connect(_on_sprite_loaded)
		if backend_client.has_signal("sprite_failed") and not backend_client.sprite_failed.is_connected(_on_sprite_failed):
			backend_client.sprite_failed.connect(_on_sprite_failed)

func render_grid(grid: Array, objects: Dictionary, sprite_urls: Dictionary = {}) -> void:
	_current_grid = grid
	_current_objects = objects
	_sprite_urls = sprite_urls

	if grid.is_empty():
		_draw_blank()
		return

	# Request any missing low-res sprites
	_request_missing_sprites(objects, sprite_urls)

	_redraw_from_cache()


func _redraw_from_cache() -> void:
	if _current_grid.is_empty():
		_draw_blank()
		return

	var rows = _current_grid.size()
	if rows > 0 and not (_current_grid[0] is Array):
		_draw_blank()
		return
	var cols = _current_grid[0].size() if rows > 0 else 0

	var img = Image.create(cols * cell_size, rows * cell_size, false, Image.FORMAT_RGBA8)
	img.fill(Color(0.1, 0.1, 0.12, 1.0))  # dark floor base

	for y in range(rows):
		for x in range(cols):
			var cell: String = _current_grid[y][x]
			var pos := Vector2i(x * cell_size, y * cell_size)

			var layers: Array = _get_sorted_layers(cell)
			for layer_name in layers:
				if _hidden_actors.get(layer_name, false):
					continue
				var sprite := _sprite_cache.get(layer_name) as Image
				if sprite and fills_cell(_current_objects.get(layer_name)):
					if not _fill_cache.has(layer_name):
						_fill_cache[layer_name] = fill_image(sprite, cell_size)
					sprite = _fill_cache[layer_name]
				if sprite:
					img.blend_rect(sprite, Rect2i(0, 0, cell_size, cell_size), pos)
				else:
					# Fallback colored marker while sprite loads
					_draw_fallback_marker(img, pos, layer_name)

	var tex = ImageTexture.create_from_image(img)
	_texture_rect.texture = tex


func _request_missing_sprites(objects: Dictionary, sprite_urls: Dictionary) -> void:
	if not backend_client or not backend_client.has_method("fetch_sprite"):
		push_error("GridRenderer: backend_client missing or has no fetch_sprite — no 64px sprites will be requested. Grid will only show colored fallbacks.")
		return

	for obj_name in objects.keys():
		var obj = objects[obj_name]

		# IMPORTANT: Only objects with a non-empty "sprite_description" (the visual field)
		# are supposed to have sprites. "state" is gameplay data (health, contents, etc.)
		# and must NOT trigger sprite requests. This prevents the ~100x Inventory 404 spam
		# (Inventory has a state like the item list but sprite_description is empty).
		var sprite_desc: String = ""
		if obj is Dictionary:
			var sd = obj.get("sprite_description", "")
			if sd is String:
				sprite_desc = sd
		else:
			if "sprite_description" in obj:
				var sd = obj.sprite_description
				if sd is String:
					sprite_desc = sd

		var current_desc: String = ""
		if sprite_desc.strip_edges() != "":
			current_desc = sprite_desc
			# A designer-picked sprite (sprite_id) changes the picture without changing the text.
			if obj is Dictionary and str(obj.get("sprite_id", "")) != "":
				current_desc += "|" + str(obj.get("sprite_id"))

		var has_cached: bool = _sprite_cache.has(obj_name)

		# Up to date. If the visual description changed, re-fetch but keep showing the old
		# image until the new one arrives.
		if has_cached and current_desc == str(_cached_for.get(obj_name, "")):
			continue

		var url: String = sprite_urls.get(obj_name, "")

		# Robustness: synthesize the sprite URL for objects that have a sprite_description
		# in the live data even if the hint map (sprite_urls) omitted them (common for
		# corpses after a kill, or any dynamic visual update).
		if url.is_empty() and current_desc != "":
			var sid: String = ""
			if backend_client:
				if "session_id" in backend_client:
					sid = str(backend_client.session_id)
				elif backend_client.has_method("get"):
					sid = str(backend_client.get("session_id"))
			if sid != "":
				url = "/sessions/%s/sprites/%s/64" % [sid, obj_name]

		if not url.is_empty():
			if backend_client.has_method("is_sprite_fetch_blocked") and backend_client.is_sprite_fetch_blocked(obj_name, 64):
				continue
			_sprite_descriptions[obj_name] = current_desc
			backend_client.fetch_sprite(url, obj_name, 64)


func _get_sorted_layers(cell: String) -> Array[String]:
	return sorted_layers(cell, _current_objects)


## A cell's object names in draw order (lowest z_index first). Shared with the editor's grid.
static func sorted_layers(cell: String, objects: Dictionary) -> Array[String]:
	var names := cell.split(";", false)
	var render_list: Array = []

	for n in names:
		n = n.strip_edges()
		if n.is_empty():
			continue
		var z := 100
		if objects.has(n):
			var obj = objects[n]
			if obj is Dictionary:
				z = obj.get("z_index", 100)
			else:
				z = obj.z_index if "z_index" in obj else 100
		render_list.append({"name": n, "z": z})

	render_list.sort_custom(func(a, b): return a.z < b.z)

	var result: Array[String] = []
	for item in render_list:
		result.append(item.name)
	return result


## True when the object asks for its sprite to cover the whole cell (floors, walls, overlays).
static func fills_cell(obj) -> bool:
	if obj is Dictionary:
		var v = obj.get("fill_cell", false)
		return v == true or str(v).to_lower() == "true"
	return false


## The part of a sprite that is actually drawn (alpha > 0), or the whole image if it is empty.
static func art_rect(img: Image) -> Rect2i:
	var r := img.get_used_rect()
	if r.size.x <= 0 or r.size.y <= 0:
		return Rect2i(Vector2i.ZERO, img.get_size())
	return r


## Pixels at or above this alpha count as the sprite's solid art when filling a cell.
const FILL_MIN_ALPHA := 128


## Bounding box of the solid art (alpha >= FILL_MIN_ALPHA), so faint chroma-key fringe does
## not leave a see-through border after scaling. Falls back to art_rect.
static func solid_rect(img: Image) -> Rect2i:
	var w := img.get_width()
	var h := img.get_height()
	var data := img.get_data()
	var x0 := w
	var y0 := h
	var x1 := -1
	var y1 := -1
	for y in h:
		var row := y * w * 4
		for x in w:
			if data[row + x * 4 + 3] >= FILL_MIN_ALPHA:
				x0 = mini(x0, x)
				x1 = maxi(x1, x)
				y0 = mini(y0, y)
				y1 = maxi(y1, y)
	if x1 < 0:
		return art_rect(img)
	return Rect2i(x0, y0, x1 - x0 + 1, y1 - y0 + 1)


## A fill_cell sprite: cropped to its solid art, then scaled up (aspect kept) until it covers
## the whole size x size tile; whatever spills past the tile edges is cut off, centered.
## Transparency inside the art is kept. Works on any cached sprite, padded or not, so toggling
## fill_cell never needs a new image.
static func fill_image(img: Image, size: int) -> Image:
	var src := img
	if src.is_compressed() or src.get_format() != Image.FORMAT_RGBA8:
		src = img.duplicate() as Image
		if src.is_compressed():
			src.decompress()
		src.convert(Image.FORMAT_RGBA8)
	var out := src.get_region(solid_rect(src))
	out.clear_mipmaps()
	var scale := maxf(float(size) / out.get_width(), float(size) / out.get_height())
	var w := maxi(size, ceili(out.get_width() * scale))
	var h := maxi(size, ceili(out.get_height() * scale))
	out.resize(w, h, Image.INTERPOLATE_NEAREST)
	return out.get_region(Rect2i((w - size) / 2, (h - size) / 2, size, size))


## Placeholder color for an object whose sprite is not loaded yet. Shared with the editor's grid.
static func fallback_color(name: String, obj: Variant = null) -> Color:
	var color := Color(0.4, 0.6, 0.9)
	var is_player := obj is Dictionary and str(obj.get("state", "")).findn("ControlledBy") >= 0
	if obj == null:
		is_player = "PlayerBody" in name  # no object data (editor palette): older levels' name
	if "Wall" in name:
		color = Color(0.25, 0.25, 0.28)
	elif is_player:
		color = Color(1.0, 0.85, 0.2)
	elif "Floor" in name:
		color = Color(0.82, 0.78, 0.70)
	return color


func _on_sprite_loaded(object_name: String, size: int, image: Image) -> void:
	if size != 64:
		return
	_sprite_cache[object_name] = image
	_fill_cache.erase(object_name)
	_cached_for[object_name] = _sprite_descriptions.get(object_name, "")
	if not _current_grid.is_empty():
		# Retry any siblings still missing (e.g. after backoff expires).
		_request_missing_sprites(_current_objects, _sprite_urls)
		_redraw_from_cache()


## A failed sprite is retried once its backoff ends, even if no new turn redraws the map.
func _on_sprite_failed(object_name: String, size: int, retry_in_sec: float) -> void:
	if size != 64 or _retry_pending.get(object_name, false) or not is_inside_tree():
		return
	_retry_pending[object_name] = true
	get_tree().create_timer(retry_in_sec + 0.05).timeout.connect(func() -> void:
		_retry_pending.erase(object_name)
		if not _current_grid.is_empty():
			_request_missing_sprites(_current_objects, _sprite_urls))


func _draw_blank() -> void:
	var img = Image.create(640, 640, false, Image.FORMAT_RGBA8)
	img.fill(Color(0.12, 0.12, 0.14, 1.0))
	var tex = ImageTexture.create_from_image(img)
	_texture_rect.texture = tex


func _draw_fallback_marker(img: Image, pos: Vector2i, name: String) -> void:
	var color := fallback_color(name, _current_objects.get(name, {}))

	var r := Rect2i(pos.x, pos.y, cell_size, cell_size)
	for yy in range(r.position.y, r.position.y + r.size.y):
		for xx in range(r.position.x, r.position.x + r.size.x):
			if xx >= 0 and yy >= 0 and xx < img.get_width() and yy < img.get_height():
				img.set_pixel(xx, yy, color)

func set_actor_hidden(actor_name: String, hidden: bool) -> void:
	if hidden:
		_hidden_actors[actor_name] = true
	else:
		_hidden_actors.erase(actor_name)


func redraw() -> void:
	_redraw_from_cache()


func get_actor_sprite_texture(actor_name: String) -> Texture2D:
	var sprite := _sprite_cache.get(actor_name) as Image
	if sprite:
		if fills_cell(_current_objects.get(actor_name)):
			if not _fill_cache.has(actor_name):
				_fill_cache[actor_name] = fill_image(sprite, cell_size)
			sprite = _fill_cache[actor_name]
		return ImageTexture.create_from_image(sprite)
	var fallback := Image.create(cell_size, cell_size, false, Image.FORMAT_RGBA8)
	fallback.fill(Color(0, 0, 0, 0))
	_draw_fallback_marker(fallback, Vector2i.ZERO, actor_name)
	return ImageTexture.create_from_image(fallback)
