"""Whole-scene prompt-as-code analysis: ONE call over the full glossary and all rules.

Standalone experiment. Does not import or change the compiler's analysis units,
only reuses its model/reasoning defaults and the Celeris client. No cache.
Usage: PYTHONPATH=<repo>/python python whole_scene_check.py <level.json> <outdir> [runs]
Never prints environment values.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

from core.llm.celeris_client import CelerisClient, api_url_for_model
from core.llm.json_extract import parse_json_object
from core.llm.usage import cost_usd
from core.prompt_as_code.llm_check import default_model, default_reasoning

BUDGET_PER_RUN_USD = 0.08

INSTRUCTIONS = """You review a rule system written as a glossary of concepts plus rules.

Definitions:
- A concept has a definition, a role and invariants. An invariant is a statement that must always hold in the system.
- A rule has a contract (When, Prescribes) and a Text. A rule's own text is its only behavior. Concepts and invariants are documentation and are never part of any rule's text.
- Prescribes lists the concepts whose invariants that rule is responsible for. A rule that prescribes a concept is an owner of that concept's invariants. A concept no rule prescribes has no owner.
- When is the condition under which the rule applies.

Task 1. For EVERY invariant of EVERY concept, in the order given, return one verdict. Each invariant has an id like I7; answer with that id and do not copy the invariant text:
- "guaranteed": the rule texts and Whens, read literally, make the invariant hold.
- "violated": some rule sentence, read literally, permits or causes something the invariant forbids, or contradicts it.
- "not_covered": no rule sentence guarantees it and none contradicts it.
Support each verdict with verbatim quotes: the rule name and one exact sentence or clause copied from that rule's Text or When. Use the fewest and shortest quotes that suffice. Use no quote only for "not_covered". Also say whether an owner rule carries the invariant: owner_carries is true when at least one owner rule's own sentences guarantee it, false when it has owners but none of them guarantees it, and null when the concept has no owner.

Task 2. Separately, list every cross-rule loophole: a sentence that, read literally, permits something some invariant forbids, or that contradicts another rule. Give verbatim quotes for every sentence involved and name the rule of each quote. Do not repeat a Task 1 verdict that you already marked violated unless the loophole involves a second rule or sentence.

Rules for your answer:
- Judge only what is written. Do not assume behavior the text does not state.
- Every quote must be copied exactly, character for character, from the named rule's Text or When.
- Cover every invariant, even when it is guaranteed. Do not skip any.
- Be compact: your whole answer has a hard length limit. Use the keys below exactly, and leave why empty for a guaranteed invariant.
- Return one JSON object and nothing else, in this shape (v is G for guaranteed, V for violated, N for not_covered; carries is true, false or null as defined above; ev is a list of [rule name, verbatim quote] pairs):
{"invariants": [{"id": "I1", "v": "G", "carries": true, "ev": [["rule name", "verbatim sentence"]], "why": ""}],
 "loopholes": [{"quotes": [["rule name", "verbatim sentence"]], "invariant_id": "I3 or null", "why": "one short sentence"}]}
"""


def build_prompt(level: dict) -> str:
    glossary = level["Glossary"]
    behaviors = level["Behaviors"]
    contracts = level.get("RuleContracts", {})
    lines = [INSTRUCTIONS, "", "# Glossary"]
    counter = 0
    for name, entry in glossary.items():
        lines.append(f"## Concept: {name}")
        lines.append(f"Definition: {entry.get('definition', '')}")
        lines.append(f"Role: {entry.get('role', '')}")
        invariants = entry.get("invariants") or []
        lines.append("Invariants:" if invariants else "Invariants: (none)")
        for item in invariants:
            counter += 1
            lines.append(f"- [I{counter}] {item}")
        lines.append("")
    lines.append("# Rules")
    for name, text in behaviors.items():
        contract = contracts.get(name) or {}
        lines.append(f"## Rule: {name}")
        lines.append(f"When: {contract.get('When') or 'always'}")
        lines.append(f"Prescribes: {', '.join(contract.get('Prescribes') or []) or '(none)'}")
        lines.append("Text:")
        lines.append(str(text))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def verify(level: dict, parsed: dict) -> dict:
    behaviors = level["Behaviors"]
    contracts = level.get("RuleContracts", {})
    haystack = {n: f"{(contracts.get(n) or {}).get('When') or ''}\n{t}" for n, t in behaviors.items()}
    norm = lambda s: re.sub(r"\s+", " ", s).strip()
    stats = {"quotes": 0, "invalid": 0, "unknown_rule": 0, "invalid_list": []}

    def check(rule, quote, where):
        stats["quotes"] += 1
        text = haystack.get(rule)
        if text is None:
            stats["unknown_rule"] += 1; stats["invalid"] += 1
            stats["invalid_list"].append({"where": where, "rule": rule, "quote": quote, "why": "unknown rule"})
        elif quote not in text:
            stats["invalid"] += 1
            stats["invalid_list"].append({"where": where, "rule": rule, "quote": quote,
                                          "why": "whitespace-only difference" if norm(quote) in norm(text) else "not found"})

    for row in parsed.get("invariants") or []:
        for ev in row.get("ev") or []:
            if isinstance(ev, list) and len(ev) == 2:
                check(ev[0], str(ev[1]), f"invariant:{row.get('id')}")
            else:
                stats["invalid"] += 1; stats["invalid_list"].append({"where": row.get("id"), "why": "malformed ev"})
    for row in parsed.get("loopholes") or []:
        for ev in row.get("quotes") or []:
            if isinstance(ev, list) and len(ev) == 2:
                check(ev[0], str(ev[1]), "loophole")
            else:
                stats["invalid"] += 1; stats["invalid_list"].append({"where": "loophole", "why": "malformed quote"})
    expected = [f"I{n}" for n in range(1, sum(len(e.get("invariants") or []) for e in level["Glossary"].values()) + 1)]
    answered = [r.get("id") for r in parsed.get("invariants") or []]
    stats["expected_invariants"] = len(expected)
    stats["answered"] = len(set(answered) & set(expected))
    stats["missing"] = [e for e in expected if e not in answered]
    stats["duplicates_or_unknown"] = [a for a in answered if a not in expected or answered.count(a) > 1]
    return stats


async def main() -> int:
    level_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    runs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    out.mkdir(parents=True, exist_ok=True)
    level = json.loads(level_path.read_text(encoding="utf-8"))
    prompt = build_prompt(level)
    (out / "prompt.txt").write_text(prompt, encoding="utf-8")
    model, reasoning = default_model(), default_reasoning()
    # Same client class and model URL as analysis_client(); only the read timeout is longer.
    client = CelerisClient(api_url=api_url_for_model(model), default_model=model, timeout=900)
    # Default completion cap is 8192 tokens, reasoning included; the model maximum is 16384.
    client.max_tokens = 16384
    total = 0.0
    for n in range(1, runs + 1):
        started = time.perf_counter()
        err = ""
        try:
            result = await client.generate_with_usage(prompt, model=model, reasoning_effort=reasoning)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            result = None
        wall = round(time.perf_counter() - started, 1)
        row = {"run": n, "model": model, "reasoning": reasoning, "wall_s": wall, "error": err}
        if result is not None:
            u = result.usage
            row.update(input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                       reasoning_tokens=getattr(u, "reasoning_tokens", None),
                       cost_usd=cost_usd(u))
            (out / f"run{n}.raw.txt").write_text(result.text or "", encoding="utf-8")
            parsed = parse_json_object(result.text or "")
            row["parsed"] = isinstance(parsed, dict) and isinstance(parsed.get("invariants"), list)
            row["truncated"] = result.usage.output_tokens >= client.max_tokens
            if row["parsed"]:
                (out / f"run{n}.json").write_text(json.dumps(parsed, indent=1, ensure_ascii=False), encoding="utf-8")
                row["verify"] = verify(level, parsed)
            total += float(row.get("cost_usd") or 0)
        (out / f"run{n}.meta.json").write_text(json.dumps(row, indent=1, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({k: v for k, v in row.items() if k != "verify"}))
        if (row.get("cost_usd") or 0) > BUDGET_PER_RUN_USD:
            print("single run exceeded budget; stopping", file=sys.stderr)
            break
        if err:
            break
    await getattr(client, "close", lambda: asyncio.sleep(0))()
    print("total_usd", round(total, 6))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
