"""Per-scene LLM and TickArrival configuration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.api.level_sync import level_record
from core.api.level_validation import LevelStructureError, validate_level_structure
from core.api.models import LevelApplyRequest
from core.engine import GameSession, TurnOrchestrator
from core.engine.tick_chain import create_arrival_client
from core.levels.patch import validate_level_dict
from core.llm.factory import SUPPORTED_LLM_PROVIDERS, create_llm_client
from core.llm.scene_config import (
    TICK_ARRIVAL_PROVIDERS,
    SceneLLMConfigError,
    canonical_scene_block,
    parse_scene_llm,
    parse_scene_tick_arrival,
    parse_scene_tick_speculate,
    runtime_scene_llm,
    runtime_scene_tick_arrival,
    runtime_scene_tick_speculate,
    serialize_scene_llm,
    serialize_scene_tick_arrival,
)
from core.engine.tick_chain import speculation_enabled

TEMPLATE = Path("levels") / "99_level_template.json"


def _level(**extra) -> dict:
    data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    data.update(extra)
    return data


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    for key in (
        "ANTHROPIC_API_KEY",
        "XAI_API_KEY",
        "MERCURY_API_KEY",
        "OPEN_ROUTER_API_KEY",
        "CELERIS_API_KEY",
        "CEREBRAS_API_KEY",
    ):
        monkeypatch.setenv(key, "test-key")
    monkeypatch.delenv("CELERIS_MODEL", raising=False)
    monkeypatch.delenv("CELERIS_API_URL", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)


def test_allowlists_match_factory_and_tick_chain():
    assert SUPPORTED_LLM_PROVIDERS == {
        "anthropic",
        "xai",
        "mercury",
        "openrouter",
        "celeris",
        "cerebras",
    }
    assert TICK_ARRIVAL_PROVIDERS == {"celeris", "openrouter", "cerebras"}


def test_omitted_blocks_are_none():
    assert parse_scene_llm({}) is None
    assert parse_scene_tick_arrival({}) is None
    assert parse_scene_tick_speculate({}) is None
    assert parse_scene_llm({"LLM": {}}) is None
    assert parse_scene_tick_arrival({"TickArrival": {}}) is None
    assert parse_scene_tick_speculate({"TickSpeculate": None}) is None


def test_parse_scene_llm_and_tick_arrival():
    llm = parse_scene_llm(
        {"LLM": {"provider": "Celeris", "model": "celeris-1-magnus", "reasoning_effort": "medium"}}
    )
    assert llm is not None
    assert llm.provider == "celeris"
    assert llm.model == "celeris-1-magnus"
    assert llm.reasoning_effort == "medium"

    arrival = parse_scene_tick_arrival(
        {
            "TickArrival": {
                "Provider": "openrouter",
                "Model": "meta/muse-ember",
                "ReasoningEffort": "low",
                "thinking": "off",
            }
        }
    )
    assert arrival is not None
    assert arrival.provider == "openrouter"
    assert arrival.model == "meta/muse-ember"
    assert arrival.thinking is False


def test_unsupported_providers_raise():
    with pytest.raises(SceneLLMConfigError, match="not supported"):
        parse_scene_llm({"LLM": {"provider": "openai"}})
    with pytest.raises(SceneLLMConfigError, match="not supported"):
        parse_scene_tick_arrival({"TickArrival": {"provider": "anthropic"}})


def test_canonical_scene_block_omits_empty_and_normalizes():
    assert canonical_scene_block("LLM", None) is None
    assert canonical_scene_block("LLM", {}) is None
    assert canonical_scene_block("TickArrival", "") is None
    llm = parse_scene_llm(
        {"LLM": {"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "medium"}}
    )
    assert serialize_scene_llm(llm) == {
        "provider": "cerebras",
        "model": "inkling-2-small",
        "reasoning_effort": "medium",
    }
    arrival = parse_scene_tick_arrival({"TickArrival": {"thinking": True}})
    assert serialize_scene_tick_arrival(arrival) == {"thinking": "on"}
    with pytest.raises(SceneLLMConfigError, match="must be an object"):
        canonical_scene_block("LLM", "cerebras")


def test_malformed_blocks_raise_and_runtime_falls_back():
    with pytest.raises(SceneLLMConfigError, match="must be an object"):
        parse_scene_llm({"LLM": "celeris"})
    assert runtime_scene_llm({"LLM": "celeris"}) is None
    assert runtime_scene_tick_arrival({"TickArrival": {"provider": "nope"}}) is None


def test_factory_model_and_effort_overrides():
    client = create_llm_client(
        provider="openrouter",
        model="meta/muse-ember",
        reasoning_effort="minimal",
    )
    assert client.__class__.__name__ == "OpenRouterClient"
    assert client.default_model == "meta/muse-ember"
    client = create_llm_client(
        provider="celeris", model="celeris-1-magnus", reasoning_effort="xhigh"
    )
    assert client.default_model == "celeris-1-magnus"
    assert client.reasoning_effort == "xhigh"
    # No overrides: historical env-only constructor.
    plain = create_llm_client(provider="anthropic")
    assert plain.__class__.__name__ == "AnthropicClient"


def test_arrival_client_overrides(monkeypatch):
    monkeypatch.delenv("TICK_ARRIVAL_PROVIDER", raising=False)
    monkeypatch.delenv("TICK_ARRIVAL_MODEL", raising=False)
    client = create_arrival_client(
        {
            "provider": "celeris",
            "model": "celeris-1-magnus",
            "reasoning_effort": "medium",
            "thinking": False,
        }
    )
    assert client.default_model == "celeris-1-magnus"
    assert client.reasoning_effort == "medium"
    assert client.thinking is False
    default = create_arrival_client()
    assert default.default_model == "celeris-1-magnus"
    assert default.thinking is True


def test_level_validation_rejects_bad_scene_llm():
    level = _level(LLM={"provider": "openai"})
    level["level_name"] = "scene_llm_bad"
    with pytest.raises(LevelStructureError, match="not supported"):
        validate_level_structure(LevelApplyRequest(**level), require_name=True)
    with pytest.raises(LevelStructureError, match="not supported"):
        validate_level_dict(level, require_name=True)


def test_level_validation_accepts_supported_scene_llm():
    level = _level(
        LLM={"provider": "celeris", "model": "celeris-1-magnus", "reasoning_effort": "low"},
        TickArrival={"provider": "cerebras", "thinking": "on"},
    )
    level["level_name"] = "scene_llm_ok"
    validate_level_structure(LevelApplyRequest(**level), require_name=True)
    record = level_record(LevelApplyRequest(**level), level["Behaviors"])
    assert record["LLM"]["provider"] == "celeris"
    assert record["TickArrival"]["provider"] == "cerebras"


def test_template_without_scene_llm_still_validates():
    level = _level()
    level["level_name"] = "template_check"
    validate_level_structure(LevelApplyRequest(**level), require_name=True)
    assert "LLM" not in level and "TickArrival" not in level
    assert "TickSpeculate" not in level


def test_parse_scene_tick_speculate():
    assert parse_scene_tick_speculate({"TickSpeculate": False}) is False
    assert parse_scene_tick_speculate({"TickSpeculate": True}) is True
    assert parse_scene_tick_speculate({"TickSpeculate": "off"}) is False
    assert parse_scene_tick_speculate({"TickSpeculate": "on"}) is True
    with pytest.raises(SceneLLMConfigError, match="true or false"):
        parse_scene_tick_speculate({"TickSpeculate": "maybe"})
    assert runtime_scene_tick_speculate({"TickSpeculate": "maybe"}) is None


def test_speculation_is_off_by_default(monkeypatch):
    monkeypatch.delenv("TICK_SPECULATE", raising=False)
    assert speculation_enabled() is False
    assert speculation_enabled({}) is False
    assert speculation_enabled({"TickSpeculate": None}) is False
    assert speculation_enabled({"TickSpeculate": True}) is True


def test_scene_tick_speculate_overrides_env(monkeypatch):
    monkeypatch.setenv("TICK_SPECULATE", "on")
    assert speculation_enabled() is True
    assert speculation_enabled({}) is True
    assert speculation_enabled({"TickSpeculate": None}) is True
    assert speculation_enabled({"TickSpeculate": False}) is False
    monkeypatch.setenv("TICK_SPECULATE", "off")
    assert speculation_enabled() is False
    assert speculation_enabled({"TickSpeculate": True}) is True
    assert speculation_enabled({"TickSpeculate": False}) is False


def test_level_validation_accepts_tick_speculate():
    level = _level(TickSpeculate=False)
    level["level_name"] = "scene_speculate_ok"
    validate_level_structure(LevelApplyRequest(**level), require_name=True)
    record = level_record(LevelApplyRequest(**level), level["Behaviors"])
    assert record["TickSpeculate"] is False
    bad = _level(TickSpeculate="maybe")
    bad["level_name"] = "scene_speculate_bad"
    with pytest.raises(LevelStructureError, match="true or false"):
        validate_level_structure(LevelApplyRequest(**bad), require_name=True)


def test_orchestrator_uses_scene_clients_and_reuses_cache(level_repo, monkeypatch):
    session = GameSession(level_repo)
    default = object()
    orch = TurnOrchestrator(session, llm_client=default)  # type: ignore[arg-type]
    arrival_default = object()
    orch.arrival_client = arrival_default

    scene = _level(
        LLM={"provider": "xai", "model": "grok-4.6", "reasoning_effort": "high"},
        TickArrival={"provider": "celeris", "thinking": "off"},
    )
    session.register_level("scene_llm_room", scene)
    session.load_level("scene_llm_room")

    created = []

    def fake_llm(
        *,
        provider=None,
        model=None,
        reasoning_effort=None,
        default_provider="anthropic",
        max_completion_tokens=None,
    ):
        client = type(
            "C",
            (),
            {
                "provider": provider,
                "default_model": model,
                "reasoning_effort": reasoning_effort,
                "max_completion_tokens": max_completion_tokens,
            },
        )()
        created.append(client)
        return client

    def fake_arrival(overrides=None):
        client = type(
            "A",
            (),
            {"overrides": overrides, "default_model": (overrides or {}).get("model")},
        )()
        created.append(client)
        return client

    monkeypatch.setattr("core.engine.orchestrator.create_llm_client", fake_llm)
    monkeypatch.setattr("core.engine.tick_chain.create_arrival_client", fake_arrival)

    orch._bind_scene_llm()
    first = orch.llm_client
    assert first is not default
    assert first.provider == "xai"
    orch._bind_scene_llm()
    assert orch.llm_client is first
    assert orch._arrival_client_for_scene().overrides["thinking"] is False
    cached_arrival = orch._arrival_client_for_scene()
    assert orch._arrival_client_for_scene() is cached_arrival

    session.load_level("99_level_template")
    orch._bind_scene_llm()
    assert orch.llm_client is default
    assert orch._arrival_client_for_scene() is arrival_default


def test_orchestrator_without_scene_config_keeps_clients(level_repo):
    session = GameSession(level_repo)
    marker = object()
    orch = TurnOrchestrator(session, llm_client=marker)  # type: ignore[arg-type]
    arrival = object()
    orch.arrival_client = arrival
    session.load_level("99_level_template")
    orch._bind_scene_llm()
    assert orch.llm_client is marker
    assert orch._arrival_client_for_scene() is arrival


@pytest.mark.asyncio
async def test_close_llm_clients_closes_cached_overrides(level_repo, monkeypatch):
    session = GameSession(level_repo)
    closed = []

    class _Client:
        def __init__(self, name):
            self.name = name

        async def close(self):
            closed.append(self.name)

    default = _Client("default")
    orch = TurnOrchestrator(session, llm_client=default)  # type: ignore[arg-type]
    scene = _level(LLM={"provider": "mercury"})
    session.register_level("scene_close_room", scene)
    session.load_level("scene_close_room")

    def fake_llm(
        *,
        provider=None,
        model=None,
        reasoning_effort=None,
        default_provider="anthropic",
        max_completion_tokens=None,
    ):
        return _Client(f"scene-{provider}")

    monkeypatch.setattr("core.engine.orchestrator.create_llm_client", fake_llm)
    orch._bind_scene_llm()
    await orch.close_llm_clients()
    assert "default" in closed
    assert "scene-mercury" in closed


def test_parse_max_completion_tokens_and_reject_invalid():
    llm = parse_scene_llm({"LLM": {"MaxCompletionTokens": 32768}})
    assert llm is not None
    assert llm.max_completion_tokens == 32768
    assert serialize_scene_llm(llm) == {"max_completion_tokens": 32768}

    arrival = parse_scene_tick_arrival({"TickArrival": {"max_completion_tokens": 32768}})
    assert arrival is not None
    assert arrival.max_completion_tokens == 32768
    assert arrival.as_overrides() == {"max_completion_tokens": 32768}

    assert parse_scene_llm({"LLM": {"reasoning_effort": "medium"}}) is not None
    assert parse_scene_llm({"LLM": {"reasoning_effort": "medium"}}).max_completion_tokens is None

    for bad in (0, -1, 1.5, "32768", True, False):
        with pytest.raises(SceneLLMConfigError, match="positive integer"):
            parse_scene_llm({"LLM": {"max_completion_tokens": bad}})
        with pytest.raises(SceneLLMConfigError, match="positive integer"):
            parse_scene_tick_arrival({"TickArrival": {"max_completion_tokens": bad}})
    assert runtime_scene_llm({"LLM": {"max_completion_tokens": 0}}) is None


def test_factory_and_arrival_apply_cerebras_cap_only(monkeypatch):
    monkeypatch.delenv("CEREBRAS_MAX_COMPLETION_TOKENS", raising=False)
    capped = create_llm_client(provider="cerebras", max_completion_tokens=32768)
    assert capped.max_completion_tokens == 32768
    default = create_llm_client(provider="cerebras")
    assert default.max_completion_tokens == 12288
    other = create_llm_client(provider="celeris", max_completion_tokens=32768)
    assert not hasattr(other, "max_completion_tokens")

    monkeypatch.delenv("TICK_ARRIVAL_PROVIDER", raising=False)
    arrival = create_arrival_client(
        {"provider": "cerebras", "max_completion_tokens": 32768}
    )
    assert arrival.max_completion_tokens == 32768
    ignored = create_arrival_client(
        {"provider": "celeris", "max_completion_tokens": 32768}
    )
    assert not hasattr(ignored, "max_completion_tokens")


def test_scene_cap_survives_session_sync_and_snapshot(level_repo):
    session = GameSession(level_repo)
    scene = _level(
        LLM={
            "provider": "cerebras",
            "model": "inkling-2-small",
            "reasoning_effort": "xhigh",
            "max_completion_tokens": 32768,
        },
        TickArrival={
            "provider": "cerebras",
            "model": "inkling-2-small",
            "reasoning_effort": "xhigh",
            "thinking": "on",
            "max_completion_tokens": 32768,
        },
    )
    scene["level_name"] = "scene_cap_room"
    record = level_record(LevelApplyRequest(**scene), scene["Behaviors"])
    assert record["LLM"]["max_completion_tokens"] == 32768
    assert record["TickArrival"]["max_completion_tokens"] == 32768
    session.register_level("scene_cap_room", record)
    session.load_level("scene_cap_room")
    template = session.current_level_template()
    assert template["LLM"]["max_completion_tokens"] == 32768
    assert template["TickArrival"]["max_completion_tokens"] == 32768
    snap = session.get_level_editor_snapshot()
    assert snap["LLM"]["max_completion_tokens"] == 32768
    assert snap["TickArrival"]["max_completion_tokens"] == 32768

    session.load_level("10_oakhaven_square")
    oak = session.current_level_template()
    assert oak["LLM"]["max_completion_tokens"] == 32768
    assert oak["TickArrival"]["max_completion_tokens"] == 16000
    session.load_level("00_one_tool")
    one = session.current_level_template()
    assert "max_completion_tokens" not in (one.get("LLM") or {})
    assert "max_completion_tokens" not in (one.get("TickArrival") or {})


def test_scene_cap_does_not_leak_across_cached_clients(level_repo, monkeypatch):
    monkeypatch.delenv("CEREBRAS_MAX_COMPLETION_TOKENS", raising=False)
    session = GameSession(level_repo)
    default = create_llm_client(provider="cerebras")
    orch = TurnOrchestrator(session, llm_client=default)
    high = _level(
        LLM={"provider": "cerebras", "model": "inkling-2-small", "max_completion_tokens": 32768},
        TickArrival={
            "provider": "cerebras",
            "model": "inkling-2-small",
            "max_completion_tokens": 32768,
        },
    )
    plain = _level(LLM={"provider": "cerebras", "model": "inkling-2-small"})
    session.register_level("scene_cap_high", high)
    session.register_level("scene_cap_plain", plain)

    session.load_level("scene_cap_high")
    orch._bind_scene_llm()
    high_client = orch.llm_client
    high_arrival = orch._arrival_client_for_scene()
    assert high_client.max_completion_tokens == 32768
    assert high_arrival.max_completion_tokens == 32768

    session.load_level("scene_cap_plain")
    orch._bind_scene_llm()
    plain_client = orch.llm_client
    plain_arrival = orch._arrival_client_for_scene()
    assert plain_client is not high_client
    assert plain_client.max_completion_tokens == 12288
    assert plain_arrival is not high_arrival
    assert plain_arrival.max_completion_tokens == 12288

    session.load_level("scene_cap_high")
    orch._bind_scene_llm()
    assert orch.llm_client is high_client
    assert orch._arrival_client_for_scene() is high_arrival
    assert orch.llm_client.max_completion_tokens == 32768
