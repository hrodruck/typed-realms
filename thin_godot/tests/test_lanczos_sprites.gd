extends SceneTree

const Lanczos := preload("res://scripts/lanczos_sprites.gd")
var failures := 0

func check(ok: bool, what: String) -> void:
	if not ok:
		failures += 1
		printerr("FAIL: ", what)

func _sample() -> Image:
	var img := Image.create(16, 16, false, Image.FORMAT_RGBA8)
	for y in 16:
		for x in 16:
			img.set_pixel(x, y, Color(float(x) / 15.0, float(y) / 15.0, 1.0 if (x + y) % 3 == 0 else 0.0, 1.0))
	return img

func _initialize() -> void:
	Lanczos.clear_cache()
	var src := _sample()
	var expected := src.duplicate() as Image
	expected.resize(37, 29, Image.INTERPOLATE_LANCZOS)
	var before := Lanczos.resize_count
	var a := Lanczos.resized(src, Vector2i(37, 29))
	check(a.get_size() == Vector2i(37, 29), "resized to requested size")
	check(a.get_data() == expected.get_data(), "pixels equal Lanczos resize")
	check(src.get_size() == Vector2i(16, 16), "source image unchanged")
	var b := Lanczos.resized(src, Vector2i(37, 29))
	check(a == b and Lanczos.resize_count == before + 1, "same size reuses cache")

	var tex := ImageTexture.create_from_image(src)
	var ta := Lanczos.texture_for(tex, Vector2i(31, 31))
	var tb := Lanczos.texture_for(tex, Vector2i(31, 31))
	check(ta == tb, "texture cached per size")
	check(Lanczos.source_of(ta) == tex, "derived texture keeps original source")

	var panel: Control = load("res://scenes/panels/GridPanel.tscn").instantiate()
	root.add_child(panel)
	panel.scale = Vector2.ONE
	panel.size = Vector2(640, 640)
	await process_frame
	var renderer = panel.renderer
	renderer._sprite_cache["Tile"] = src
	renderer.render_grid([["Tile;Tile", "Tile"], ["Tile", "Tile"]], {})
	await process_frame
	var first: int = renderer._display_cell_size
	check(panel.texture != null and panel.texture.get_width() == first * 2, "grid uses on-screen cell size")
	check(panel.texture_filter == CanvasItem.TEXTURE_FILTER_LINEAR, "grid uses linear filter")
	var count := Lanczos.resize_count
	renderer.redraw()
	check(Lanczos.resize_count == count, "redraw reuses cached grid sprites")

	panel.scale = Vector2(1.5, 1.5)
	await process_frame
	await process_frame
	var second: int = renderer._display_cell_size
	check(second != first, "zoom changes rendered cell size: %d -> %d" % [first, second])
	var grid_expected: Image = Lanczos.resized(src, Vector2i(second, second))
	var direct := src.duplicate() as Image
	direct.resize(second, second, Image.INTERPOLATE_LANCZOS)
	check(grid_expected.get_data() == direct.get_data(), "new size resized from original with Lanczos")
	check(renderer.get_actor_sprite_texture("Tile").get_width() == second, "animated sprite matches cell size")

	var preview := TextureRect.new()
	preview.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	preview.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	root.add_child(preview)
	preview.scale = Vector2(10, 10)
	preview.size = Vector2(20, 20)
	preview.texture = tex
	var watcher = Lanczos.attach(preview)
	await process_frame
	watcher.refresh()
	var shown: Texture2D = preview.texture
	check(preview.texture_filter == CanvasItem.TEXTURE_FILTER_LINEAR, "preview uses linear filter")
	check(Lanczos.source_of(shown) == tex, "preview retains source")
	var psize := shown.get_size()
	preview.size = Vector2(30, 30)
	watcher.refresh()
	check(preview.texture.get_size() != psize, "preview resizes with control")
	var other := ImageTexture.create_from_image(GridRenderer.fill_image(src, 16))
	preview.texture = other
	watcher.refresh()
	check(Lanczos.source_of(preview.texture) == other, "preview accepts a replacement sprite")
	preview.texture = null
	watcher.refresh()
	check(preview.texture == null, "preview can be cleared")

	var editor = load("res://scripts/editor_grid_view.gd").new()
	root.add_child(editor)
	editor.set_data([["Tile"]], {}, {"Tile": tex})
	await process_frame

	var palette = load("res://scripts/editor_palette_item.gd").new()
	root.add_child(palette)
	palette.setup("Tile", tex, "")
	await process_frame
	check(palette.texture_filter == CanvasItem.TEXTURE_FILTER_LINEAR, "palette uses linear filter")
	check(Lanczos.source_of(palette.icon) == tex, "palette keeps source sprite")

	check(load("res://scenes/main.tscn") != null, "main scene loads")
	check(load("res://scripts/level_editor_screen.gd") != null, "editor script loads")

	print("lanczos failures: ", failures)
	quit(1 if failures else 0)
