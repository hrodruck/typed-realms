"""Structured compile, select, and turn metrics for the Behavior DAG.

Every event is written to the Python logger and, when BEHAVIOR_DAG_LOG_PATH is
set, appended as one JSONL line. Cost comes from core.llm.usage: a provider
figure when the usage object carries one, otherwise the repo price table.
Unknown models stay cost_usd=null; prices are never guessed.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from core.llm.usage import account_cost, is_reported_usage

logger = logging.getLogger("core.behavior_dag")

COMMON_FIELDS = (
    "timestamp",
    "event",
    "level_name",
    "content_hash",
    "trigger",
    "provider",
    "model",
    "thinking",
    "reasoning_effort",
    "latency_ms",
    "cache_hit",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "cost_usd",
    "cost_source",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def log_path() -> Path | None:
    raw = os.getenv("BEHAVIOR_DAG_LOG_PATH", "").strip()
    return Path(raw) if raw else None


def client_fields(client: Any, *, provider: str = "", model: str = "", thinking: bool | None = None,
                  reasoning_effort: str | None = None) -> dict[str, Any]:
    """Provider / model / thinking / effort from a live client, with role defaults."""
    resolved_provider = str(getattr(client, "provider", None) or provider or "")
    resolved_model = str(
        getattr(client, "default_model", None) or getattr(client, "model", None) or model or ""
    )
    if thinking is None:
        if client is not None and hasattr(client, "thinking"):
            thinking = bool(getattr(client, "thinking"))
        else:
            effort = str(
                reasoning_effort
                or getattr(client, "reasoning_effort", None)
                or ""
            ).strip().lower()
            thinking = effort not in {"", "none", "instant", "minimal", "off", "false", "0", "no"}
    if reasoning_effort is None and client is not None:
        raw = getattr(client, "reasoning_effort", None)
        reasoning_effort = str(raw).strip() if raw not in (None, "") else None
    return {
        "provider": resolved_provider,
        "model": resolved_model,
        "thinking": bool(thinking),
        "reasoning_effort": reasoning_effort or None,
    }


def usage_fields(usage: Any) -> dict[str, Any]:
    """Token counts plus cost_usd / cost_source from the repo accounting helpers."""
    if usage is None:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "cached_tokens": 0,
            "cost_usd": None,
            "cost_source": None,
        }
    if isinstance(usage, Mapping):
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        reasoning_tokens = int(usage.get("reasoning_tokens") or 0)
        cached_tokens = int(usage.get("cached_tokens") or 0)
        provider_cost = usage.get("cost_usd", usage.get("cost"))
    else:
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        reasoning_tokens = int(getattr(usage, "reasoning_tokens", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_tokens", 0) or 0)
        provider_cost = getattr(usage, "cost_usd", None)
        if provider_cost is None:
            provider_cost = getattr(usage, "cost", None)
    cost: float | None
    source: str | None
    if isinstance(provider_cost, (int, float)) and not isinstance(provider_cost, bool):
        cost = float(provider_cost)
        source = "provider"
    else:
        amount, status = account_cost(usage)
        if amount is None:
            cost = None
            source = None
        else:
            cost = float(amount)
            source = "price_table" if status == "priced" or is_reported_usage(usage) else "estimated"
            if status == "estimated":
                source = "estimated"
            elif status == "priced":
                source = "price_table"
            else:
                cost = None
                source = None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cached_tokens": cached_tokens,
        "cost_usd": cost,
        "cost_source": source,
    }


def cache_hit_cost_fields() -> dict[str, Any]:
    """A compile cache hit made no model call, so the billed cost is zero."""
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "cost_usd": 0.0,
        "cost_source": "cache",
    }


def build_event(event: str, **fields: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "timestamp": fields.pop("timestamp", None) or _now(),
        "event": event,
        "level_name": str(fields.pop("level_name", "") or ""),
        "content_hash": str(fields.pop("content_hash", "") or ""),
        "trigger": str(fields.pop("trigger", "") or ""),
        "provider": str(fields.pop("provider", "") or ""),
        "model": str(fields.pop("model", "") or ""),
        "thinking": bool(fields.pop("thinking", False)),
        "reasoning_effort": fields.pop("reasoning_effort", None) or None,
        "latency_ms": float(fields.pop("latency_ms", 0.0) or 0.0),
        "cache_hit": bool(fields.pop("cache_hit", False)),
        "input_tokens": int(fields.pop("input_tokens", 0) or 0),
        "output_tokens": int(fields.pop("output_tokens", 0) or 0),
        "reasoning_tokens": int(fields.pop("reasoning_tokens", 0) or 0),
        "cached_tokens": int(fields.pop("cached_tokens", 0) or 0),
        "cost_usd": fields.pop("cost_usd", None),
        "cost_source": fields.pop("cost_source", None),
    }
    row.update(fields)
    return row


def log_event(event: str, **fields: Any) -> dict[str, Any]:
    """Emit one metrics row to the logger and optional JSONL path. Never raises."""
    row = build_event(event, **fields)
    try:
        logger.info("behavior_dag %s", json.dumps(row, ensure_ascii=False, default=str))
    except Exception:
        pass
    path = log_path()
    if path is None:
        return row
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except Exception:
        logger.exception("behavior_dag log write failed")
    return row
