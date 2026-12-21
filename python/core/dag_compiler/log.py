"""Usage and cost fields for offline DAG compile / fix calls.

Cost comes from core.llm.usage: a provider figure when the usage object carries
one, otherwise the repo price table. Unknown models stay cost_usd=null.
"""

from __future__ import annotations

from typing import Any, Mapping

from core.llm.usage import account_cost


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


def merge_usage(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Sum token counts and priced costs across compile/fix calls."""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "cost_usd": 0.0,
        "latency_ms": 0.0,
    }
    any_cost = False
    unknown_cost = False
    for row in rows:
        totals["input_tokens"] += int(row.get("input_tokens") or 0)
        totals["output_tokens"] += int(row.get("output_tokens") or 0)
        totals["reasoning_tokens"] += int(row.get("reasoning_tokens") or 0)
        totals["cached_tokens"] += int(row.get("cached_tokens") or 0)
        totals["latency_ms"] += float(row.get("latency_ms") or 0.0)
        cost = row.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            totals["cost_usd"] += float(cost)
            any_cost = True
        elif row.get("input_tokens") or row.get("output_tokens"):
            unknown_cost = True
    if unknown_cost and not any_cost:
        cost_out: float | None = None
    elif unknown_cost:
        cost_out = round(float(totals["cost_usd"]), 6)
    else:
        cost_out = round(float(totals["cost_usd"]), 6) if any_cost or rows else 0.0
    return {
        "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"],
        "reasoning_tokens": totals["reasoning_tokens"],
        "cached_tokens": totals["cached_tokens"],
        "latency_ms": round(float(totals["latency_ms"]), 1),
        "cost_usd": cost_out,
    }
