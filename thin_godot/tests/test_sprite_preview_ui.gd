extends SceneTree

## Headless test for sprite previews on Objects tab cards: requests only on clicks, the
## picked sprite_id saved with the level, version arrows, free cached sprites, no budget or quota anywhere in the UI, Fetch sprite vs Show sprite.
##   godot --headless --path thin_godot --script res://tests/test_sprite_preview_ui.gd

const LevelData := preload("res://scripts/level_data.gd")
const Http := preload("res://scripts/http_client.gd")


class FakeBackend extends Node:
	signal sprite_preview_received(object_name: String, data: Dictionary)
	signal sprite_preview_failed(object_name: String, message: String, budget_exhausted: bool)
	signal cached_sprites_received(sprites: Dictionary)
	var session_id := ""
	var calls: Array = []

	func request_sprite_preview(n: String, d: String, regen: bool, sid: String = "", existing_only: bool = false, _sprite_style: String = "", fill_cell: bool = false) -> void:
		calls.append(["preview", n, d, regen, sid, existing_only, fill_cell])

	func fetch_cached_sprites(objects: Dictionary) -> void:
		calls.append(["cached", objects])


	func count(kind: String) -> int:
		return calls.filter(func(c): return c[0] == kind).size()


var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _png_b64(size: int, color: Color) -> String:
	var img := Image.create(size, size, false, Image.FORMAT_RGBA8)
	img.fill(color)
	return Marshalls.raw_to_base64(img.save_png_to_buffer())


func _reply(sid: String, color: Color, source := "generated") -> Dictionary:
	return {"sprite_id": sid, "image_png_b64": _png_b64(256, color), "thumb_png_b64": _png_b64(64, color), "source": source,
		"budget": {"remaining_usd": 2.43, "limit_usd": 2.5, "exhausted": false}}


func _initialize() -> void:
	var limited: Dictionary = Http.parse_sprite_preview_response(HTTPRequest.RESULT_SUCCESS, 429, "{\"detail\": \"Sprite previews have used today's shared budget.\"}")
	_check(limited == {"ok": false, "message": Http.SPRITE_LIMIT_MESSAGE, "budget_exhausted": true}, "429 gets the neutral message")
	_check(not _mentions_budget(Http.SPRITE_LIMIT_MESSAGE) and not _mentions_budget(Http.ASSISTANT_LIMIT_MESSAGE), "limit messages say nothing about budget")
	var editor = load("res://scenes/panels/LevelEditorScreen.tscn").instantiate()
	var fake := FakeBackend.new()
	root.add_child(fake)
	editor._backend = fake
	root.add_child(editor)
	await process_frame
	# _ready connected BackendClient; wire the fake by hand.
	fake.sprite_preview_received.connect(editor._on_sprite_preview_received)
	fake.sprite_preview_failed.connect(editor._on_sprite_preview_failed)
	fake.cached_sprites_received.connect(editor._on_cached_sprites_received)
	editor._backend = fake
	editor.show()
	editor._populate_from_level(LevelData.load_template())
	_check(fake.count("preview") == 0, "loading a level draws nothing")
	_check(fake.count("budget") == 0 and not fake.has_method("fetch_sprite_budget"), "no budget fetch")
	_check(editor.find_child("SpriteBudgetLabel", true, false) == null, "no budget label")
	_check(fake.count("cached") == 1, "existing sprites are looked up (free)")
	var cached_objects: Dictionary = fake.calls[-1][1]
	_check(cached_objects.has("Floor") and not cached_objects.has("Inventory"), "lookup skips objects without a look")
	_check(cached_objects.has("Floor") and cached_objects["Floor"].get("fill_cell") == true, "cached lookup sends Floor's fill_cell")
	_check(cached_objects.has("PlayerBody") and cached_objects["PlayerBody"].get("fill_cell") == false, "cached lookup sends fill_cell false for props")

	fake.cached_sprites_received.emit({"Floor": {"thumb_png_b64": _png_b64(64, Color.GRAY), "source": "cache"}})
	_check(editor.sprite_thumbs.has("Floor"), "cached Floor sprite kept for the grid")
	var floor_card: VBoxContainer = editor._card_for_object("Floor")
	_check((floor_card.find_child("SpriteThumb", true, false) as TextureRect).texture != null, "Floor card shows its sprite")

	var hero: VBoxContainer = editor._card_for_object("PlayerBody")
	_check((hero.find_child("SpritePlaceholder", true, false) as Label).visible, "placeholder before any sprite")
	editor.request_sprite(hero, true)
	_check(fake.calls[-1][0] == "preview" and fake.calls[-1][3] == true, "Draw a new version asks to regenerate")
	_check((hero.find_child("NewSpriteButton", true, false) as Button).disabled, "buttons wait while drawing")
	fake.sprite_preview_received.emit("PlayerBody", _reply("pick_00000000000000a1", Color.RED))
	editor.request_sprite(hero, true)
	fake.sprite_preview_received.emit("PlayerBody", _reply("pick_00000000000000b2", Color.BLUE))
	var objects: Dictionary = editor._assemble_objects()["Objects"]
	_check(objects["PlayerBody"].get("sprite_id") == "pick_00000000000000b2", "latest pick saved with the level")
	editor._step_sprite_version(hero, -1)
	objects = editor._assemble_objects()["Objects"]
	_check(objects["PlayerBody"].get("sprite_id") == "pick_00000000000000a1", "arrow picks the earlier version")
	_check((hero.find_child("SpriteNote", true, false) as Label).text.begins_with("Players will see this version (1 of 2)"), "note says which version players see")

	# Show sprite opens the larger view, the same as clicking the picture; Fetch sprite asks the server.
	var before_show := fake.count("preview")
	var show_btn: Button = hero.find_child("ShowSpriteButton", true, false)
	_check(show_btn.text == "Show sprite" and (hero.find_child("FetchSpriteButton", true, false) as Button).text == "Fetch sprite", "button labels")
	show_btn.pressed.emit()
	var dialog: AcceptDialog = null
	for c in editor.get_children():
		if c is AcceptDialog and c.title == "PlayerBody" and c.visible:
			dialog = c
	_check(dialog != null, "Show sprite opens the large view")
	if dialog:
		var big: TextureRect = dialog.find_child("BigSprite", true, false)
		_check(big != null and big.texture == (hero.find_child("SpriteThumb", true, false) as TextureRect).texture, "large view shows the current version")
		_check(big != null and big.custom_minimum_size == Vector2(256, 256), "large view is 256 px like the game")
		_check(big != null and big.texture.get_width() == 256, "the shown image is the 256 px version")
		dialog.queue_free()
	_check(fake.count("preview") == before_show, "Show sprite asks nothing when the 256 px image is already here")

	# A card with only the small cached sprite asks for the existing 256 px one (never draws).
	(floor_card.find_child("ShowSpriteButton", true, false) as Button).pressed.emit()
	_check(fake.calls[-1][0] == "preview" and fake.calls[-1][3] == false and fake.calls[-1][5] == true, "large view asks for the existing 256 px sprite only")
	var floor_dialog = floor_card.get_meta("big_dialog")
	_check(floor_dialog != null and (floor_dialog.find_child("BigSpriteNote", true, false) as Label).text.contains("full-size"), "small one shown while loading")
	fake.sprite_preview_received.emit("Floor", _reply("", Color.GRAY, "cache"))
	_check((floor_dialog.find_child("BigSprite", true, false) as TextureRect).texture.get_width() == 256, "large view switches to 256 px")
	_check((floor_dialog.find_child("BigSpriteNote", true, false) as Label).text == "", "loading note cleared")
	floor_dialog.queue_free()
	_check(fake.calls[-1][6] == true, "large view asks for Floor's fill_cell sprite")
	var floor_fill: CheckBox = floor_card.find_child("FillCellCheck", true, false)
	floor_fill.button_pressed = false
	editor._request_cached_sprites()
	_check(fake.calls[-1][1]["Floor"].get("fill_cell") == false, "cached lookup follows the fill_cell checkbox")
	floor_fill.button_pressed = true
	# Not available: the card is left alone and the view says so.
	var floor_note := (floor_card.find_child("SpriteNote", true, false) as Label).text
	floor_card.get_meta("sprite_versions")[0]["full"] = false
	(floor_card.find_child("ShowSpriteButton", true, false) as Button).pressed.emit()
	fake.sprite_preview_failed.emit("Floor", "No full-size sprite exists for this look yet.", false)
	_check((floor_card.find_child("SpriteNote", true, false) as Label).text == floor_note, "card note untouched")
	_check((floor_card.get_meta("big_dialog").find_child("BigSpriteNote", true, false) as Label).text.contains("not available"), "view explains")
	floor_card.get_meta("big_dialog").queue_free()
	_check(not _ui_mentions_budget(editor), "no budget text in the editor")

	editor.request_sprite(hero, false)
	_check(fake.calls[-1][4] == "pick_00000000000000a1", "Fetch sprite sends the current pick (free on the server)")
	fake.sprite_preview_failed.emit("PlayerBody", Http.SPRITE_LIMIT_MESSAGE, true)
	_check((hero.find_child("SpriteNote", true, false) as Label).text == Http.SPRITE_LIMIT_MESSAGE, "failure explained on the card")
	_check(not (hero.find_child("FetchSpriteButton", true, false) as Button).disabled, "buttons back after a failure")
	_check(not _ui_mentions_budget(editor), "no budget text after a refusal")

	var sprite_edit: TextEdit = hero.get_node("SpriteEdit")
	sprite_edit.text = "knight without a helmet"
	editor._on_sprite_description_edited(hero)
	_check((hero.find_child("SpriteNote", true, false) as Label).text.contains("look changed"), "stale pick explained")

	sprite_edit.text = ""
	var before := fake.count("preview")
	editor.request_sprite(hero, false)
	_check(fake.count("preview") == before, "no request without a look")
	editor.queue_free()
	print("sprite preview ui test: %d failures" % _failures)
	quit(1 if _failures > 0 else 0)


static func _mentions_budget(text: String) -> bool:
	var t := text.to_lower()
	return t.contains("budget") or t.contains("quota") or t.contains("us$") or t.contains("usd")


## Any Label, Button text or tooltip in the editor that talks about budget or quota.
func _ui_mentions_budget(node: Node) -> bool:
	if node is Control and _mentions_budget((node as Control).tooltip_text):
		return true
	if (node is Label or node is Button) and _mentions_budget(node.text):
		return true
	for c in node.get_children():
		if _ui_mentions_budget(c):
			return true
	return false
