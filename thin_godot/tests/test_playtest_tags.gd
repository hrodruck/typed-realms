extends SceneTree

## Headless test: playtest tags parsed from the page query string.
##   godot --headless --path thin_godot --script res://tests/test_playtest_tags.gd

const PlaytestTags := preload("res://scripts/playtest_tags.gd")

var _failures := 0


func _check(cond: bool, what: String) -> void:
	if not cond:
		_failures += 1
		printerr("FAIL: " + what)


func _initialize() -> void:
	_check(PlaytestTags.parse_query("").is_empty(), "empty search gives no tags")
	_check(PlaytestTags.parse_query("?").is_empty(), "bare question mark gives no tags")
	_check(PlaytestTags.parse_query("?join=abc").is_empty(), "join alone is not a playtest tag")

	var tags := PlaytestTags.parse_query("?participant=p01&cohort=c1&source=playtest&brief=hall&consent=yes")
	_check(tags.get("participant") == "p01", "participant is read")
	_check(tags.get("cohort") == "c1", "cohort is read")
	_check(tags.get("source") == "playtest", "source is read")
	_check(tags.get("brief") == "hall", "brief is read")
	_check(tags.get("consent") == true, "consent yes is true")

	var decoded := PlaytestTags.parse_query("?participant=p%2001&cohort=dec%2Bmagic&brief=Hall+of+Lamps&source=play%2Ftest")
	_check(decoded.get("participant") == "p 01", "percent-encoded space is decoded: %s" % decoded.get("participant"))
	_check(decoded.get("cohort") == "dec+magic", "percent-encoded plus is decoded: %s" % decoded.get("cohort"))
	_check(decoded.get("brief") == "Hall of Lamps", "plus is decoded as space: %s" % decoded.get("brief"))
	_check(decoded.get("source") == "play/test", "percent-encoded slash is decoded: %s" % decoded.get("source"))

	_check(PlaytestTags.parse_query("?consent=1").get("consent") == true, "consent 1 is true")
	_check(PlaytestTags.parse_query("?consent=TRUE").get("consent") == true, "consent TRUE is true")
	_check(PlaytestTags.parse_query("?consent=on").get("consent") == true, "consent on is true")
	_check(PlaytestTags.parse_query("?consent=0").get("consent") == false, "consent 0 is false")
	_check(PlaytestTags.parse_query("?consent=false").get("consent") == false, "consent false is false")
	_check(PlaytestTags.parse_query("?consent=NO").get("consent") == false, "consent NO is false")
	_check(PlaytestTags.parse_query("?consent=off").get("consent") == false, "consent off is false")
	_check(not PlaytestTags.parse_query("?consent=maybe").has("consent"), "unknown consent is omitted")
	_check(not PlaytestTags.parse_query("?consent=").has("consent"), "blank consent is omitted")
	_check(not PlaytestTags.parse_query("?consent").has("consent"), "consent without a value is omitted")

	_check(PlaytestTags.parse_query("?participant=&cohort=%20%20&source=playtest").get("source") == "playtest", "blank strings are omitted, others kept")
	_check(not PlaytestTags.parse_query("?participant=&cohort=%20%20").has("participant"), "empty participant omitted")
	_check(not PlaytestTags.parse_query("?participant=&cohort=%20%20").has("cohort"), "whitespace-only cohort omitted")
	_check(PlaytestTags.parse_query("?participant=%20p01%20").get("participant") == "p01", "participant is trimmed")

	var mixed := PlaytestTags.parse_query("?join=3f2b8c1e-9a4d-4e7f-8b21-0c5d6e7f8a90&participant=anon_42&consent=true")
	_check(mixed.get("participant") == "anon_42", "playtest tags coexist with join")
	_check(mixed.get("consent") == true, "consent coexists with join")
	_check(not mixed.has("join"), "join is not copied into playtest tags")

	if _failures == 0:
		print("test_playtest_tags: OK")
	quit(1 if _failures > 0 else 0)
