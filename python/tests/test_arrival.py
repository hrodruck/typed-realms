"""Arrival call after a room transition: departure saved as-is, arrival placed by the model."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.engine import TurnOrchestrator
from core.engine.orchestrator import LEVEL_INTRO_RULE
from core.engine.tick_chain import ROLE_DEFAULTS, TickRouter, create_arrival_client
from core.main import app


class _Scripted:
    def __init__(self, replies: list[str], model: str = "arrival-model"):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.default_model = model

    async def generate(self, prompt: str, model: Any = None) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0)

    async def close(self):
        pass


def _turn(view: str, delta: str = "{}", ending: str = "", next_actions: str | None = None) -> str:
    na = f"### Next Actions\n{next_actions}\n\n" if next_actions is not None else ""
    ending = ending or '{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "", "PersistencyKeys": [], "MessageToNewLevel": ""}'
    return (f"<response>\n### Player View\n{view}\n\n{na}### Optional Object Updates\n{{}}\n\n"
            f"### Grid Delta\n{delta}\n\n### Ending Status\n{ending}\n</response>")


LEAVE_EAST = '{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "one_tool_east", "PersistencyKeys": ["PlayerBody", "Inventory"], "MessageToNewLevel": "PlayerBody left the cell through the iron door."}'


def _player_cells(grid) -> list[tuple[int, int]]:
    return [(y, x) for y, row in enumerate(grid) for x, c in enumerate(row)
            if "PlayerBody" in [p.strip() for p in c.split(";")]]


@pytest.fixture
def orch(session, level_repo):
    return TurnOrchestrator(session)


async def _start_in_cell(orch):
    await orch.start_run(use_mock=True, starting_level="00_one_tool")
    return _player_cells(orch.session.current_grid)[0]


@pytest.mark.asyncio
async def test_departure_saved_as_is_and_arrival_places_player(orch):
    y, x = await _start_in_cell(orch)
    # The model removes the player from the departing room: saved exactly like that.
    leave = _turn("You push through the iron door.", f'{{"{y},{x}": "Floor"}}', LEAVE_EAST)
    orch.llm_client = _Scripted([leave])
    arrival = _Scripted([_turn("You step into a cold room; something rattles.",
                               '{"9,9": "Floor;PlayerBody"}')])
    orch.arrival_client = arrival

    result = await orch.process_command("go through the iron door")

    saved = orch.session._saved_room_states["00_one_tool"]
    assert saved["grid"][y][x] == "Floor" and not _player_cells(saved["grid"])
    assert orch.session.current_level_name == "one_tool_east"
    assert (9, 9) in _player_cells(orch.session.current_grid)
    prompt = arrival.prompts[0]
    assert "PlayerBody left the cell through the iron door." in prompt
    assert "Carried over (PersistencyKeys): PlayerBody, Inventory." in prompt
    intro = orch.session.get_level_initial_message("one_tool_east")
    assert intro and intro in prompt and "their first visit" in prompt
    # The adapted arrival text replaces the old appended opening text.
    assert result["player_view"] == (f"You push through the iron door.\n\n{LEVEL_INTRO_RULE}\n\n"
                                     "You step into a cold room; something rattles.")
    assert intro not in result["player_view"]
    assert result["arrival"]["ok"] and result["arrival"]["attempts"] == 1
    assert result["arrival"]["model"] == "arrival-model"


@pytest.mark.asyncio
async def test_arrival_retries_once_then_leaves_player_unplaced(orch):
    y, x = await _start_in_cell(orch)
    leave = _turn("You leave.", f'{{"{y},{x}": "Floor"}}', LEAVE_EAST)
    back = _turn("You go back.", "{}", LEAVE_EAST.replace("one_tool_east", "00_one_tool"))
    # Leave the cell (player removed there), arrive east fine, then come back to the cell.
    orch.llm_client = _Scripted([leave, back])
    orch.arrival_client = _Scripted([_turn("East.")])
    await orch.process_command("leave")
    bad = _Scripted(["no sections here", _turn("Back in the cell.")])  # unreadable, then unplaced
    orch.arrival_client = bad

    result = await orch.process_command("go back")

    assert orch.session.current_level_name == "00_one_tool"
    assert len(bad.prompts) == 2 and "could not be read" in bad.prompts[1]
    assert "a return visit" in bad.prompts[0]
    assert not _player_cells(orch.session.current_grid)  # loaded as-is, the next command fixes it
    arrival = result["arrival"]
    assert not arrival["ok"] and arrival["attempts"] == 2 and "PlayerBody off the Grid" in arrival["error"]
    assert result["player_view"] == "You go back."  # nothing appended after a failed arrival


@pytest.mark.asyncio
async def test_mock_arrival_and_next_actions_survive(orch):
    y, x = await _start_in_cell(orch)
    leave = _turn("You leave.", "{}", LEAVE_EAST, next_actions="then search the room")
    orch._get_mock_turn_response = lambda _cmd: leave
    result = await orch.process_command("leave, then search the room", use_mock=True, chain=True)
    assert result["next_actions"] == "then search the room"
    assert orch.session.current_level_name == "one_tool_east"
    assert result["arrival"]["ok"] and result["arrival"]["model"] == "mock"


def test_arrival_role_defaults_and_env(monkeypatch):
    assert ROLE_DEFAULTS["ARRIVAL"] == {"PROVIDER": "celeris", "MODEL": "celeris-1-magnus",
                                        "THINKING": "on", "REASONING_EFFORT": "low", "PROVIDERS": ""}
    for k in ("PROVIDER", "MODEL", "THINKING", "REASONING_EFFORT", "PROVIDERS"):
        monkeypatch.delenv(f"TICK_ARRIVAL_{k}", raising=False)
    monkeypatch.setenv("CELERIS_API_KEY", "k")
    client = create_arrival_client()
    assert client.default_model == "celeris-1-magnus" and client.thinking is True
    assert client.reasoning_effort == "low"
    monkeypatch.setenv("TICK_ARRIVAL_THINKING", "off")
    assert create_arrival_client().thinking is False


@pytest.mark.asyncio
async def test_api_transition_logs_arrival_and_skips_speculation(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "on")
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    leave = _turn("You step through.", "{}", LEAVE_EAST.replace("one_tool_east", "treasure_dungeon_level_2"),
                  next_actions="then cross the room")
    router = _Scripted([leave], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))
    arrival = _Scripted([_turn("You arrive in the atrium.")], "magnus-arrival")
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "go"})).json()
        assert s1["pending_actions"] == "then cross the room"
        assert s1["narrative"].endswith("You arrive in the atrium.")
        assert sid not in main_module._speculations  # no speculative tick after a transition

        log = (await client.get(f"/sessions/{sid}/debug/llm-turns")).json()["turns"]
        assert [t["kind"] for t in log[-2:]] == ["turn", "arrival"]
        assert log[-1]["model"] == "magnus-arrival" and log[-1]["latency_ms"] is not None
        assert "You arrive in the atrium." in log[-1]["response_body"]
