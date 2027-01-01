extends RefCounted

## Sprite scaling for every realm. Godot draws with nearest or linear filtering only, so each
## sprite is resized on the CPU with Lanczos to its on-screen pixel size and cached per size.

const GridRendererScript := preload("res://scripts/grid_renderer.gd")
const MAX_PIXELS := 24 * 1024 * 1024
const MAX_ENTRIES := 512

static var _cache: Dictionary = {}       # source instance id -> {"source": Image, "sizes": {...}}
static var _texture_sources: Dictionary = {}  # texture instance id -> {"texture": Texture2D, "image": Image}
static var _pixels := 0
static var _entries := 0
static var resize_count := 0


static func clear_cache() -> void:
	_cache.clear()
	_texture_sources.clear()
	_pixels = 0
	_entries = 0


static func pixel_scale(item: CanvasItem) -> Vector2:
	if item == null or not item.is_inside_tree():
		return Vector2.ONE
	var t := item.get_global_transform_with_canvas()
	var vp := item.get_viewport()
	while vp != null:
		t = vp.get_final_transform() * t
		if vp is Window and (vp as Window).is_embedded() and vp.get_parent() != null:
			vp = vp.get_parent().get_viewport()
		else:
			break
	var s := Vector2(t.x.length(), t.y.length())
	if s.x <= 0.0 or s.y <= 0.0:
		return Vector2.ONE
	return s


static func _evict_if_needed() -> void:
	if _pixels <= MAX_PIXELS and _entries <= MAX_ENTRIES and _texture_sources.size() <= MAX_ENTRIES:
		return
	# Keep the cache bounded. Displayed textures remain owned by their controls.
	clear_cache()


static func resized(src: Image, target: Vector2i, fill: bool = false) -> Image:
	if src == null or src.is_empty():
		return src
	target = Vector2i(maxi(1, target.x), maxi(1, target.y))
	var id := src.get_instance_id()
	var key := Vector3i(target.x, target.y, 1 if fill else 0)
	if _cache.has(id):
		var sizes: Dictionary = _cache[id]["sizes"]
		if sizes.has(key):
			return sizes[key]["image"]
	_evict_if_needed()
	var out: Image
	if fill:
		out = GridRendererScript.fill_image(src, target.x)
	elif src.get_size() == target and not src.is_compressed() and src.get_format() == Image.FORMAT_RGBA8:
		out = src
	else:
		out = src.duplicate() as Image
		if out.is_compressed():
			out.decompress()
		if out.get_format() != Image.FORMAT_RGBA8:
			out.convert(Image.FORMAT_RGBA8)
		out.clear_mipmaps()
		if out.get_size() != target:
			out.resize(target.x, target.y, Image.INTERPOLATE_LANCZOS)
		resize_count += 1
	if not _cache.has(id):
		_cache[id] = {"source": src, "sizes": {}}
	_cache[id]["sizes"][key] = {"image": out}
	_entries += 1
	_pixels += target.x * target.y
	return out


static func source_of(tex: Texture2D) -> Texture2D:
	if tex != null and tex.has_meta("lanczos_source"):
		return tex.get_meta("lanczos_source") as Texture2D
	return tex


static func image_of(tex: Texture2D) -> Image:
	tex = source_of(tex)
	if tex == null:
		return null
	var id := tex.get_instance_id()
	if _texture_sources.has(id):
		return _texture_sources[id]["image"]
	var img := tex.get_image()
	if img != null:
		_texture_sources[id] = {"texture": tex, "image": img}
	return img


static func texture_for(tex: Texture2D, target: Vector2i, fill: bool = false) -> Texture2D:
	tex = source_of(tex)
	if tex == null:
		return null
	var img := image_of(tex)
	if img == null or img.is_empty():
		return tex
	target = Vector2i(maxi(1, target.x), maxi(1, target.y))
	var out := resized(img, target, fill)
	var sizes: Dictionary = _cache[img.get_instance_id()]["sizes"]
	var rec: Dictionary = sizes[Vector3i(target.x, target.y, 1 if fill else 0)]
	if rec.has("texture") and rec.get("source_texture") == tex:
		return rec["texture"]
	var result: Texture2D
	if out == img:
		result = tex
	else:
		result = ImageTexture.create_from_image(out)
		result.set_meta("lanczos_source", tex)
	rec["texture"] = result
	rec["source_texture"] = tex
	return result


## Pixel size of a sprite fitted, aspect kept, into a control.
static func fit_size(src: Image, box: Vector2, scale: Vector2) -> Vector2i:
	var physical := box * scale
	var ratio := minf(physical.x / float(src.get_width()), physical.y / float(src.get_height()))
	return Vector2i(maxi(1, roundi(src.get_width() * ratio)), maxi(1, roundi(src.get_height() * ratio)))


static func attach(control: Control, fill: bool = false) -> Node:
	control.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	var existing := control.get_node_or_null("LanczosSprite")
	if existing != null:
		existing.fill = fill
		existing.refresh()
		return existing
	var watcher := Watcher.new()
	watcher.name = "LanczosSprite"
	watcher.control = control
	watcher.fill = fill
	control.add_child(watcher)
	watcher.refresh()
	return watcher


## Watches only for a new sprite, a new control size, or a new window scale.
class Watcher extends Node:
	var control: Control
	var fill := false
	var _source: Texture2D = null
	var _shown: Texture2D = null
	var _last_target := Vector2i.ZERO
	var _last_fill := false

	func _process(_delta: float) -> void:
		if control != null and control.is_visible_in_tree():
			refresh()

	func _current() -> Texture2D:
		if control is Button:
			return (control as Button).icon
		return (control as TextureRect).texture

	func source() -> Texture2D:
		var current := _current()
		if current != _shown:
			return current.get_meta("lanczos_source") as Texture2D if current != null and current.has_meta("lanczos_source") else current
		return _source

	func refresh() -> void:
		if control == null or not is_instance_valid(control):
			return
		var helper = get_script()
		helper = load("res://scripts/lanczos_sprites.gd")
		var src := source()
		if src == null:
			_source = null
			_shown = null
			_last_target = Vector2i.ZERO
			return
		var img: Image = helper.image_of(src)
		if img == null or img.is_empty():
			return
		var scale: Vector2 = helper.pixel_scale(control)
		var box := control.size
		var is_button := control is Button
		if is_button:
			var limit := float(control.get_theme_constant("icon_max_width"))
			box = Vector2(limit, limit)
		else:
			if box.x <= 0.0:
				box.x = control.custom_minimum_size.x
			if box.y <= 0.0:
				box.y = control.custom_minimum_size.y
		if box.x <= 0.0 or box.y <= 0.0:
			return
		var dims := img.get_size()
		if fill:
			dims = Vector2i(maxi(dims.x, 1), maxi(dims.x, 1))
		var ratio := minf(box.x * scale.x / float(dims.x), box.y * scale.y / float(dims.y))
		if is_button:
			# Buttons shrink large icons but do not enlarge small ones.
			var logical := minf(box.x / float(dims.x), box.y / float(dims.y))
			if logical > 1.0:
				ratio = minf(scale.x, scale.y)
		var target := Vector2i(maxi(1, roundi(dims.x * ratio)), maxi(1, roundi(dims.y * ratio)))
		if is_button:
			# Keep the button icon at its intended logical size: Button only scales an icon
			# down when it is wider than icon_max_width.
			var logical_w := minf(box.x, float(dims.x))
			if float(target.x) < logical_w:
				target = Vector2i.ZERO
		if target == Vector2i.ZERO:
			if src != _source or _current() != _shown:
				(control as Button).icon = src
				_source = src
				_shown = src
			return
		if src == _source and target == _last_target and fill == _last_fill and _current() == _shown:
			return
		var out: Texture2D = helper.texture_for(src, target, fill)
		if is_button:
			(control as Button).icon = out
		else:
			(control as TextureRect).texture = out
		_source = src
		_shown = out
		_last_target = target
		_last_fill = fill
