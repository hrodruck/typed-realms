from core.parser.response_parser import ResponseParser
from core.parser.rich_text import strip_markup


def test_strip_markup_removes_only_whitelisted_tags():
    assert strip_markup("[b]Goblin[/b] [color=red]3[/color] [I]x[/I]") == "Goblin 3 x"
    assert strip_markup('["pebble", "key"]') == '["pebble", "key"]'
    assert strip_markup("[url]x[/url]") == "[url]x[/url]"
    assert strip_markup(None) is None
    assert strip_markup("[Color] in check: no") == "[Color] in check: no"


def test_markup_kept_in_view_but_stripped_from_plain_fields():
    response = """<response>
### Player View
The [color=red]Goblin[/color] hits you. [b]12/15 health[/b].

### Optional Object Updates
{"Goblin": {"state": "[b]angry[/b], 4 health", "sprite_description": "[color=green]green goblin[/color]"}}

### Grid Delta
{}

### Ending Status
{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "next", "PersistencyKeys": ["PlayerBody"], "MessageToNewLevel": "Player is [b]PlayerBody[/b]."}
</response>"""
    parser = ResponseParser()
    sections = parser.parse_response_sections(response)
    level = {"objects": {"Goblin": {"z_index": 5, "state": "calm", "sprite_description": "goblin"}}, "grid": []}
    out = parser.process_response_data(level, sections)
    assert "[color=red]Goblin[/color]" in out["player_view"]
    assert out["current_objects"]["Goblin"]["state"] == "angry, 4 health"
    assert out["current_objects"]["Goblin"]["sprite_description"] == "green goblin"
    assert out["current_states"]["Goblin"] == "angry, 4 health"
    assert out["message_to_new_level"] == "Player is PlayerBody."
