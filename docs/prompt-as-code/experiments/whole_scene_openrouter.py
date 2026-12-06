"""One-sample OpenRouter whole-scene check.

Uses the exact saved Magnus single-call prompt. Does not change the compiler.
Writes into one fresh folder per invocation. Refuses to write into a folder
that already has results. Never prints API key values.

Usage:
  PYTHONPATH=<repo>/python:<script-dir> python whole_scene_openrouter.py \
      <level.json> <prompt.txt> <sample-outdir> \
      [--model MODEL] [--reasoning-effort EFFORT] [--budget USD]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

from core.llm.json_extract import parse_json_object
from whole_scene_check import verify

DEFAULT_MODEL = "x-ai/grok-4.7"
DEFAULT_REASONING_EFFORT = "xhigh"
MAX_TOKENS = 65536
TIMEOUT_S = 1800
API_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_BUDGET_USD = 0.40


def _key() -> str:
    # Same discovery style as the Celeris client: box environment.
    # Prefer OPENROUTER_API_KEY (present on this box). Fall back to the
    # repo client's OPEN_ROUTER_API_KEY name, still without printing it.
    for name in ("OPENROUTER_API_KEY", "OPEN_ROUTER_API_KEY"):
        raw = os.getenv(name, "")
        if raw.strip():
            return raw
    return ""


def _usage_fields(usage: dict) -> dict:
    details = usage.get("completion_tokens_details") or {}
    prompt_details = usage.get("prompt_tokens_details") or {}
    return {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "reasoning_tokens": details.get("reasoning_tokens") if isinstance(details, dict) else None,
        "cached_tokens": prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else None,
        "cost_usd": usage.get("cost"),
        "cost_details": usage.get("cost_details"),
    }


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("level")
    parser.add_argument("prompt")
    parser.add_argument("outdir")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--reasoning-effort", default=DEFAULT_REASONING_EFFORT)
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_USD)
    return parser.parse_args(argv)


def visible_completion_tokens(completion_tokens, reasoning_tokens) -> int | None:
    """Answer tokens only. Reasoning is not counted against the visible cap."""
    if completion_tokens is None:
        return None
    try:
        total = int(completion_tokens)
    except (TypeError, ValueError):
        return None
    try:
        reasoning = int(reasoning_tokens) if reasoning_tokens is not None else 0
    except (TypeError, ValueError):
        reasoning = 0
    return max(0, total - reasoning)


def was_truncated(finish_reason, completion_tokens, reasoning_tokens, max_tokens: int) -> bool:
    if finish_reason == "length":
        return True
    visible = visible_completion_tokens(completion_tokens, reasoning_tokens)
    if visible is None:
        return False
    return visible >= max_tokens


def main() -> int:
    args = _parse_args(sys.argv[1:])
    model = args.model
    reasoning = {"effort": args.reasoning_effort}
    budget = args.budget
    level_path, prompt_path, out = Path(args.level), Path(args.prompt), Path(args.outdir)
    if out.exists():
        leftover = [p.name for p in out.iterdir() if p.name != ".keep"]
        if leftover:
            print(f"refusing to write into non-empty folder: {out}", file=sys.stderr)
            return 3
    else:
        out.mkdir(parents=True)

    key = _key()
    if not key:
        print("no OpenRouter key in box env (OPENROUTER_API_KEY / OPEN_ROUTER_API_KEY); stopping", file=sys.stderr)
        return 4

    level = json.loads(level_path.read_text(encoding="utf-8"))
    prompt = prompt_path.read_text(encoding="utf-8")
    (out / "prompt.txt").write_text(prompt, encoding="utf-8")

    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "HTTP-Referer": "https://rodmel.me",
        "X-Title": "whole-scene-check",
    }
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": MAX_TOKENS,
        "reasoning": reasoning,
    }
    # Mark that a request is about to leave, so a later crash can be counted.
    (out / "request_started.json").write_text(
        json.dumps({
            "model": model,
            "reasoning": reasoning,
            "max_tokens": MAX_TOKENS,
            "prompt_chars": len(prompt),
            "ts": time.time(),
        }, indent=1)
        + "\n",
        encoding="utf-8",
    )

    started = time.perf_counter()
    err = ""
    data = None
    status = None
    try:
        with httpx.Client(timeout=httpx.Timeout(TIMEOUT_S, connect=30.0)) as client:
            response = client.post(API_URL, headers=headers, json=body)
            status = response.status_code
            # Do not log headers or request body (they contain the key).
            try:
                data = response.json()
            except Exception:
                data = None
                err = f"HTTP {status}: non-JSON body, {len(response.content)} bytes"
            if response.status_code >= 400 and not err:
                # Surface type/code only, not a full dump that might echo secrets.
                msg = ""
                if isinstance(data, dict):
                    err_obj = data.get("error") or {}
                    if isinstance(err_obj, dict):
                        msg = f"{err_obj.get('type') or ''} {err_obj.get('code') or ''} {err_obj.get('message') or ''}".strip()
                    else:
                        msg = str(err_obj)[:300]
                err = f"HTTP {status}: {msg or 'request failed'}"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    wall = round(time.perf_counter() - started, 1)

    text = ""
    usage = {}
    finish_reason = None
    if isinstance(data, dict):
        (out / "response.usage.json").write_text(
            json.dumps(data.get("usage") or {}, indent=1, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        usage = data.get("usage") or {}
        # Persist a redacted response envelope for debugging (no headers, no key).
        envelope = {k: data[k] for k in data if k in ("id", "model", "object", "created", "usage", "system_fingerprint")}
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            finish_reason = (choices[0] or {}).get("finish_reason")
            envelope["finish_reason"] = finish_reason
            msg = choices[0].get("message") or {}
            text = (msg.get("content") or "") if isinstance(msg, dict) else ""
            # Keep reasoning out of the main raw answer, but record its length if present.
            for rk in ("reasoning", "reasoning_content"):
                if isinstance(msg, dict) and msg.get(rk):
                    envelope[f"{rk}_chars"] = len(str(msg.get(rk)))
        (out / "response.meta.json").write_text(json.dumps(envelope, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    (out / "raw.txt").write_text(text or "", encoding="utf-8")
    fields = _usage_fields(usage if isinstance(usage, dict) else {})
    cost = fields.get("cost_usd")
    try:
        cost = float(cost) if cost is not None else None
    except (TypeError, ValueError):
        cost = None

    visible = visible_completion_tokens(fields.get("completion_tokens"), fields.get("reasoning_tokens"))
    row = {
        "model": model,
        "reasoning": reasoning,
        "reasoning_sent": reasoning,
        "max_tokens": MAX_TOKENS,
        "wall_s": wall,
        "http_status": status,
        "error": err,
        "request_sent": True,
        "finish_reason": finish_reason,
        **fields,
        "cost_usd": cost,
        "visible_completion_tokens": visible,
        "truncated": was_truncated(finish_reason, fields.get("completion_tokens"), fields.get("reasoning_tokens"), MAX_TOKENS),
        "parsed": False,
    }
    parsed = parse_json_object(text or "") if text else None
    row["parsed"] = isinstance(parsed, dict) and isinstance(parsed.get("invariants"), list)
    if row["parsed"]:
        (out / "parsed.json").write_text(json.dumps(parsed, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        row["verify"] = verify(level, parsed)
    (out / "meta.json").write_text(json.dumps(row, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    # Print a short summary with no secrets.
    print(json.dumps({k: v for k, v in row.items() if k != "verify"}))
    if cost is not None and cost > budget:
        print("run exceeded budget; stopping", file=sys.stderr)
        return 5
    if err:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
