"""bench_models with fake clients only (no network)."""

from __future__ import annotations

import csv
import json
import os

import pytest

from core.engine import TurnOrchestrator
from core.headless import bench_models as bm
from core.llm.usage import LLMResult, LLMUsage


class _UsageFake:
    def __init__(self):
        self.mock = TurnOrchestrator.__new__(TurnOrchestrator)
        self.calls = 0
        self.model_env = os.environ.get("CELERIS_MODEL")

    async def generate_with_usage(self, prompt, model=None):
        self.calls += 1
        text = self.mock._get_mock_initial_response() if self.calls == 1 else self.mock._get_mock_turn_response("look")
        return LLMResult(text=text, usage=LLMUsage(model="fake", input_tokens=100, output_tokens=7))

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_run_config_records_turns_usage_and_env(monkeypatch):
    monkeypatch.setenv("CELERIS_MODEL", "from-dotenv")
    made = []

    def factory():
        made.append(_UsageFake())
        return made[-1]

    rows = await bm.run_config(
        "celeris-1", bm.DEFAULT_CONFIGS["celeris-1"], bm.DEFAULT_LEVEL, ["look", "look again"],
        client_factory=factory,
    )
    assert made[0].model_env == "celeris-1"  # override applied while the client was built
    assert os.environ["CELERIS_MODEL"] == "from-dotenv"  # and restored afterwards
    assert [r["turn"] for r in rows] == [0, 1, 2]
    assert all(not r["error"] and r["output_tokens"] == 7 for r in rows)
    assert all(r["narration_chars"] > 0 and r["wall_ms"] >= 0 for r in rows)


@pytest.mark.asyncio
async def test_dry_run_main_writes_csv_and_summary(tmp_path, capsys):
    cmds = tmp_path / "cmds.txt"
    cmds.write_text("# comment\nlook\n\nlook again\n", encoding="utf-8")
    out = tmp_path / "bench"
    code = await bm.main(["--dry-run", "--configs", "magnus-low,muse-ember", "--commands", str(cmds),
                          "--out-dir", str(out)])
    assert code == 0
    rows = list(csv.DictReader((out / "turns.csv").open(encoding="utf-8")))
    assert {r["config"] for r in rows} == {"magnus-low", "muse-ember"}
    assert len(rows) == 6
    assert all(r["level"] for r in rows)
    log = [json.loads(line) for line in (out / "logs" / "magnus-low-run1.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["command"] for r in log] == ["(start)", "look", "look again"]
    assert log[1]["narration"] and log[1]["simulator_response"] and "state_diff" in log[1]
    assert "median_s" in (out / "summary.txt").read_text(encoding="utf-8")
    printed = capsys.readouterr().out
    assert "median_s" in printed and "p90_s" in printed


def test_state_diff_reports_object_and_cell_changes():
    before = {"level": "a", "objects": {"Door": {"state": "locked", "z_index": 1}, "Key": {"state": "x"}},
              "grid": [["Floor", "Floor;Key"]]}
    after = {"level": "a", "objects": {"Door": {"state": "open", "z_index": 1}, "Rope": {"state": "new"}},
             "grid": [["Floor", "Floor"]]}
    d = bm.state_diff(before, after)
    assert d["objects"]["Door"] == {"state": ["locked", "open"]}
    assert d["objects"]["Key"] == {"removed": True}
    assert d["objects"]["Rope"] == {"added": {"state": "new"}}
    assert d["grid"] == [{"row": 0, "col": 1, "before": "Floor;Key", "after": "Floor"}]
    moved = bm.state_diff(before, {**after, "level": "b"})
    assert moved["level_changed"] and moved["grid"] == []


def test_default_commands_file_targets_one_tool():
    cmds = bm.load_commands(bm.DEFAULT_COMMANDS_FILE)
    assert bm.DEFAULT_LEVEL == "00_prompt_warrior"
    assert 10 <= len(cmds) <= 16 and "summon a hammer" in cmds
    assert "look at the Medusa" not in cmds and any("go through it to the north" in c for c in cmds)


def test_summary_stats():
    rows = [{"config": "a", "error": "", "wall_ms": ms, "narration_chars": 10, "output_tokens": ""}
            for ms in (1000, 2000, 3000, 4000, 10000)]
    (s,) = bm.summarize(rows)
    assert s["median_s"] == 3.0 and s["mean_s"] == 4.0 and s["p90_s"] == 10.0


def test_unknown_config_is_rejected():
    with pytest.raises(SystemExit):
        bm.load_configs("nope", None)
