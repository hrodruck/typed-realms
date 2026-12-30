"""stream_chat_completion honors Retry-After on 429."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from core.llm.streaming import (
    RETRY_AFTER_CAP_SECONDS,
    parse_retry_after_seconds,
    retry_sleep_seconds,
    stream_chat_completion,
)


def test_parse_retry_after_seconds_numeric_and_http_date():
    assert parse_retry_after_seconds({"Retry-After": "1.5"}) == 1.5
    assert parse_retry_after_seconds({"retry-after": "2"}) == 2.0
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    later = format_datetime(now + timedelta(seconds=4), usegmt=True)
    assert parse_retry_after_seconds({"Retry-After": later}, now=now) == pytest.approx(4.0, abs=0.01)
    past = format_datetime(now - timedelta(seconds=3), usegmt=True)
    assert parse_retry_after_seconds({"Retry-After": past}, now=now) == 0.0
    assert parse_retry_after_seconds({}) is None
    assert parse_retry_after_seconds({"Retry-After": "soon"}) is None


def test_retry_sleep_uses_retry_after_and_caps(monkeypatch):
    monkeypatch.setattr("core.llm.streaming.random.uniform", lambda a, b: 0.0)
    assert retry_sleep_seconds(attempt=1, retry_base=0.8, status=429, headers={"Retry-After": "5"}) == 5.0
    assert retry_sleep_seconds(attempt=1, retry_base=0.8, status=500, headers={"Retry-After": "5"}) == 0.8
    huge = retry_sleep_seconds(
        attempt=1, retry_base=0.8, status=429, headers={"Retry-After": "120"}
    )
    assert huge == RETRY_AFTER_CAP_SECONDS
    fallback = retry_sleep_seconds(attempt=1, retry_base=0.8, status=429, headers={})
    assert fallback == 0.8


@pytest.mark.asyncio
async def test_stream_chat_completion_sleeps_for_retry_after(monkeypatch):
    sleeps: list[float] = []

    async def spy_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr("core.llm.streaming.asyncio.sleep", spy_sleep)
    monkeypatch.setattr("core.llm.streaming.random.uniform", lambda a, b: 0.0)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1.25"}, json={"error": "rate"})
        body = (
            'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        result = await stream_chat_completion(
            http,
            "https://example.invalid/chat",
            {},
            {"model": "m", "messages": []},
            model="m",
            prompt="hi",
            max_retries=2,
            retry_base=0.1,
        )
    assert result.text == "ok"
    assert calls["n"] == 2
    assert sleeps and sleeps[0] >= 1.25


@pytest.mark.asyncio
async def test_stream_chat_completion_falls_back_without_retry_after(monkeypatch):
    sleeps: list[float] = []

    async def spy_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr("core.llm.streaming.asyncio.sleep", spy_sleep)
    monkeypatch.setattr("core.llm.streaming.random.uniform", lambda a, b: 0.0)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": "rate"})
        body = (
            'data: {"choices":[{"delta":{"content":"later"}}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http:
        result = await stream_chat_completion(
            http,
            "https://example.invalid/chat",
            {},
            {"model": "m", "messages": []},
            model="m",
            prompt="hi",
            max_retries=2,
            retry_base=0.4,
        )
    assert result.text == "later"
    assert sleeps == [0.4]
