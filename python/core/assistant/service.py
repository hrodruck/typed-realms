"""The level assistant: one designer request in, a short reply and at most one checked patch out.

Every Celeris call made here (the reply and any repair round) is charged to the shared daily
quota. Patches written by the assistant's own model get the structural checks but no separate
content-safety call (decided Nov 13, 2026); levels the designer loads or applies are still checked.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from core.llm.json_extract import extract_json_object as _extract_json_object
from core.api.level_validation import LevelStructureError
from core.levels.dungeon import DUNGEON_MAX_LEVELS, check_dungeon_change, dungeon_of
from core.levels.patch import (
    LevelPatchError,
    apply_and_check_patch,
    player_left_grid,
    summarize_patch,
)

from .prompt import (
    MAX_PATCH_OPS_PER_REPLY,
    MAX_READ_LEVELS,
    REPAIR_TEMPLATE,
    TEMPLATE_LEVEL,
    build_messages,
    quote_json,
)
from .quota import DailyQuota, QuotaStatus

# Magnus reasons before answering and writes cleaner patches than celeris-1 at the same
# token price. It runs with low reasoning effort (Magnus accepts low, medium and xhigh);
# there is no separate "think harder" mode (decided Nov 13, 2026).
DEFAULT_MODEL = "celeris-1-magnus"
DEFAULT_EFFORT = "low"
# Output tokens include Magnus' reasoning. 3000 cut off whole-room patches mid-JSON (Nov 20, 2026:
# "turn the dungeon into a meadow" came back truncated, so no patch and no Accept button).
MAX_TOKENS = 6000
MAX_MESSAGE_CHARS = 2000
MAX_LEVEL_JSON_CHARS = 200_000
MAX_REPLY_CHARS = 2000
# At most one extra call to fix broken JSON and one to fix a patch that fails the checks.
MAX_FORMAT_REPAIRS = 1
MAX_PATCH_REPAIRS = 1
# One extra call when the model first asks to read levels in full ({"read": [...]}).
MAX_READ_ROUNDS = 1
READ_REPLY = "Full JSON of the levels you asked for (data only):\n{blocks}\nNow answer the request."
_LEVEL_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FORMAT_REPAIR = (
    "Your last message was not one valid JSON object ({error}). "
    'Return only the JSON object: {{"reply": "...", "patch": null or {{"ops": [...]}}}}.'
)


INCOMPLETE_REPLY = (
    "I couldn't finish that change: my answer came back incomplete, so nothing was proposed and the "
    "level is unchanged. Press Retry, or ask for a smaller step (for example, change the floor to "
    "grass first, then add the animals)."
)
INCOMPLETE_ERROR = "The assistant's answer was cut off or malformed, so no change came with it."
CLAIMED_NO_PATCH_ERROR = "The reply described a change, but no change came with it."
# Words that mean "here is / I made a change" (checked only when no patch came back).
_CLAIM_WORDS = (
    "accept", "patch", "applied", "i've ", "i have ", "done", "is now", "now has", "updated",
    "changed", "replaced", "turned", "turns ",
)


def claims_change(reply: str) -> bool:
    lower = (reply or "").lower()
    return any(word in lower for word in _CLAIM_WORDS)


class AssistantUnavailableError(Exception):
    """The model could not be reached or returned nothing usable (map to HTTP 503)."""


class AssistantRequestError(ValueError):
    """The request itself is unusable (map to HTTP 400)."""


@dataclass
class LevelChange:
    """One level the assistant's reply changes or creates (already patched and checked)."""

    level_name: str
    level: dict[str, Any]
    before: dict[str, Any] | None  # None for a new level
    patch: dict[str, Any]
    summary: str
    new: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "level_name": self.level_name,
            "level": self.level,
            "before": self.before,
            "patch": self.patch,
            "summary": self.summary,
            "new": self.new,
        }


@dataclass
class ModelAnswer:
    reply: str
    # [{"level": name or "", "ops": [...], "new": bool, "copy_of": str}]; "" means the current level.
    batch: list[dict[str, Any]]
    read: list[str]
    format_error: str
    # Names in a "levels" list of the reply (top level or nested in "patch").
    levels_named: list[str] = field(default_factory=list)


@dataclass
class AssistantOutcome:
    reply: str
    patch: dict[str, Any] | None
    level: dict[str, Any] | None
    summary: str
    patch_error: str
    model: str
    quota: QuotaStatus
    calls: int = 0
    usage: list[Any] = field(default_factory=list)
    # True when the designer should simply ask again (cut-off answer, claimed change without patch).
    retry_suggested: bool = False
    # Raw model texts and the errors met on the way, for the debug call log only.
    raw_replies: list[str] = field(default_factory=list)
    format_error: str = ""
    cost_usd: float = 0.0
    # Shown to the designer when the reply named other or new levels but none came through.
    warning: str = ""
    # Every level the reply changes or creates, the current level first when it is one of them.
    changes: list[LevelChange] = field(default_factory=list)
    dungeon: list[str] = field(default_factory=list)


def assistant_effort() -> str:
    return os.getenv("LEVEL_ASSISTANT_EFFORT", "").strip() or DEFAULT_EFFORT


def assistant_model() -> str:
    return os.getenv("LEVEL_ASSISTANT_MODEL", "").strip() or DEFAULT_MODEL


# Top-level keys of an assistant answer; a decoded dict with none of them is an inner object.
_ASSISTANT_KEYS = frozenset({"reply", "patch", "levels", "read", "ops"})

_REPLY_FIELD = re.compile(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)"', re.S)


def _salvage_reply(raw: str) -> str:
    """Best-effort reply text from a broken JSON answer, or the raw text if it is not JSON."""
    if not raw.lstrip().startswith(("{", "```")):
        return raw
    match = _REPLY_FIELD.search(raw)
    if not match:
        return "Sorry, I could not put together an answer. Please try again."
    try:
        return json.loads(f'"{match.group(1)}"', strict=False)
    except json.JSONDecodeError:
        return match.group(1)


def _as_ops_patch(patch: Any) -> dict[str, Any] | None:
    if patch is None:
        return None
    if isinstance(patch, list):
        return {"ops": patch} if patch else None
    if not isinstance(patch, dict):
        return None
    if not patch.get("ops"):
        for alt in ("operations", "changes"):
            if isinstance(patch.get(alt), list):
                return {"ops": patch[alt]} if patch[alt] else None
    return {"ops": patch["ops"]} if isinstance(patch.get("ops"), list) and patch["ops"] else None


def parse_model_answer(text: str) -> ModelAnswer:
    """Read {"reply", "patch", "levels", "read"} from the model.

    On a format error the reply is salvaged from the text and nothing else is kept.
    """
    raw = (text or "").strip()
    try:
        data = json.loads(_extract_json_object(raw), strict=False)
    except (json.JSONDecodeError, ValueError) as e:
        reply = _salvage_reply(raw) or "Sorry, I could not put together an answer. Please try again."
        return ModelAnswer(_clip_reply(reply), [], [], str(e) or "invalid JSON")
    if not isinstance(data, dict):
        return ModelAnswer(_clip_reply(_salvage_reply(raw)), [], [], "not a JSON object")
    if not _ASSISTANT_KEYS.intersection(data):
        # The outer object failed to decode (e.g. a stray extra '}') and the extractor fell back
        # to an inner object such as a single patch op. Treat it as malformed so the format
        # repair round runs instead of silently dropping the reply and the patch.
        return ModelAnswer(
            _clip_reply(_salvage_reply(raw)), [], [], "outer JSON object is malformed or is not an assistant answer"
        )
    reply = data.get("reply")
    reply = reply if isinstance(reply, str) else ""
    batch: list[dict[str, Any]] = []
    patch = data.get("patch")
    if patch is None and isinstance(data.get("ops"), list):
        patch = data["ops"]
    # Some replies nest "levels" inside "patch"; accept it there too.
    nested_levels = patch.get("levels") if isinstance(patch, dict) else None
    patch = _as_ops_patch(patch)
    if patch:
        batch.append({"level": "", "ops": patch["ops"], "new": False, "copy_of": ""})
    levels = data.get("levels")
    if not isinstance(levels, list) and isinstance(nested_levels, list):
        levels = nested_levels
    levels_named = [
        str(item.get("level") or item.get("name") or "").strip()
        for item in (levels if isinstance(levels, list) else []) if isinstance(item, dict)
    ]
    if isinstance(levels, list):
        for item in levels:
            if not isinstance(item, dict):
                continue
            ops = _as_ops_patch(item.get("patch", item))
            if ops is None and not item.get("new"):
                continue
            batch.append({
                "level": str(item.get("level") or item.get("name") or "").strip(),
                "ops": (ops or {"ops": []})["ops"],
                "new": bool(item.get("new")),
                "copy_of": str(item.get("copy_of") or "").strip(),
            })
    read = data.get("read")
    read = [str(n).strip() for n in read if str(n).strip()] if isinstance(read, list) else []
    if not reply.strip():
        reply = "Here is a change for this level." if batch else ("" if read else "Sorry, I could not put together an answer.")
    return ModelAnswer(_clip_reply(reply), batch, read, "", levels_named)


def parse_model_reply(text: str) -> tuple[str, dict[str, Any] | None, str]:
    """(reply, current-level patch or None, format error); see parse_model_answer."""
    answer = parse_model_answer(text)
    patch = next(({"ops": b["ops"]} for b in answer.batch if not b["level"]), None)
    reply = answer.reply or "Sorry, I could not put together an answer."
    return reply, patch, answer.format_error


def _clip_reply(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_REPLY_CHARS else text[: MAX_REPLY_CHARS - 3].rstrip() + "..."


async def _check_patch(level: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Apply the model's patch with the structural checks only (no content-safety call)."""
    ops = patch.get("ops")
    if isinstance(ops, list) and len(ops) > MAX_PATCH_OPS_PER_REPLY:
        raise LevelPatchError(f"Too many ops ({len(ops)}); at most {MAX_PATCH_OPS_PER_REPLY} per reply.")
    patched = await apply_and_check_patch(level, patch, moderate=False)
    if player_left_grid(level, patched):
        raise LevelStructureError("PlayerBody must stay on the Grid exactly once.")
    return patched


def _strip_name(level: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in copy.deepcopy(level).items() if k != "level_name"}


async def _check_batch(
    *,
    current_name: str,
    current: dict[str, Any],
    batch: list[dict[str, Any]],
    known: dict[str, dict[str, Any]],
    template: dict[str, Any] | None,
) -> list[LevelChange]:
    """Apply every change in a reply to copies and check them together (all or nothing).

    `known` holds every level by name (published, then the designer's library, then `current`).
    Raises LevelPatchError or LevelStructureError with a message meant for the model.
    """
    dungeon = dungeon_of(current_name, known) if current_name else set()
    lower_names = {n.lower(): n for n in known}
    seen: set[str] = set()
    changes: list[LevelChange] = []
    for item in batch:
        name = item["level"] or current_name
        is_current = not item["level"] or item["level"] == current_name
        label = f"Level '{name}'" if name else "The current level"
        if name and name.lower() in seen:
            raise LevelPatchError(f"{label} appears twice; put all its ops in one entry.")
        if name:
            seen.add(name.lower())
        ops = item["ops"]
        if any(
            isinstance(op, dict) and op.get("op") == "set_field" and op.get("field") == "Entrypoint"
            and op.get("value") is not False
            for op in ops
        ):
            raise LevelPatchError(f"{label}: never set Entrypoint; the designer decides the entry level.")
        if item["new"] and not is_current:
            if not _LEVEL_NAME.match(name):
                raise LevelPatchError(f"New level name '{name}' must be 1-64 letters, digits or underscores.")
            clash = lower_names.get(name.lower())
            if clash:
                hint = " To edit it, drop \"new\"." if clash in dungeon else ""
                raise LevelPatchError(f"A level named '{clash}' already exists; pick another name.{hint}")
            source_name = item["copy_of"] or TEMPLATE_LEVEL
            if item["copy_of"] and item["copy_of"] not in dungeon:
                raise LevelPatchError(f"copy_of '{item['copy_of']}' must be a level of this dungeon.")
            source = current if source_name == current_name else (known.get(source_name) if item["copy_of"] else template)
            if not isinstance(source, dict):
                raise LevelPatchError("The level template is not available; copy a dungeon level with copy_of.")
            base = _strip_name(source)
            base["Entrypoint"] = False
            before = None
        elif is_current:
            base = _strip_name(current)
            before = None if not current_name else _strip_name(current)
        else:
            if name not in known:
                raise LevelPatchError(f"Unknown level '{name}'. To create it, add \"new\": true.")
            if name not in dungeon:
                raise LevelPatchError(f"Level '{name}' is not in this dungeon; only linked levels can be edited.")
            base = _strip_name(known[name])
            before = _strip_name(known[name])
        if not current_name and not is_current:
            raise LevelPatchError("Name the current level before changing other levels.")
        patch = {"ops": ops}
        try:
            patched = await _check_patch(base, patch) if ops else base
        except (LevelPatchError, LevelStructureError) as e:
            raise type(e)(f"{label}: {e}") from e
        if item["new"] and not is_current:
            patched["Entrypoint"] = False
        changes.append(LevelChange(
            level_name=name,
            level=patched,
            before=before,
            patch=patch,
            summary=("New level: " if item["new"] and not is_current else "") + (summarize_patch(patch) if ops else "copy"),
            new=bool(item["new"]) and not is_current,
        ))

    if current_name and any(c.level_name != current_name for c in changes):
        after = dict(known)
        for change in changes:
            after[change.level_name] = change.level
        linked = dungeon_of(current_name, after)
        for change in changes:
            if change.new and change.level_name not in linked:
                raise LevelPatchError(
                    f"New level '{change.level_name}' is not linked to this dungeon: add an exit rule in one of "
                    f"its levels that names '{change.level_name}' exactly."
                )
        problems = check_dungeon_change([current_name, *(c.level_name for c in changes)], known, after)
        if problems:
            raise LevelPatchError(" ".join(problems))
    elif current_name:
        after = dict(known)
        after[current_name] = changes[0].level
        problems = check_dungeon_change([current_name], known, after)
        if problems:
            raise LevelPatchError(" ".join(problems))
    changes.sort(key=lambda c: c.level_name != current_name)
    return changes


async def run_assistant(
    *,
    message: str,
    level: dict[str, Any],
    history: Iterable[Mapping[str, Any]] | None,
    published: Mapping[str, Mapping[str, Any]],
    library: Mapping[str, Mapping[str, Any]],
    quota: DailyQuota,
    client_for_model: Callable[[str], Any],
) -> AssistantOutcome:
    """Answer one designer request. Raises QuotaExhaustedError before any call when the
    shared budget is used up, AssistantRequestError for bad input, and
    AssistantUnavailableError when the model cannot be reached.

    A reply may change several levels of the current level's dungeon and create new ones; the
    changes are checked together and come back all together or not at all (`changes`)."""
    message = (message or "").strip()
    if not message:
        raise AssistantRequestError("Message is empty.")
    if len(message) > MAX_MESSAGE_CHARS:
        raise AssistantRequestError(f"Message is too long (max {MAX_MESSAGE_CHARS} characters).")
    if not isinstance(level, dict):
        raise AssistantRequestError("Level must be a JSON object.")
    if len(json.dumps(level, ensure_ascii=False)) > MAX_LEVEL_JSON_CHARS:
        raise AssistantRequestError("Level is too large for the assistant.")

    quota.check()
    model = assistant_model()
    max_tokens = MAX_TOKENS
    extra = {"reasoning_effort": assistant_effort()}
    level_name = str(level.get("level_name") or "")
    level_for_model = {k: v for k, v in level.items() if k != "level_name"}
    known: dict[str, dict[str, Any]] = {}
    for source in (published, library):
        for name, data in source.items():
            if name and isinstance(data, Mapping):
                known[str(name)] = dict(data)
    template = known.get(TEMPLATE_LEVEL)
    if level_name:
        known[level_name] = level_for_model
    dungeon = sorted(dungeon_of(level_name, known)) if level_name else []
    messages = build_messages(
        message=message,
        level=level_for_model,
        level_name=level_name,
        history=history,
        published=published,
        library=library,
    )
    try:
        client = client_for_model(model)
    except Exception as e:
        raise AssistantUnavailableError(f"{type(e).__name__}") from e
    usage_log: list[Any] = []
    raw_replies: list[str] = []
    cost = 0.0
    calls = 0

    async def ask(msgs: list[dict[str, str]]) -> str:
        nonlocal calls, cost
        try:
            result = await client.generate_with_usage(
                "", model=model, messages=msgs, max_tokens=max_tokens, **extra
            )
        except Exception as e:
            raise AssistantUnavailableError(f"{type(e).__name__}") from e
        calls += 1
        usage_log.append(result.usage)
        raw_replies.append(result.text or "")
        try:
            cost += float(quota.cost(result.usage))
        except Exception:
            pass
        quota.record(result.usage)
        try:
            from core.logging.llm_interactions import record_paid_call

            record_paid_call(
                source="level_assistant",
                model=model,
                usage=result.usage,
                provider=getattr(client, "provider", None),
            )
        except Exception:
            pass
        return result.text

    raw = await ask(messages)
    answer = parse_model_answer(raw)

    if MAX_FORMAT_REPAIRS and answer.format_error and raw.lstrip().startswith(("{", "```")) and not quota.status().exhausted:
        messages = messages + [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": FORMAT_REPAIR.format(error=answer.format_error)},
        ]
        raw = await ask(messages)
        answer = parse_model_answer(raw)

    # The model may first ask for levels in full (dungeon levels or the template).
    readable = set(dungeon) | ({TEMPLATE_LEVEL} if template else set())
    reads = 0
    while answer.read and not answer.batch and reads < MAX_READ_ROUNDS and not quota.status().exhausted:
        reads += 1
        names = [n for n in dict.fromkeys(answer.read) if n in readable][:MAX_READ_LEVELS]
        blocks = "\n".join(
            f'<level name="{n}">{quote_json(level_for_model if n == level_name else known[n])}</level>' for n in names
        ) or "(none of those levels are in this dungeon)"
        messages = messages + [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": READ_REPLY.format(blocks=blocks)},
        ]
        raw = await ask(messages)
        answer = parse_model_answer(raw)
    reply = answer.reply or "Sorry, I could not put together an answer."
    format_error = answer.format_error
    batch = answer.batch
    changes: list[LevelChange] = []
    patch_error = ""

    patch_repairs = 0
    while batch:
        try:
            changes = await _check_batch(
                current_name=level_name, current=level_for_model, batch=batch, known=known, template=template
            )
            patch_error = ""
            break
        except (LevelPatchError, LevelStructureError) as e:
            patch_error = f"The proposed change failed the level checks: {e}"
            if patch_repairs >= MAX_PATCH_REPAIRS or quota.status().exhausted:
                batch = []
                break
            patch_repairs += 1
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": REPAIR_TEMPLATE.format(error=e)},
            ]
            raw = await ask(messages)
            new_answer = parse_model_answer(raw)
            batch = new_answer.batch
            if batch:
                reply = new_answer.reply or reply

    retry_suggested = False
    if not batch:
        changes = []
        if format_error and not patch_error and raw.lstrip().startswith(("{", "```")):
            # Cut off (e.g. hit max_tokens) or malformed even after the repair round: never pass on a
            # salvaged reply that says "Accept to apply it" when there is nothing to accept.
            patch_error = INCOMPLETE_ERROR
            reply = INCOMPLETE_REPLY
            retry_suggested = True
        elif not patch_error and claims_change(reply):
            patch_error = CLAIMED_NO_PATCH_ERROR
            retry_suggested = True
            reply = _clip_reply(f"{reply}\n\n({patch_error} Nothing was changed. Press Retry to ask again.)")
        elif patch_error:
            retry_suggested = True
            reply = _clip_reply(f"{reply}\n\n({patch_error})")

    for change in changes:
        if change.level_name:
            change.level["level_name"] = change.level_name
    current_change = next((c for c in changes if c.level_name == level_name), None)
    patched = current_change.level if current_change else None
    patch = current_change.patch if current_change else None
    if not level_name and changes:
        patched, patch = changes[0].level, changes[0].patch
    summary = "; ".join(
        (c.summary if c.level_name == level_name else f"{c.level_name}: {c.summary}") for c in changes
    )
    warning = ""
    named_others = [n for n in answer.levels_named if n and n != level_name]
    if named_others and not any(c.level_name and c.level_name != level_name for c in changes):
        warning = (
            "The reply included changes to other or new levels (" + ", ".join(dict.fromkeys(named_others))
            + "), but none of them came through. Only the change to this level is shown; ask again if you need the others."
        )

    return AssistantOutcome(
        reply=reply,
        patch=patch,
        level=patched,
        summary=summary[:200],
        patch_error=patch_error,
        model=model,
        quota=quota.status(),
        calls=calls,
        usage=usage_log,
        retry_suggested=retry_suggested,
        raw_replies=raw_replies,
        format_error=format_error,
        cost_usd=cost,
        warning=warning,
        changes=changes,
        dungeon=sorted(set(dungeon) | {c.level_name for c in changes if c.new}),
    )
