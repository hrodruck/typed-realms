"""Tests for LLM usage parsing and Celeris usage reporting."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from core.api.behaviors_moderation import moderate_behaviors
from core.llm import CelerisClient, LLMResult, LLMUsage
from core.llm.base import BaseLLMClient
from core.llm.usage import (
    cost_usd,
    estimate_usage,
    fal_image_count,
    format_cost_usd,
    image_charge,
    image_price_for_model,
    price_for_model,
    usage_from_openai_response,
)

# Shape returned by Celeris on Nov 13, 2026 (reasoning is part of completion_tokens).
_CELERIS_BODY: dict[str, Any] = {
    "model": "celeris-1-magnus",
    "choices": [{"message": {"role": "assistant", "content": "391", "reasoning": "17 x 23 = 391"}}],
    "usage": {
        "prompt_tokens": 60,
        "total_tokens": 114,
        "completion_tokens": 54,
        "completion_tokens_details": {"reasoning_tokens": 48},
    },
}


def test_usage_reads_celeris_block():
    usage = usage_from_openai_response(_CELERIS_BODY, "celeris-1-magnus", "p", "391")
    assert usage == LLMUsage("celeris-1-magnus", 60, 54, 48, False)


def test_usage_never_undercounts():
    body = {"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 40,
                      "completion_tokens_details": {"reasoning_tokens": 3}}}
    usage = usage_from_openai_response(body, "celeris-1", "p", "r")
    assert usage.output_tokens == 30
    body = {"usage": {"prompt_tokens": 10, "completion_tokens": 5,
                      "completion_tokens_details": {"reasoning_tokens": 9}}}
    assert usage_from_openai_response(body, "celeris-1", "p", "r").output_tokens == 9


def test_usage_estimated_when_missing():
    usage = usage_from_openai_response({"choices": []}, "celeris-1", "x" * 40, "y" * 9, "z" * 4)
    assert usage.estimated is True
    assert usage.input_tokens == 10
    assert usage.reasoning_tokens == 1
    assert usage.output_tokens == 3 + 1


def test_usage_partially_missing_is_marked_estimated():
    usage = usage_from_openai_response({"usage": {"prompt_tokens": 7}}, "celeris-1", "p", "y" * 8)
    assert usage.input_tokens == 7
    assert usage.output_tokens == 2
    assert usage.estimated is True


def _client_with(body: dict[str, Any], seen: list[dict] | None = None) -> CelerisClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append({"url": str(request.url)})
        return httpx.Response(200, json=body)

    client = CelerisClient(api_key="test-key", api_url="https://example.invalid/v1", default_model="celeris-1-magnus")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def test_generate_with_usage_returns_text_and_usage():
    client = _client_with(_CELERIS_BODY)
    result = asyncio.run(client.generate_with_usage("what is 17*23?"))
    assert isinstance(result, LLMResult)
    assert result.text == "391"
    assert result.usage.input_tokens == 60
    assert result.usage.output_tokens == 54
    assert result.usage.reasoning_tokens == 48
    assert client.last_usage is result.usage
    assert client.provider == "celeris"
    assert asyncio.run(client.generate("again")) == "391"
    assert client.last_usage.input_tokens == 60


def test_generate_still_returns_plain_text():
    client = _client_with(_CELERIS_BODY)
    assert asyncio.run(client.generate("what is 17*23?")) == "391"


def test_generate_with_usage_estimates_without_usage_block():
    body = {"choices": [{"message": {"content": "abcdefgh"}}]}
    result = asyncio.run(_client_with(body).generate_with_usage("p" * 20))
    assert result.usage.estimated is True
    assert result.usage.input_tokens == 5
    assert result.usage.output_tokens == 2


@pytest.mark.asyncio
async def test_moderation_reports_usage_when_asked():
    body = {
        "model": "celeris-1",
        "choices": [{"message": {"content": '{"approved": true, "reason": ""}'}}],
        "usage": {"prompt_tokens": 300, "completion_tokens": 12, "total_tokens": 312},
    }
    seen: list[LLMUsage] = []
    result = await moderate_behaviors({"Combat": "Deal damage."}, llm_client=_client_with(body), on_usage=seen.append)
    assert result.approved is True
    assert seen == [LLMUsage("celeris-1", 300, 12, 0, False)]


class _TextOnlyClient(BaseLLMClient):
    async def generate(self, prompt: str, model=None) -> str:
        return '{"approved": false, "reason": "no"}'

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_moderation_estimates_usage_for_text_only_clients():
    seen: list[LLMUsage] = []
    result = await moderate_behaviors({"Combat": "Deal damage."}, llm_client=_TextOnlyClient(), on_usage=seen.append)
    assert result.approved is False
    assert len(seen) == 1 and seen[0].estimated is True and seen[0].model == "celeris-1"


@pytest.mark.asyncio
async def test_moderation_without_on_usage_uses_plain_generate():
    calls: list[str] = []

    class _Spy(_TextOnlyClient):
        async def generate(self, prompt: str, model=None) -> str:
            calls.append("generate")
            return '{"approved": true, "reason": ""}'

        async def generate_with_usage(self, prompt: str, model=None):  # pragma: no cover
            calls.append("generate_with_usage")
            raise AssertionError("game paths must not use the usage path")

    await moderate_behaviors({"Combat": "Deal damage."}, llm_client=_Spy())
    assert calls == ["generate"]


def test_estimate_usage_helper():
    usage = estimate_usage("celeris-1", "abcd", "abcdefgh")
    assert (usage.input_tokens, usage.output_tokens, usage.estimated) == (1, 2, True)


def test_usage_reads_cached_tokens_from_prompt_details():
    body = {
        "model": "meta/muse-ember",
        "usage": {
            "prompt_tokens": 1000,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 800},
            "completion_tokens_details": {"reasoning_tokens": 5},
        },
    }
    usage = usage_from_openai_response(body, "meta/muse-ember", "p", "r")
    assert usage.input_tokens == 1000
    assert usage.cached_tokens == 800
    assert usage.reasoning_tokens == 5
    assert usage.estimated is False


def test_fal_flux2_is_priced_per_successful_image_and_grok_is_not():
    assert image_price_for_model("fal-ai/flux-2") == 0.012
    assert image_price_for_model("grok-imagine-image-2.0") is None
    amount, status, note = image_charge("fal-ai/flux-2", 1, reported=False)
    assert amount == pytest.approx(0.012)
    assert status == "priced"
    assert "successful image" in note
    reported_amount, reported_status, _ = image_charge("fal-ai/flux-2", 2, reported=True)
    assert reported_amount == pytest.approx(0.024)
    assert reported_status == "priced"
    missed, missed_status, _ = image_charge("fal-ai/flux-2", 0, reported=False)
    assert missed == 0.0
    assert missed_status == "not_billed"
    grok_amount, grok_status, _ = image_charge("grok-imagine-image-2.0", 1, reported=False)
    assert grok_amount is None
    assert grok_status == "unpriced"
    assert fal_image_count({"x-fal-billable-units": "2"}, {"images": [{}]}) == (2, True)
    assert fal_image_count({}, {"images": [{}, {}]}) == (2, False)
    assert fal_image_count({}, {"error": "nope"}) == (0, False)


def test_price_table_and_cost_usd():
    assert price_for_model("celeris-1-magnus") == {
        "input": 0.20, "output": 0.70, "reasoning": 0.70, "cached": 0.02,
    }
    assert price_for_model("meta/muse-ember") == {
        "input": 0.10, "output": 0.50, "reasoning": 0.50, "cached": 0.004,
    }
    assert price_for_model("muse-ember") is not None
    assert price_for_model("unknown-model") is None

    magnus = LLMUsage("celeris-1-magnus", 1000, 50, 10, False, 200)
    # 800 fresh * $0.20 + 200 cached * $0.02 + 50 out * $0.70, per million
    assert abs(cost_usd(magnus) - (800 * 0.20 + 200 * 0.02 + 50 * 0.70) / 1_000_000) < 1e-12
    ember = LLMUsage("meta/muse-ember", 100, 4, 0, False, 0)
    assert abs(cost_usd(ember) - (100 * 0.10 + 4 * 0.50) / 1_000_000) < 1e-12
    assert cost_usd(LLMUsage("mystery-model", 10, 2, 0, False)) is None
    assert cost_usd(estimate_usage("celeris-1-magnus", "hello", "there")) is None
    assert format_cost_usd(None) == "null"
    assert format_cost_usd(0.0000184) == "0.00001840"
