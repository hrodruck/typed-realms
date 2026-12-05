"""Disk logs for turns and compile-time checks, and the auth on those reads."""

from __future__ import annotations

import pytest

from core.prompt_as_code.log import (
    compile_log_path,
    log_compile,
    log_turn,
    read_jsonl,
    read_prompt,
    session_log_path,
)


def test_turn_log_dedups_the_prompt_and_can_be_read_back(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    log_turn(
        session_id="sess-1",
        level="03_chess",
        command="e2 to e4",
        prompt="FULL PROMPT",
        response="<response>ok</response>",
        parsed={"player_view": "You move."},
        state_diff={"objects": ["WhitePawn1"], "grid_changed": True},
        errors=[],
        latency_ms=12.5,
        usage={"input_tokens": 10, "output_tokens": 4},
        model="celeris-1-magnus",
        provider="celeris",
        params={"chain": False},
        kind="turn",
    )
    log_turn(
        session_id="sess-1",
        level="03_chess",
        command="e2 to e4",
        prompt="FULL PROMPT",
        response="again",
        kind="turn",
    )
    rows = read_jsonl(session_log_path("sess-1"))
    assert len(rows) == 2
    assert rows[0]["command"] == "e2 to e4"
    assert rows[0]["level"] == "03_chess"
    assert rows[0]["usage"] == {"input_tokens": 10, "output_tokens": 4}
    assert rows[0]["state_diff"]["grid_changed"] is True
    assert read_prompt(rows[0]["prompt_sha256"]) == "FULL PROMPT"
    assert rows[0]["prompt_sha256"] == rows[1]["prompt_sha256"]
    assert len(list((tmp_path / "logs" / "prompts").glob("*.txt"))) == 1


def test_compile_log_records_a_skip_and_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("core.prompt_as_code.log._MAX_BYTES", 80)
    log_compile("llm_skip", reason="missing API key", env="CELERIS_API_KEY")
    log_compile("checker", session_id="sess-1", level="03_chess", findings=[])
    path = compile_log_path()
    assert path.with_name(path.name + ".1").is_file() or path.is_file()
    kept = read_jsonl(path)
    backup = path.with_name(path.name + ".1")
    if backup.is_file():
        kept = read_jsonl(backup) + kept
    events = [row["event"] for row in kept]
    assert "llm_skip" in events
    assert "checker" in events


@pytest.mark.asyncio
async def test_logs_and_rule_findings_reject_unauthenticated(monkeypatch, tmp_path):
    from httpx import ASGITransport, AsyncClient

    import core.main as main_module

    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    transport = ASGITransport(app=main_module.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/sessions/abc/logs")).status_code == 401
        assert (await client.get("/sessions/abc/level/rule-findings")).status_code == 401
        assert (await client.get("/prompt-as-code/compile-logs")).status_code == 401

    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", "secret")
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/sessions/abc/logs")).status_code == 401
        assert (await client.get(
            "/sessions/abc/logs", headers={"X-Game-Token": "wrong"}
        )).status_code == 401
        log_compile("checker", session_id="abc", level="03_chess", findings=[])
        ok = await client.get(
            "/prompt-as-code/compile-logs", headers={"X-Game-Token": "secret"}
        )
        assert ok.status_code == 200
        assert any(row.get("event") == "checker" for row in ok.json()["records"])
        session = await client.get("/sessions/abc/logs", headers={"X-Game-Token": "secret"})
        assert session.status_code == 200
        assert session.json()["records"] == []
