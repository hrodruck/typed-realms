"""Arrival call after a room transition: departure saved as-is, arrival placed by the model."""

from __future__ import annotations

from typing import Any

import httpx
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


def _full_turn(view: str, grid: list) -> str:
    """An arrival reply: an empty Grid Delta plus the whole Grid."""
    import json as _json
    return _turn(view).replace("</response>", f"\n### Full Grid\n{_json.dumps(grid)}\n</response>")


class _ArrivalEcho(_Scripted):
    """Answers every arrival with the Grid it was shown, minus stray players, plus one PlayerBody at 0,0."""

    def __init__(self, view: str, model: str = "arrival-model", session: Any = None):
        super().__init__([], model)
        self.view, self.session = view, session  # session: a callable returning the GameSession

    async def generate(self, prompt: str, model: Any = None) -> str:
        self.prompts.append(prompt)
        grid = [[";".join(p for p in c.split(";") if p.strip() != "PlayerBody") for c in row] for row in self.session().current_grid]
        grid[0][0] = f"{grid[0][0]};PlayerBody"
        return _full_turn(self.view, grid)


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
    arrival = _ArrivalEcho("You step into a cold room; something rattles.", session=lambda: orch.session)
    orch.arrival_client = arrival

    result = await orch.process_command("go through the iron door")

    saved = orch.session._saved_room_states["00_one_tool"]
    assert saved["grid"][y][x] == "Floor" and not _player_cells(saved["grid"])
    assert orch.session.current_level_name == "one_tool_east"
    assert _player_cells(orch.session.current_grid) == [(0, 0)]
    prompt = arrival.prompts[0]
    assert "PlayerBody left the cell through the iron door." in prompt
    assert "Carried over (PersistencyKeys): PlayerBody, Inventory." in prompt
    assert "The player came from '00_one_tool'." in prompt
    assert "Place the player at the exit that leads back to '00_one_tool'." in prompt
    assert "### Reaction Window" in prompt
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
    orch.arrival_client = _ArrivalEcho("East.", session=lambda: orch.session)
    await orch.process_command("leave")
    bad = _Scripted(["no sections here", _turn("Back in the cell.")])  # unreadable, then no Full Grid
    orch.arrival_client = bad

    result = await orch.process_command("go back")

    assert orch.session.current_level_name == "00_one_tool"
    assert len(bad.prompts) == 2 and "could not be read" in bad.prompts[1]
    assert "a return visit" in bad.prompts[0]
    assert not _player_cells(orch.session.current_grid)  # loaded as-is, the next command fixes it
    arrival = result["arrival"]
    assert not arrival["ok"] and arrival["attempts"] == 2 and "Full Grid" in arrival["error"]
    assert result["player_view"] == "You go back."  # nothing appended after a failed arrival


@pytest.mark.asyncio
async def test_arrival_full_grid_replaces_room_and_two_players_are_retried(orch):
    y, x = await _start_in_cell(orch)
    orch.llm_client = _Scripted([_turn("You leave.", f'{{"{y},{x}": "Floor"}}', LEAVE_EAST)])
    east = orch.session._resolve_level_template("one_tool_east")["Grid"]
    clean = [[";".join(p for p in c.split(";") if p != "PlayerBody") for c in row] for row in east]
    two = [list(r) for r in clean]; two[0][0] += ";PlayerBody"; two[1][1] += ";PlayerBody"
    one = [list(r) for r in clean]; one[2][3] += ";PlayerBody"
    arrival = _Scripted([_full_turn("x", two), _full_turn("You arrive.", one)])
    orch.arrival_client = arrival

    result = await orch.process_command("leave")

    assert result["arrival"]["ok"] and result["arrival"]["attempts"] == 2
    assert "exactly once" in arrival.prompts[1] and "### Full Grid" in arrival.prompts[0]
    assert "leave ### Grid Delta as {}" in arrival.prompts[0]
    assert _player_cells(orch.session.current_grid) == [(2, 3)]


def test_full_grid_problem_checks_size_names_and_player():
    from core.engine.orchestrator import full_grid_problem
    objs = {"PlayerBody": {}, "Floor": {}}
    ok = [["Floor", "Floor;PlayerBody"], ["Floor", "Floor"]]
    assert full_grid_problem(ok, objs, 2, 2) == ""
    assert "exactly 2 rows of 2" in full_grid_problem(ok[:1], objs, 2, 2)
    assert "exactly 2 rows of 2" in full_grid_problem([["Floor"], ["Floor"]], objs, 2, 2)
    assert "unknown objects: Ghost" in full_grid_problem([["Floor;Ghost", "Floor;PlayerBody"], ["Floor", "Floor"]], objs, 2, 2)
    assert "0 times" in full_grid_problem([["Floor", "Floor"], ["Floor", "Floor"]], objs, 2, 2)
    assert "2 times" in full_grid_problem([["Floor;PlayerBody", "Floor;PlayerBody"], ["Floor", "Floor"]], objs, 2, 2)
    assert "no usable" in full_grid_problem([], objs, 2, 2)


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
    arrival = _ArrivalEcho("You arrive in the atrium.", "magnus-arrival", lambda: list(main_module._sessions.values())[-1]["orchestrator"].session)
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "go"})).json()
        assert s1["pending_actions"] == "then cross the room"
        assert s1["narrative"].endswith("You arrive in the atrium.")
        assert sid not in main_module._speculations  # no speculative tick after a transition


@pytest.mark.asyncio
async def test_real_run_start_is_a_first_visit_arrival(orch, monkeypatch):
    monkeypatch.delenv("TURN_REASONING_SECTION", raising=False)
    """A real-model start uses the arrival prompt: Full Grid, validation + retry, one Player View."""
    orch.llm_client = None
    tmpl = orch.session._resolve_level_template("00_one_tool")
    clean = [[";".join(p for p in c.split(";") if p != "PlayerBody") for c in row] for row in tmpl["Grid"]]
    two = [list(r) for r in clean]; two[0][0] += ";PlayerBody"; two[1][1] += ";PlayerBody"
    one = [list(r) for r in clean]; one[2][3] += ";PlayerBody"
    client = _Scripted([_full_turn("x", two), _full_turn("You wake in the cell.", one)])
    orch.llm_client = client

    result = await orch.start_run(starting_level="00_one_tool")

    assert len(client.prompts) == 2 and "their first visit" in client.prompts[0]
    assert "JSON-only level generator" not in client.prompts[0] and "### Full Grid" in client.prompts[0]
    assert "(none)" in client.prompts[0] and "exactly once" in client.prompts[1]
    assert "### Reasoning" in client.prompts[0] and "### Reaction Window" in client.prompts[0]
    assert "The player came from" not in client.prompts[0]
    assert _player_cells(orch.session.current_grid) == [(2, 3)]
    intro = orch.session.get_level_initial_message("00_one_tool")
    assert intro and result["player_view"] == "You wake in the cell." and intro not in result["player_view"]
    assert result["arrival"]["ok"] and result["arrival"]["attempts"] == 2
    assert orch.session.get_and_clear_initial_message() == ""


@pytest.mark.asyncio
async def test_real_run_start_falls_back_to_the_opening_text(orch):
    client = _Scripted(["unreadable", "still unreadable"])
    orch.llm_client = client
    result = await orch.start_run(starting_level="00_one_tool")
    intro = orch.session.get_level_initial_message("00_one_tool")
    assert not result["arrival"]["ok"] and result["player_view"] == intro


class _FailThenSucceed:
    def __init__(self, error: Exception, reply: str):
        self.error = error
        self.reply = reply
        self.calls = 0
        self.default_model = "arrival-model"

    async def generate(self, prompt: str, model: Any = None) -> str:
        self.calls += 1
        if self.calls == 1:
            raise self.error
        return self.reply

    async def close(self):
        pass


def _http_429(retry_after: str | None) -> httpx.HTTPStatusError:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    request = httpx.Request("POST", "https://example.invalid/chat")
    response = httpx.Response(429, headers=headers, request=request)
    return httpx.HTTPStatusError("rate limited", request=request, response=response)


@pytest.mark.asyncio
async def test_arrive_retry_respects_retry_after_on_429(orch, monkeypatch):
    sleeps: list[float] = []

    async def spy_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr("core.engine.orchestrator.asyncio.sleep", spy_sleep)
    monkeypatch.setattr("core.engine.orchestrator.random.uniform", lambda a, b: 0.0)
    tmpl = orch.session._resolve_level_template("00_one_tool")
    clean = [[";".join(p for p in c.split(";") if p != "PlayerBody") for c in row] for row in tmpl["Grid"]]
    one = [list(r) for r in clean]
    one[2][3] += ";PlayerBody"
    client = _FailThenSucceed(_http_429("1.5"), _full_turn("You wake in the cell.", one))
    orch.llm_client = client
    result = await orch.start_run(starting_level="00_one_tool")
    assert client.calls == 2
    assert result["arrival"]["ok"] and result["arrival"]["attempts"] == 2
    assert sleeps and sleeps[0] >= 1.5


@pytest.mark.asyncio
async def test_arrive_retry_backs_off_after_a_generic_error(orch, monkeypatch):
    sleeps: list[float] = []

    async def spy_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr("core.engine.orchestrator.asyncio.sleep", spy_sleep)
    monkeypatch.setattr("core.engine.orchestrator.random.uniform", lambda a, b: 0.0)
    tmpl = orch.session._resolve_level_template("00_one_tool")
    clean = [[";".join(p for p in c.split(";") if p != "PlayerBody") for c in row] for row in tmpl["Grid"]]
    one = [list(r) for r in clean]
    one[2][3] += ";PlayerBody"
    client = _FailThenSucceed(RuntimeError("boom"), _full_turn("You wake in the cell.", one))
    orch.llm_client = client
    result = await orch.start_run(starting_level="00_one_tool")
    assert client.calls == 2
    assert result["arrival"]["ok"]
    assert sleeps and sleeps[0] >= 0.8


def _with_sections(text: str, *, reasoning: str | None = None, window: str | None = None) -> str:
    if reasoning is not None:
        text = text.replace("<response>\n", f"<response>\n### Reasoning\n{reasoning}\n\n", 1)
    if window is not None:
        text = text.replace(
            "### Optional Object Updates",
            f"### Reaction Window\n{window}\n\n### Optional Object Updates",
            1,
        )
    return text


class _WindowArrival(_ArrivalEcho):
    """Arrival reply that also carries Reasoning and, when set, a Reaction Window."""

    def __init__(self, view: str, window: str | None, session: Any):
        super().__init__(view, session=session)
        self.window = window

    async def generate(self, prompt: str, model: Any = None) -> str:
        text = await super().generate(prompt, model)
        return _with_sections(text, reasoning="Placed at the exit that leads back.", window=self.window)


async def _play_transition(monkeypatch, arrival_window: str | None) -> tuple[dict, _WindowArrival]:
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.delenv("TICK_REACTION_MS", raising=False)
    monkeypatch.delenv("TURN_REASONING_SECTION", raising=False)
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    leave = _with_sections(
        _turn("You step through.", "{}", LEAVE_EAST, next_actions="then look"),
        window="30",
    )
    holder: dict[str, Any] = {}
    arrival = _WindowArrival(
        "You arrive by the way back.",
        arrival_window,
        lambda: main_module._sessions[holder["sid"]]["orchestrator"].session,
    )
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(_Scripted([leave], "r"), _Scripted([], "s")))
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        holder["sid"] = sid
        await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=00_one_tool")
        main_module._sessions[sid]["orchestrator"].llm_client = None
        state = (await client.post(f"/sessions/{sid}/command", json={"command": "go"})).json()
    return state, arrival


@pytest.mark.asyncio
async def test_transition_uses_the_arrival_reaction_window(monkeypatch):
    """The arrival tick's window replaces the departing tick's, then the usual cap applies."""
    state, arrival = await _play_transition(monkeypatch, "200")
    assert state["narrative"].endswith("You arrive by the way back.")
    assert state["pending_actions"] == "then look"
    # 200 seconds is past TICK_REACTION_MS, so the cap (120s) wins, not the departing 30s.
    assert state["reaction_window_ms"] == 120_000
    prompt = arrival.prompts[0]
    assert "The player came from '00_one_tool'." in prompt
    assert "Place the player at the exit that leads back to '00_one_tool'." in prompt
    assert "### Reasoning" in prompt and "### Reaction Window" in prompt


@pytest.mark.asyncio
async def test_transition_keeps_the_departing_window_when_arrival_leaves_it_empty(monkeypatch):
    state, arrival = await _play_transition(monkeypatch, None)
    assert state["narrative"].endswith("You arrive by the way back.")
    assert state["reaction_window_ms"] == 30_000
    assert "### Reaction Window" in arrival.prompts[0]
