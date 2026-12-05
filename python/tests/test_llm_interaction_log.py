"""Persistent LLM logs record per-call timings already measured for the debug log."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from core.engine.tick_chain import TickRouter, ROUTE_ESCALATED
from core.llm import OpenRouterClient
from core.llm.usage import LLMUsage, cost_usd, estimate_usage, format_cost_usd
from core.logging.llm_interactions import log_llm_interaction


class _Scripted:
    def __init__(self, replies: list[str], model: str, usage: LLMUsage | None = None):
        self.replies = list(replies)
        self.default_model = model
        self.last_usage = usage

    async def generate(self, prompt: str, model=None) -> str:
        return self.replies.pop(0)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _meta_map(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if ": " in line:
            key, val = line.split(": ", 1)
            out[key] = val
    return out


@pytest.mark.asyncio
async def test_llm_log_writes_call_timings_and_tick_fields(tmp_path, monkeypatch):
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)

    router_usage = LLMUsage("muse", 100, 4, 0, False)
    solver_usage = LLMUsage("magnus", 90, 20, 8, False)
    router = _Scripted(["True"], "muse", router_usage)
    solver = _Scripted(["<response>\n### Player View\nDone.\n</response>"], "magnus", solver_usage)
    tick = await TickRouter(router, solver).resolve("prompt", "prompt+R")
    assert tick.route == ROUTE_ESCALATED
    assert tick.router_ms > 0 and tick.solver_ms > 0
    assert tick.calls[0]["started_at"] and tick.calls[0]["latency_ms"] == tick.router_ms
    assert tick.calls[1]["started_at"] and tick.calls[1]["latency_ms"] == tick.solver_ms

    sid = "timing-test"
    tick_ms = round(tick.router_ms + tick.solver_ms, 2)
    for call in tick.calls:
        label = "leave south" if call["role"] == "solver" else "leave south [router]"
        log_llm_interaction(
            sid, turn=4, prompt=call["prompt"], response=call["response"],
            command=label, model=call["model"], kind="tick",
            started_at=call["started_at"], latency_ms=round(call["latency_ms"], 2),
            role=call["role"], escalated=True,
            router_ms=round(tick.router_ms, 2), solver_ms=round(tick.solver_ms, 2),
            tick_latency_ms=tick_ms, usage=call["usage"],
        )

    router_meta = _meta_map(_read(next((tmp_path / sid / "turns").glob("*router_meta.txt"))))
    assert router_meta["kind"] == "tick"
    assert router_meta["role"] == "router"
    assert router_meta["escalated"] == "true"
    assert router_meta["latency_ms"] == f"{tick.router_ms:.2f}"
    assert router_meta["router_ms"] == f"{tick.router_ms:.2f}"
    assert router_meta["solver_ms"] == f"{tick.solver_ms:.2f}"
    assert router_meta["tick_latency_ms"] == f"{tick_ms:.2f}"
    assert "T" in router_meta["started_at"]
    assert router_meta["input_tokens"] == "100"
    assert router_meta["output_tokens"] == "4"
    assert router_meta["usage_estimated"] == "false"

    solver_metas = list((tmp_path / sid / "turns").glob("*_meta.txt"))
    solver_meta = _meta_map(_read(next(p for p in solver_metas if "router" not in p.name)))
    assert solver_meta["role"] == "solver"
    assert solver_meta["latency_ms"] == f"{tick.solver_ms:.2f}"
    assert solver_meta["input_tokens"] == "90"
    assert solver_meta["reasoning_tokens"] == "8"

    log_llm_interaction(
        sid, turn=0, prompt="start prompt", response="start reply",
        command="(start)", model="celeris-1-magnus", kind="start",
        started_at="2026-12-02T10:44:17.000+00:00", latency_ms=2751.95,
        usage=LLMUsage("celeris-1-magnus", 50, 12, 3, False),
    )
    start_meta = _meta_map(_read(next((tmp_path / sid / "turns").glob("000_*_meta.txt"))))
    assert start_meta["kind"] == "start"
    assert start_meta["started_at"] == "2026-12-02T10:44:17.000+00:00"
    assert start_meta["latency_ms"] == "2751.95"
    assert "escalated" not in start_meta
    assert "solver_ms" not in start_meta
    assert start_meta["input_tokens"] == "50"
    assert start_meta["cost_usd"] == format_cost_usd(cost_usd(LLMUsage("celeris-1-magnus", 50, 12, 3, False)))
    assert start_meta["reasoning_tokens"] == "3"
    # router/solver models in this test are not in the price table
    assert router_meta["cost_usd"] == "null"
    assert router_meta["cached_tokens"] == "0"

    transcript = _read(tmp_path / sid / "interactions.log")
    assert "kind: tick" in transcript and "tick_latency_ms: " in transcript
    assert "kind: start" in transcript and "latency_ms: 2751.95" in transcript
    assert "session_totals:" in transcript
    totals = _meta_map(_read(tmp_path / sid / "usage_totals.txt"))
    assert totals["calls"] == "3"
    assert totals["calls_with_usage"] == "3"
    assert totals["input_tokens"] == "240"  # 100 + 90 + 50
    assert totals["output_tokens"] == "36"  # 4 + 20 + 12
    assert totals["reasoning_tokens"] == "11"  # 0 + 8 + 3


def test_fal_image_charge_lands_in_the_session_totals(tmp_path, monkeypatch):
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)
    from core.logging.llm_interactions import record_paid_call

    record_paid_call(
        source="sprite_fal",
        model="fal-ai/flux-2",
        provider="fal",
        session_id="play-1",
        cost_usd=0.012,
        cost_status="priced",
        images=1,
        note="per successful image; FAL did not report failed attempts as billed",
    )
    record_paid_call(
        source="sprite_fal",
        model="fal-ai/flux-2",
        provider="fal",
        session_id="play-1",
        cost_usd=0.0,
        cost_status="not_billed",
        images=0,
        error="HTTP 500",
        note="no image returned; FAL did not report this attempt as billed",
    )
    totals = _meta_map(_read(tmp_path / "play-1" / "usage_totals.txt"))
    assert totals["images"] == "1"
    assert totals["cost_usd"] == "0.01200000"
    assert totals["calls"] == "1"
    ledger = (tmp_path / "costs.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(ledger) == 2
    import json
    priced = json.loads(ledger[0])
    skipped = json.loads(ledger[1])
    assert priced["cost_usd"] == 0.012
    assert priced["images"] == 1
    assert skipped["cost_status"] == "not_billed"
    assert skipped["cost_usd"] == 0.0


def test_llm_log_writes_null_tokens_when_usage_is_missing_or_estimated(tmp_path, monkeypatch):
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)
    sid = "null-usage"
    log_llm_interaction(
        sid, turn=1, prompt="p", response="r", command="look",
        model="celeris-1-magnus", kind="tick", provider="celeris",
    )
    missing = _meta_map(_read(next((tmp_path / sid / "turns").glob("*_meta.txt"))))
    assert missing["provider"] == "celeris"
    assert missing["input_tokens"] == "null"
    assert missing["output_tokens"] == "null"
    assert missing["reasoning_tokens"] == "null"
    assert missing["cached_tokens"] == "null"
    assert missing["cost_usd"] == "null"
    assert "usage_estimated" not in missing

    log_llm_interaction(
        sid, turn=2, prompt="p2", response="r2", command="look",
        model="celeris-1-magnus", kind="tick",
        usage=estimate_usage("celeris-1-magnus", "p2", "r2"),
    )
    estimated = _meta_map(_read(sorted((tmp_path / sid / "turns").glob("*_meta.txt"))[-1]))
    assert estimated["input_tokens"] == "null"
    assert estimated["cost_usd"] == "null"
    assert estimated["usage_estimated"] == "true"

    totals = _meta_map(_read(tmp_path / sid / "usage_totals.txt"))
    assert totals["calls"] == "2"
    assert totals["calls_with_usage"] == "0"
    assert totals["calls_missing_usage"] == "2"
    assert totals["input_tokens"] == "0"
    assert totals["cost_usd"] == "0.00000000"


def test_llm_log_records_cached_tokens_provider_and_cost(tmp_path, monkeypatch):
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)
    usage = LLMUsage("meta/muse-ember", 1000, 20, 5, False, 800)
    log_llm_interaction(
        "cache-test", turn=1, prompt="p", response="r", command="look [router]",
        model="meta/muse-ember", kind="tick", role="router", provider="openrouter",
        usage=usage,
    )
    meta = _meta_map(_read(next((tmp_path / "cache-test" / "turns").glob("*_meta.txt"))))
    assert meta["provider"] == "openrouter"
    assert meta["input_tokens"] == "1000"
    assert meta["output_tokens"] == "20"
    assert meta["reasoning_tokens"] == "5"
    assert meta["cached_tokens"] == "800"
    assert meta["cost_usd"] == format_cost_usd(cost_usd(usage))
    assert meta["usage_estimated"] == "false"
    transcript = _read(tmp_path / "cache-test" / "interactions.log")
    assert "cached_tokens: 800" in transcript
    assert "session_totals:" in transcript and "cached=800" in transcript


def _sse(chunks: list[str], usage: dict | None = None) -> bytes:
    import json
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


class _ScriptedReply:
    def __init__(self, replies: list[str], model: str):
        self.replies = list(replies)
        self.default_model = model
        self.provider = "celeris"
        self.last_usage = LLMUsage(model, 90, 20, 8, False)

    async def generate(self, prompt: str, model=None) -> str:
        return self.replies.pop(0)


@pytest.mark.asyncio
async def test_escalated_router_usage_is_logged(tmp_path, monkeypatch):
    """A cut router stream still logs its own provider usage, not null, in the router meta."""
    monkeypatch.setattr("core.headless.paths.LLM_LOGS_DIR", tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(
            ["True", " because later text is dropped"],
            {"prompt_tokens": 5915, "completion_tokens": 8,
             "completion_tokens_details": {"reasoning_tokens": 2}},
        ), headers={"content-type": "text/event-stream"})

    router = OpenRouterClient(
        api_key="k", api_url="https://example.invalid/v1",
        default_model="meta/muse-ember", reasoning_effort="minimal",
    )
    router._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    solver = _ScriptedReply(["<response>\n### Player View\nDone.\n</response>"], "celeris-1-magnus")
    tick = await TickRouter(router, solver).resolve("prompt", "prompt+R")
    assert tick.route == ROUTE_ESCALATED
    assert tick.router_usage.input_tokens == 5915
    assert tick.router_usage.estimated is False

    sid = "escalated-router-usage"
    for call in tick.calls:
        log_llm_interaction(
            sid, turn=4, prompt=call["prompt"], response=call["response"],
            command="leave south [router]" if call["role"] == "router" else "leave south",
            model=call["model"], kind="tick", started_at=call["started_at"],
            latency_ms=round(call["latency_ms"], 2), role=call["role"], escalated=True,
            router_ms=round(tick.router_ms, 2), solver_ms=round(tick.solver_ms, 2),
            tick_latency_ms=round(tick.router_ms + tick.solver_ms, 2),
            usage=call["usage"], provider=call.get("provider"),
        )

    router_meta = _meta_map(_read(next((tmp_path / sid / "turns").glob("*router_meta.txt"))))
    assert router_meta["role"] == "router"
    assert router_meta["escalated"] == "true"
    assert router_meta["provider"] == "openrouter"
    assert router_meta["input_tokens"] == "5915"
    assert router_meta["output_tokens"] == "8"
    assert router_meta["reasoning_tokens"] == "2"
    assert router_meta["usage_estimated"] == "false"
    assert router_meta["cost_usd"] != "null"
    totals = _meta_map(_read(tmp_path / sid / "usage_totals.txt"))
    assert totals["calls_with_usage"] == "2"
    assert totals["calls_missing_usage"] == "0"
    assert totals["input_tokens"] == "6005"  # 5915 + 90
    await router.close()
