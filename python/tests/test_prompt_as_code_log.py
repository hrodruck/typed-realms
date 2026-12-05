"""Compile-time files and the applied-turn sidecar next to llm_logs."""

from __future__ import annotations

import json

import pytest

from core.logging.llm_interactions import log_turn_outcome
from core.prompt_as_code.log import (
    compile_log_path,
    findings_path,
    log_compile,
    read_jsonl,
    write_findings,
)


def test_checker_findings_are_a_file_and_a_jsonl_event(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    findings = [{"severity": "warning", "where": "Removal", "message": "Dead concept."}]
    write_findings("03_chess", findings, analysis=False)
    log_compile("checker", session_id="sess-1", level="03_chess", findings=findings)
    saved = json.loads(findings_path("03_chess").read_text(encoding="utf-8"))
    assert saved["level"] == "03_chess"
    assert saved["findings"] == findings
    rows = read_jsonl(compile_log_path())
    assert rows[-1]["event"] == "checker"
    assert rows[-1]["findings"] == findings


def test_analysis_findings_file_is_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    write_findings("03_chess", [{"rule": "Pawn", "severity": "warning"}], analysis=True)
    path = findings_path("03_chess", analysis=True)
    assert path.name == "03_chess_analysis.json"
    assert json.loads(path.read_text(encoding="utf-8"))["findings"][0]["rule"] == "Pawn"


def test_applied_turn_is_written_beside_the_llm_log(tmp_path, monkeypatch):
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)
    log_turn_outcome(
        "sess-1",
        turn=1,
        command="e2 to e4",
        level="03_chess",
        parsed={"player_view": "You move the pawn."},
        state_diff={"objects": ["WhitePawn1"], "grid_changed": True},
        errors=[],
        latency_ms=12.5,
    )
    transcript = (tmp_path / "sess-1" / "interactions.log").read_text(encoding="utf-8")
    assert "APPLIED" in transcript
    assert "e2 to e4" in transcript
    applied = list((tmp_path / "sess-1" / "turns").glob("*_applied.txt"))
    assert len(applied) == 1
    body = json.loads(applied[0].read_text(encoding="utf-8"))
    assert body["level"] == "03_chess"
    assert body["state_diff"]["grid_changed"] is True
    assert body["parsed"]["player_view"] == "You move the pawn."


def test_compile_log_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("core.prompt_as_code.log._MAX_BYTES", 80)
    log_compile("llm_skip", reason="missing API key", env="CELERIS_API_KEY")
    log_compile("checker", session_id="sess-1", level="03_chess", findings=[])
    path = compile_log_path()
    kept = read_jsonl(path)
    backup = path.with_name(path.name + ".1")
    if backup.is_file():
        kept = read_jsonl(backup) + kept
    assert "llm_skip" in [row["event"] for row in kept]
    assert "checker" in [row["event"] for row in kept]


@pytest.mark.asyncio
async def test_rule_findings_and_log_routes_are_gone():
    from httpx import ASGITransport, AsyncClient

    import core.main as main_module

    transport = ASGITransport(app=main_module.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/sessions/abc/level/rule-findings")).status_code == 404
        assert (await client.get("/sessions/abc/logs")).status_code == 404
        assert (await client.get("/prompt-as-code/compile-logs")).status_code == 404
