import json

import httpx
import pytest
from pydantic import ValidationError

from core.api.models import CommandRequest
from core.llm import cerebras_client
from core.llm.cerebras_client import CerebrasClient


@pytest.mark.parametrize("length", [501, 4000])
def test_long_commands_are_accepted(length):
    text = "a" * length
    assert CommandRequest(command=text).command == text


def test_overlong_command_is_rejected():
    with pytest.raises(ValidationError):
        CommandRequest(command="a" * 4001)


async def run(monkeypatch, stream, errors, success=True, cap=None, retries=None):
    for key in ("CEREBRAS_MAX_RETRIES", "CEREBRAS_RETRY_BASE", "CEREBRAS_429_MAX_DELAY"):
        monkeypatch.delenv(key, raising=False)
    if cap is not None:
        monkeypatch.setenv("CEREBRAS_429_MAX_DELAY", cap)
    if retries is not None:
        monkeypatch.setenv("CEREBRAS_MAX_RETRIES", str(retries))

    calls = []
    sleeps = []
    events = []

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(cerebras_client.asyncio, "sleep", sleep)
    monkeypatch.setattr(cerebras_client.random, "uniform", lambda a, b: 0.0)
    monkeypatch.setattr(cerebras_client, "_evt", lambda event, **f: events.append((event, f)))

    def handler(request):
        calls.append(request)
        if len(calls) <= len(errors):
            error = errors[len(calls) - 1]
            if error == "timeout":
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(error, headers={"Retry-After": "60"}, json={"error": "fail"})
        if json.loads(request.content).get("stream"):
            body = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = CerebrasClient(api_key="test-key", api_url="https://example.invalid/v1")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    call = client.generate_stream if stream else client.generate
    try:
        if success:
            result = await call("hello")
            assert (result.text if stream else result) == "ok"
        else:
            with pytest.raises((httpx.HTTPStatusError, httpx.ReadTimeout)):
                await call("hello")
    finally:
        await client.close()
    retry_events = [f for event, f in events if event == "llm_retry"]
    return len(calls), sleeps, retry_events


@pytest.mark.parametrize("stream", [False, True])
async def test_429_uses_short_backoff_and_succeeds(monkeypatch, stream):
    calls, sleeps, events = await run(monkeypatch, stream, [429, 429, 429])
    assert calls == 4
    assert sleeps == pytest.approx([0.8, 1.6, 3.2])
    if not stream:
        assert [(e["attempt"], e["status"], e["delay"]) for e in events] == [
            (1, 429, 0.8), (2, 429, 1.6), (3, 429, 3.2)
        ]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("cap,expected", [(None, [0.8, 1.6, 3.2]), ("1.5", [0.8, 1.5, 1.5])])
async def test_429_exhaustion_respects_cap(monkeypatch, stream, cap, expected):
    calls, sleeps, _ = await run(monkeypatch, stream, [429] * 6, success=False, cap=cap)
    assert calls == 4
    assert sleeps == pytest.approx(expected)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("error", [503, "timeout"])
async def test_other_errors_keep_original_retries(monkeypatch, stream, error):
    calls, sleeps, _ = await run(monkeypatch, stream, [error] * 6, success=False)
    assert calls == 2
    assert sleeps == pytest.approx([0.8])


@pytest.mark.parametrize("stream", [False, True])
async def test_disabled_retries_stay_disabled(monkeypatch, stream):
    calls, sleeps, _ = await run(monkeypatch, stream, [429] * 6, success=False, retries=1)
    assert calls == 1
    assert sleeps == []


@pytest.mark.parametrize("stream", [False, True])
async def test_429_logs_retry_after_and_truncated_body(monkeypatch, stream):
    for key in ("CEREBRAS_MAX_RETRIES", "CEREBRAS_RETRY_BASE", "CEREBRAS_429_MAX_DELAY"):
        monkeypatch.delenv(key, raising=False)
    events = []

    async def nosleep(delay):
        return None

    monkeypatch.setattr(cerebras_client.asyncio, "sleep", nosleep)
    monkeypatch.setattr(cerebras_client.random, "uniform", lambda a, b: 0.0)
    monkeypatch.setattr(cerebras_client, "_evt", lambda event, **f: events.append((event, f)))

    long_body = "rate-limit-" + ("x" * 600)

    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "12"}, text=long_body)

    client = CerebrasClient(api_key="secret-test-key", api_url="https://example.invalid/v1")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    call = client.generate_stream if stream else client.generate
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await call("hello")
    finally:
        await client.close()
    logged = [f for event, f in events if event == "llm_429"]
    assert logged
    assert logged[0]["retry_after"] == "12"
    assert logged[0]["body"] == long_body[:500]
    blob = str(logged)
    assert "secret-test-key" not in blob
    assert "Authorization" not in blob
    assert "Bearer" not in blob
