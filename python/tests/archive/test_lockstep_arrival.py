import asyncio
import json
import time
from pathlib import Path

from core.engine.lockstep import runner as runner_module
from core.engine.lockstep.model_call import CallTelemetry, parse_room_plan
from core.engine.lockstep.runner import LockstepSessionRunner
from core.levels.repository import LevelRepository

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def test_runner_wakes_destination_for_off_grid_arrival_and_model_places_player(monkeypatch):
    calls = []

    async def fake_call(**kwargs):
        data = json.loads(kwargs["prompt"].split("## Current Call", 1)[1])
        calls.append(data)
        at = kwargs["takeover_at"]
        events = []
        for item in data["inbox"]:
            if item.get("kind") == "command":
                events.append({"at": at, "kind": "change_room", "actor": item["actor"],
                               "to_room": "lockstep_medusa", "note": "through the door"})
            elif item.get("name") == "actor_arrived":
                events.extend([
                    {"at": at, "kind": "narrate", "salience": "normal",
                     "visible_to": [item["actor"]], "text": "You enter the hall."},
                    {"at": at, "kind": "place", "object": item["actor"], "tile": tile},
                ])
        reply = {"movements": [], "events": events,
                 "done_commands": [c["id"] for c in data["open_commands"]],
                 "next_judgment": "never"}
        raw = json.dumps(reply)
        return parse_room_plan(raw, at), CallTelemetry(
            model="test", latency_s=0.0, call_type="main", raw_reply=raw
        )

    monkeypatch.setattr(runner_module, "run_lockstep_model_call", fake_call)

    entry = {"members": [{"member_id": "m1", "name": "Player 1", "body": "PlayerBody",
                          "inventory": "Inventory"}]}
    runner = LockstepSessionRunner(session_id="s-arrival", entry=entry, start_level="13_lockstep",
                                   repo=LevelRepository(LEVELS_DIR), use_mock=True)
    dest = runner.world._load_room("lockstep_medusa")
    tile = next([r, c] for r in reversed(range(dest.board.rows))
                for c in range(dest.board.cols)
                if dest.board.is_walkable(r, c, "PlayerBody", dest.mark_object_keys))

    # Fast clocks keep the test short while exercising the real runner loop.
    for room in runner.world.rooms.values():
        room.clock.current_cutoff_s = 0.2

    runner._record_debug = lambda **kwargs: None

    async def scenario():
        async def until(predicate, timeout=5.0):
            deadline = time.monotonic() + timeout
            while not predicate():
                if time.monotonic() > deadline:
                    raise AssertionError(f"Timed out; calls: {[c['room'] for c in calls]}")
                await asyncio.sleep(0.02)

        assert not dest.has_players()
        assert dest.clock.is_dormant
        runner.start()
        try:
            await asyncio.sleep(0.15)
            assert not any(c["room"] == "lockstep_medusa" for c in calls)

            runner.enqueue_player_command("go through the door", "PlayerBody")
            await until(lambda: runner.world.room_of("PlayerBody") is dest)
            if dest.board.find_actor("PlayerBody") is None:
                state = runner.build_render_state_for(entry["members"][0])
                assert state.level_name == "lockstep_medusa"
                assert "PlayerBody" in state.objects
                assert dest.has_players()

            await until(lambda: dest.board.find_actor("PlayerBody") is not None)
            assert dest.board.find_actor("PlayerBody") == tuple(tile)
            arrival_calls = [c for c in calls if c["room"] == "lockstep_medusa"]
            assert len(arrival_calls) == 1
            first = arrival_calls[0]
            assert any(i.get("name") == "actor_arrived" for i in first["inbox"])
            assert "at" not in first["projected_state_at_takeover"]["objects"]["PlayerBody"]
            state = runner.build_render_state_for(entry["members"][0])
            assert state.narrative == "You enter the hall."
            assert "PlayerBody" in state.grid[tile[0]][tile[1]].split(";")
            assert not dest.pending_arrivals

            # Leaving the room again leaves it inactive.
            assert runner.world.change_room("PlayerBody", "13_lockstep")
            assert not dest.has_players()
        finally:
            await runner.stop()

    asyncio.run(scenario())
