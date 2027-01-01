extends Button

## One palette entry on the Grid tab: the object's sprite (or its placeholder color) and name.
## Drag it onto a tile, or click it and then click tiles.

const DRAG_TYPE := "pw_editor_object"
const Lanczos := preload("res://scripts/lanczos_sprites.gd")

var obj_name := ""
var texture: Texture2D


func setup(name_: String, tex: Texture2D, info: String) -> void:
	obj_name = name_
	texture = tex
	name = "Palette_" + name_
	toggle_mode = true
	text = name_
	tooltip_text = info + "\nDrag onto a tile, or click here and then click tiles."
	custom_minimum_size = Vector2(120, 64)
	alignment = HORIZONTAL_ALIGNMENT_LEFT
	expand_icon = false
	icon = tex if tex else _placeholder_icon(name_)
	add_theme_constant_override("icon_max_width", 40)
	Lanczos.attach(self)


static func _placeholder_icon(name_: String) -> Texture2D:
	var img := Image.create(40, 40, false, Image.FORMAT_RGBA8)
	img.fill(GridRenderer.fallback_color(name_))
	return ImageTexture.create_from_image(img)


func _get_drag_data(_at_position: Vector2):
	var preview := TextureRect.new()
	preview.texture = icon
	preview.custom_minimum_size = Vector2(48, 48)
	preview.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	preview.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	Lanczos.attach(preview)
	preview.modulate = Color(1, 1, 1, 0.8)
	if get_viewport() and get_viewport().gui_is_dragging():
		set_drag_preview(preview)
	else:
		preview.queue_free()
	return {"type": DRAG_TYPE, "name": obj_name}
