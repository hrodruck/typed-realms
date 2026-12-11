extends SceneTree

## Headless test: whitelisted narrative markup is kept, everything else escaped.
##   godot --headless --path thin_godot --script res://tests/test_rich_text.gd

const RichText := preload("res://scripts/rich_text.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _s(t: String) -> String:
	return RichText.sanitize(t)


func _initialize() -> void:
	_check(_s("plain text") == "plain text", "plain text unchanged")
	_check(_s("[b]Goblin[/b] hits") == "[b]Goblin[/b] hits", "bold kept")
	_check(_s("[I]x[/I]") == "[i]x[/i]", "tags normalized to lower case")
	_check(_s("[color=red]3 damage[/color]") == "[color=#ff6b6b]3 damage[/color]", "named color mapped")
	_check(_s("[color=#000000]x[/color]").begins_with("[color=#"), "hex color accepted")
	_check(_s("[color=#000000]x[/color]") != "[color=#000000]x[/color]", "dark hex lightened")
	_check(_s("[url=http://x]hi[/url]") == "[lb]url=http://x[rb]hi[lb]/url[rb]", "url escaped")
	_check(_s("[img]a.png[/img]").begins_with("[lb]img"), "img escaped")
	_check(_s("[font_size=90]x").begins_with("[lb]font_size"), "font_size escaped")
	_check(_s("[color=blink]x[/color]") == "[lb]color=blink[rb]x", "unknown color escaped, stray closer dropped")
	_check(_s("[b]open") == "[b]open[/b]", "unclosed tag closed")
	_check(_s("x[/i]y") == "xy", "stray closer dropped")
	_check(_s("[b][i]x[/b]y[/i]") == "[b][i]x[/i][/b]y", "crossed tags degrade")
	_check(_s("a [ b ] c") == "a [lb] b [rb] c", "lone brackets escaped")
	_check(_s("[[b]x") == "[lb][b]x[/b]", "double bracket")
	_check(_s("[b][b][b][b][b]x") == "[b][b][b][b]x[/b][/b][/b][/b]", "depth capped")
	_check(RichText.strip("[b]A[/b] [color=red]B[/color] [x]") == "A B [x]", "strip removes only whitelisted tags")
	_check(RichText.strip("[Color] in check") == "[Color] in check", "bare [Color] placeholder kept")
	_check(_s("[Color] in check") == "[lb]Color[rb] in check", "bare [Color] escaped")

	_check(_s("[orange]battering ram</orange>") == "[color=#ffa94d]battering ram[/color]", "bare color + HTML closer")
	_check(_s("[b]You heft it and slam</b> it") == "[b]You heft it and slam[/b] it", "HTML </b> closes bold")
	_check(_s("[cyan]mirror shield[/cyan]") == "[color=#66d9e8]mirror shield[/color]", "bare cyan with BBCode closer")
	_check(_s("[color=orange]ram</orange>") == "[color=#ffa94d]ram[/color]", "color= open closed by HTML palette name")
	_check(_s("[purple]crack[/purple]") == "[color=#d0a2ff]crack[/color]", "bare purple")
	_check(_s("[Orange]x[/ORANGE]") == "[color=#ffa94d]x[/color]", "bare color case insensitive")
	_check(_s("x</b>y") == "xy", "stray HTML closer dropped")
	_check(_s("[foo]x[/foo]") == "[lb]foo[rb]x[lb]/foo[rb]", "unknown bare tag escaped")
	_check(_s("a</unknown>b") == "a[lb]/unknown[rb]b", "unknown HTML closer converted then escaped")
	_check(RichText.strip("[orange]A</orange> [b]B[/b]") == "A B", "strip bare color and HTML closer")

	_check(_s("**CRACK.**") == "[b]CRACK.[/b]", "markdown **bold**")
	var gaze := "The [color=red]**petrifying gaze** washes over the tiles ahead of you, ..."
	_check(
		_s(gaze) == "The [color=#ff6b6b][b]petrifying gaze[/b][/color] washes over the tiles ahead of you, ...",
		"unclosed color before bold ends at the bold, rest stays uncolored"
	)
	_check(_s("[color=orange]**gaze**[/color] rest") == "[color=#ffa94d][b]gaze[/b][/color] rest", "closed color around bold is unchanged")
	_check(_s("**bold**") == "[b]bold[/b]", "plain markdown bold without a color")
	_check(_s("[color=red]**gaze**[/red] rest") == "[color=#ff6b6b][b]gaze[/b][/color] rest", "palette closer still closes the color")
	_check(_s("[color=red]**ga[/color]ze**") == "[color=#ff6b6b][b]ga[/b][/color]ze", "closer inside the bold is not moved")
	_check(_s("[color=red]**gaze**</color> rest") == "[color=#ff6b6b][b]gaze[/b][/color] rest", "HTML color closer still closes the color")
	_check(_s("[color=orange]**gaze** suffix[/color]") == "[color=#ffa94d][b]gaze[/b] suffix[/color]", "color closed after the bold keeps the following words")
	_check(_s("[color=red] **gaze** rest") == "[color=#ff6b6b] [b]gaze[/b] rest[/color]", "color not glued to bold is left open")
	_check(RichText.strip(gaze) == "The petrifying gaze washes over the tiles ahead of you, ...", "strip unclosed color before bold")
	var purple := "Her eyes narrow. The [color=purple][b]cold, spreading light[/b] of her gaze washes over you ... Stone is eating her faster now.\n\nHealth: You 10/15, Medusa 1/6"
	_check(
		_s(purple) == "Her eyes narrow. The [color=#d0a2ff][b]cold, spreading light[/b][/color] of her gaze washes over you ... Stone is eating her faster now.\n\nHealth: You 10/15, Medusa 1/6",
		"unclosed color glued to [b] ends at the bold: " + _s(purple)
	)
	var paragraph := "[color=red]The air turns red.\n\nHealth: You 10/15"
	_check(
		_s(paragraph) == "[color=#ff6b6b]The air turns red.[/color]\n\nHealth: You 10/15",
		"unclosed color ends at the paragraph: " + _s(paragraph)
	)
	_check(_s("[color=blue][i]cold[/i] rest") == "[color=#74c0fc][i]cold[/i][/color] rest", "unclosed color glued to [i]")
	_check(_s("[color=gold][u]cold[/u] rest") == "[color=#ffd43b][u]cold[/u][/color] rest", "unclosed color glued to [u]")
	_check(_s("[color=red]*cold* rest") == "[color=#ff6b6b]*cold*[/color] rest", "unclosed color glued to markdown italic")
	_check(_s("[color=red][b]cold</b> rest") == "[color=#ff6b6b][b]cold[/b][/color] rest", "unclosed color glued to bold closed by HTML")
	_check(_s("[color=red]one\n\ntwo[/color]") == "[color=#ff6b6b]one\n\ntwo[/color]", "closed color keeps the next paragraph")
	_check(_s("[color=purple][b]cold[/b][/purple] rest") == "[color=#d0a2ff][b]cold[/b][/color] rest", "palette closer still ends the color")

	_check(_s("The jar **shatters**") == "The jar [b]shatters[/b]", "markdown bold mid-sentence")
	_check(_s("**hit** and **miss**") == "[b]hit[/b] and [b]miss[/b]", "multiple markdown bold pairs")
	_check(_s("**unclosed") == "**unclosed", "unpaired double asterisks left alone")
	_check(_s("trailing**") == "trailing**", "closing-only double asterisks left alone")
	_check(_s("*growls*") == "*growls*", "single asterisks left alone")
	_check(_s("3*4=12") == "3*4=12", "multiplication asterisks left alone")
	_check(RichText.strip("**CRACK.**") == "CRACK.", "strip markdown bold")


	var label := RichTextLabel.new()
	label.bbcode_enabled = true
	root.add_child(label)
	label.text = _s("[b]Hi[/b] [url]x[/url]")
	_check(label.get_parsed_text() == "Hi [url]x[/url]", "label shows escaped tags literally")
	label.queue_free()

	var tw: RichTextLabel = load("res://scripts/typewriter_label.gd").new()
	tw.bbcode_enabled = true  # as in NarrativePanel.tscn
	root.add_child(tw)
	tw.set_text_with_typing("[color=gold]Key[/color] [img]x[/img]")
	_check(tw.get_parsed_text() == "Key [img]x[/img]", "typewriter sanitizes: " + tw.get_parsed_text())
	_check(tw.visible_characters == 0, "typewriter starts hidden")
	tw.set_text_instant("[b]Done")
	_check(tw.text == "[b]Done[/b]" and tw.visible_characters == -1, "instant sanitizes")
	tw.queue_free()

	if _failures == 0:
		print("PASS test_rich_text")
		quit(0)
	else:
		quit(1)
