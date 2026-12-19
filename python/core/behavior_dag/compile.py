"""LLM compile pass: extract headers, facets, and same-turn causal edges.

Artifacts are keyed by sha256 of normalized rule texts, not by level name.
The background trigger never blocks a player turn.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any, Mapping

from core.llm.json_extract import parse_json_object
from core.llm.usage import LLMUsage

from . import cache
from .clients import (
    client_configured,
    compiler_model,
    compiler_provider,
    compiler_setting,
    create_compiler_client,
    model_of,
)
from .config import ENGINE_ALWAYS_ON, compiler_timeout_ms, enabled
from .hashutil import behaviors_sha256, rule_hashes
from .linter import lint_compiled
from .log import cache_hit_cost_fields, client_fields, log_event, usage_fields

logger = logging.getLogger("core.behavior_dag")

COMPILE_VERSION = "1"

_inflight: dict[str, threading.Event] = {}
_inflight_lock = threading.Lock()
_skip_logged = False

COMPILER_PROMPT = """You compile a Typed Realms scene's free-text Behaviors into a Behavior DAG.

Return ONLY one JSON object with this shape:
{{
  "rules": {{
    "<RuleKey>": {{
      "header": "<one-line When summary of when this rule matters>",
      "always_on": true or false,
      "reads": ["<natural-language state facet>", ...],
      "writes": ["<natural-language state facet>", ...]
    }}
  }},
  "causal_edges": [
    {{"from": "<RuleKey>", "to": "<RuleKey>", "why": "<same-turn causal trigger>"}}
  ]
}}

Rules:
- Keep every original rule key. Do not invent keys.
- header is a short semantic When summary (example: "tile the dragon is facing"), not a copy of the whole rule.
- always_on is true when the rule must be considered on every turn (movement, validity, view, routing, general precedence).
- always_on is false when the rule only matters for some commands or states (dragon sleep, talking, a specific item).
- reads/writes are short free-form topic labels, not enums (example: "Dragon: current sleep state").
- causal_edges are SAME-TURN causal triggers only: rule A firing causes rule B to need to run this turn.
- Do NOT add an edge merely because B reads a facet that A writes. Read-only state checks are not causal triggers.
- Engine-critical keys must be always_on true: {always_on}.

Scene objects: {objects}

Behaviors:
{behaviors}
"""


def lookup_compiled(behaviors: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return cache.lookup(behaviors_sha256(behaviors))


def clear_compile_cache() -> None:
    cache.clear_compile_cache()


def _behaviors_of(level: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(level, Mapping):
        return {}
    raw = level.get("Behaviors") or level.get("behaviors") or {}
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): str(v) for k, v in raw.items()}


def _objects_of(level: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(level, Mapping):
        return {}
    raw = level.get("Objects") or level.get("objects") or {}
    return dict(raw) if isinstance(raw, Mapping) else {}


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def normalize_artifact(raw: Mapping[str, Any] | None, behaviors: Mapping[str, str]) -> dict[str, Any]:
    """Fill missing keys, force engine-critical always_on, drop unknown edges."""
    source_rules = {}
    if isinstance(raw, Mapping) and isinstance(raw.get("rules"), Mapping):
        source_rules = raw["rules"]
    rules: dict[str, Any] = {}
    for key, text in behaviors.items():
        meta = source_rules.get(key) if isinstance(source_rules.get(key), Mapping) else {}
        header = str(meta.get("header") or "").strip() or (text.strip().split(".")[0][:120] or key)
        always_on = bool(meta.get("always_on")) if "always_on" in meta else True
        if key in ENGINE_ALWAYS_ON:
            always_on = True
        rules[key] = {
            "header": header,
            "always_on": always_on,
            "reads": _as_str_list(meta.get("reads")),
            "writes": _as_str_list(meta.get("writes")),
            "text_sha256": rule_hashes({key: text})[key],
        }
    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    raw_edges = raw.get("causal_edges") if isinstance(raw, Mapping) else None
    if isinstance(raw_edges, list):
        for edge in raw_edges:
            if not isinstance(edge, Mapping):
                continue
            src = str(edge.get("from") or "").strip()
            dst = str(edge.get("to") or "").strip()
            if src not in behaviors or dst not in behaviors or src == dst:
                continue
            pair = (src, dst)
            if pair in seen:
                continue
            seen.add(pair)
            edges.append({
                "from": src,
                "to": dst,
                "why": str(edge.get("why") or "").strip(),
            })
    return {
        "version": COMPILE_VERSION,
        "sha256": behaviors_sha256(behaviors),
        "rules": rules,
        "causal_edges": edges,
        "rule_hashes": rule_hashes(behaviors),
    }


def compiler_prompt(behaviors: Mapping[str, str], objects: Mapping[str, Any] | None) -> str:
    names = sorted(str(n) for n in (objects or {}).keys())
    blocks = []
    for key, text in behaviors.items():
        blocks.append(f"### {key}\n{text}")
    return COMPILER_PROMPT.format(
        always_on=", ".join(sorted(ENGINE_ALWAYS_ON)),
        objects=json.dumps(names, ensure_ascii=False),
        behaviors="\n\n".join(blocks) if blocks else "(none)",
    )


async def _complete(client: Any, prompt: str, model: str, timeout_s: float) -> tuple[str, LLMUsage | None, str]:
    async def call() -> tuple[str, LLMUsage | None]:
        method = getattr(client, "generate_with_usage", None)
        if method is not None:
            try:
                result = await method(prompt, model=model)
            except TypeError:
                result = await method(prompt)
            usage = getattr(result, "usage", None)
            text = getattr(result, "text", None)
            body = str(text if text is not None else result or "")
            return body, usage if isinstance(usage, LLMUsage) else None
        body = str(await client.generate(prompt, model=model))
        return body, None

    try:
        text, usage = await asyncio.wait_for(call(), timeout=timeout_s)
        return text, usage, ""
    except Exception as exc:
        return "", None, f"{type(exc).__name__}: {exc}"


def _compiler_role_fields(client: Any = None) -> dict[str, Any]:
    thinking_raw = compiler_setting("THINKING")
    thinking = thinking_raw.lower() not in ("off", "false", "0", "no")
    effort = compiler_setting("REASONING_EFFORT") or None
    return client_fields(
        client,
        provider=compiler_provider(),
        model=compiler_model(),
        thinking=bool(getattr(client, "thinking")) if client is not None and hasattr(client, "thinking") else thinking,
        reasoning_effort=str(getattr(client, "reasoning_effort", None) or effort or "") or None,
    )


def _compile_counts(artifact: Mapping[str, Any], behaviors: Mapping[str, str], warnings: list) -> dict[str, Any]:
    rules = artifact.get("rules") if isinstance(artifact.get("rules"), Mapping) else {}
    always_on = sum(1 for meta in rules.values() if isinstance(meta, Mapping) and meta.get("always_on"))
    return {
        "rule_count": len(behaviors),
        "always_on_count": always_on,
        "conditional_count": max(0, len(behaviors) - always_on),
        "edge_count": len(artifact.get("causal_edges") or []),
        "warning_count": len(warnings),
        "warnings": warnings,
    }


def _log_compile(
    *,
    cache_hit: bool,
    latency_ms: float,
    digest: str,
    level_name: str,
    trigger: str,
    behaviors: Mapping[str, str],
    artifact: Mapping[str, Any],
    warnings: list,
    client: Any = None,
    usage: Any = None,
    error: str = "",
) -> dict[str, Any]:
    role = _compiler_role_fields(client)
    costs = cache_hit_cost_fields() if cache_hit else usage_fields(usage)
    return log_event(
        "compile",
        level_name=level_name,
        content_hash=digest,
        trigger=trigger,
        latency_ms=latency_ms,
        cache_hit=cache_hit,
        error=error,
        **role,
        **costs,
        **_compile_counts(artifact, behaviors, warnings),
    )


async def compile_now(
    behaviors: Mapping[str, str],
    objects: Mapping[str, Any] | None = None,
    *,
    client: Any = None,
    level_name: str = "",
    trigger: str = "manual",
) -> dict[str, Any]:
    """Compile (or cache-hit) one behavior program. Used by the eval script and tests."""
    digest = behaviors_sha256(behaviors)
    started = time.perf_counter()
    cached = cache.lookup(digest)
    if cached is not None:
        warnings = lint_compiled(cached, behaviors, objects)
        compile_ms = round((time.perf_counter() - started) * 1000, 2)
        metrics = _log_compile(
            cache_hit=True,
            latency_ms=compile_ms,
            digest=digest,
            level_name=level_name,
            trigger=trigger,
            behaviors=behaviors,
            artifact=cached,
            warnings=warnings,
        )
        out = dict(cached)
        out["_metrics"] = metrics
        return out

    owns_client = client is None
    active = client
    error = ""
    usage = None
    artifact: dict[str, Any] | None = None
    model = compiler_model()
    provider = compiler_provider()
    try:
        if active is None:
            if not client_configured(provider):
                raise RuntimeError(f"missing API key for {provider}")
            active = create_compiler_client()
        model = model_of(active, model)
        provider = str(getattr(active, "provider", "") or provider)
        prompt = compiler_prompt(behaviors, objects)
        text, usage, error = await _complete(active, prompt, model, compiler_timeout_ms() / 1000)
        parsed = parse_json_object(text) if text else None
        if parsed is None:
            error = error or "compiler reply was not JSON"
            # Safe fallback artifact: every rule always_on, no edges.
            artifact = normalize_artifact({"rules": {}, "causal_edges": []}, behaviors)
            artifact["fallback"] = error
        else:
            artifact = normalize_artifact(parsed, behaviors)
        cache.store(digest, artifact)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        artifact = normalize_artifact({"rules": {}, "causal_edges": []}, behaviors)
        artifact["fallback"] = error
        cache.store(digest, artifact)
    finally:
        if owns_client and active is not None:
            close = getattr(active, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    logger.exception("behavior_dag compiler client close failed")

    assert artifact is not None
    warnings = lint_compiled(artifact, behaviors, objects)
    compile_ms = round((time.perf_counter() - started) * 1000, 2)
    metrics = _log_compile(
        cache_hit=False,
        latency_ms=compile_ms,
        digest=digest,
        level_name=level_name,
        trigger=trigger,
        behaviors=behaviors,
        artifact=artifact,
        warnings=warnings,
        client=active,
        usage=usage,
        error=error,
    )
    out = dict(artifact)
    out["_metrics"] = metrics
    return out


def schedule_compile(
    level_name: str,
    level: Mapping[str, Any] | None,
    *,
    trigger: str = "load",
    client: Any = None,
) -> None:
    """Start a background compile. Returns immediately. Never raises into the request."""
    if not enabled():
        return
    try:
        behaviors = _behaviors_of(level)
        if not behaviors:
            return
        objects = _objects_of(level)
        digest = behaviors_sha256(behaviors)
        if cache.lookup(digest) is not None:
            started = time.perf_counter()
            artifact = cache.lookup(digest) or {}
            warnings = lint_compiled(artifact, behaviors, objects)
            _log_compile(
                cache_hit=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                digest=digest,
                level_name=level_name,
                trigger=trigger,
                behaviors=behaviors,
                artifact=artifact,
                warnings=warnings,
            )
            return

        can_call = client is not None or client_configured(compiler_provider())
        if not can_call:
            global _skip_logged
            if not _skip_logged:
                _skip_logged = True
                logger.info("behavior_dag compile skipped: no API key configured")
                log_event(
                    "compile",
                    level_name=level_name,
                    content_hash=digest,
                    trigger=trigger,
                    provider=compiler_provider(),
                    model=compiler_model(),
                    thinking=compiler_setting("THINKING").lower() not in ("off", "false", "0", "no"),
                    reasoning_effort=compiler_setting("REASONING_EFFORT") or None,
                    latency_ms=0.0,
                    cache_hit=False,
                    error="missing API key",
                    rule_count=len(behaviors),
                    always_on_count=len(behaviors),
                    conditional_count=0,
                    edge_count=0,
                    warning_count=0,
                    warnings=[],
                    **usage_fields(None),
                )
            return

        with _inflight_lock:
            existing = _inflight.get(digest)
            if existing is not None:
                return
            done = threading.Event()
            _inflight[digest] = done

        snapshot_behaviors = dict(behaviors)
        snapshot_objects = dict(objects)

        async def run() -> None:
            try:
                await compile_now(
                    snapshot_behaviors,
                    snapshot_objects,
                    client=client,
                    level_name=level_name,
                    trigger=trigger,
                )
            except Exception:
                logger.exception("behavior_dag compile failed for %s", level_name)
            finally:
                done.set()
                with _inflight_lock:
                    _inflight.pop(digest, None)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(run())
            return
        threading.Thread(
            target=lambda: asyncio.run(run()), name="behavior-dag-compile", daemon=True,
        ).start()
    except Exception:
        logger.exception("behavior_dag compile could not be scheduled")
