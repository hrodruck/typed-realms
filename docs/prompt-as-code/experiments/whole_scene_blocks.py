"""Whole-scene analysis split into invariant blocks.

Standalone experiment. Does not change the compiler. Every block still
receives the full glossary and all rules, and answers only for its slice
of invariants. A concept's invariants stay in one block. No cache: any
edit of the scene would invalidate every block.

Usage:
  PYTHONPATH=<repo>/python python whole_scene_blocks.py <level.json> <outdir> [samples]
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

BUDGET_TOTAL_USD = 0.12
OUTPUT_CAP = 16384
TARGET_FRACTION = 0.60  # stay at or under 60% of the model output cap
# Packing target: keep a concept together, fill each block up to this many
# invariants. 14 yields four even blocks on this level (13, 14, 14, 14).
# Justification is written into the report after the runs, from measured
# output-token use.
MAX_INVARIANTS_PER_BLOCK = 14

INSTRUCTIONS = """You review a rule system written as a glossary of concepts plus rules.

Definitions:
- A concept has a definition, a role and invariants. An invariant is a statement that must always hold in the system.
- A rule has a contract (When, Prescribes) and a Text. A rule's own text is its only behavior. Concepts and invariants are documentation and are never part of any rule's text.
- Prescribes lists the concepts whose invariants that rule is responsible for. A rule that prescribes a concept is an owner of that concept's invariants. A concept no rule prescribes has no owner.
- When is the condition under which the rule applies.

This call is one block of a larger review. The glossary and rules below are the full system. Answer only for the invariants listed under "Invariants in this block". Do not give a verdict for any other invariant.

Task 1. For EVERY invariant in this block, in the order given, return one verdict. Each invariant has an id like I7; answer with that id and do not copy the invariant text:
- "guaranteed": the rule texts and Whens, read literally, make the invariant hold.
- "violated": some rule sentence, read literally, permits or causes something the invariant forbids, or contradicts it.
- "not_covered": no rule sentence guarantees it and none contradicts it.
Support each verdict with verbatim quotes: the rule name and one exact sentence or clause copied from that rule's Text or When. Use the fewest and shortest quotes that suffice. Use no quote only for "not_covered". Also say whether an owner rule carries the invariant: owner_carries is true when at least one owner rule's own sentences guarantee it, false when it has owners but none of them guarantees it, and null when the concept has no owner.

Task 2. List every cross-rule loophole that involves at least one invariant in this block: a sentence that, read literally, permits something one of this block's invariants forbids, or that contradicts another rule in a way that bears on one of this block's invariants. Give verbatim quotes for every sentence involved and name the rule of each quote. Do not repeat a Task 1 verdict that you already marked violated unless the loophole involves a second rule or sentence. Do not report a loophole that only concerns an invariant outside this block.

Task 3, only when the instructions say this block also checks rules-only contradictions: list contradictions between two or more rules that are not tied to any invariant in the glossary. If this block is not asked to do Task 3, omit the field or return an empty list.

Rules for your answer:
- Judge only what is written. Do not assume behavior the text does not state.
- Every quote must be copied exactly, character for character, from the named rule's Text or When.
- Cover every invariant in this block, even when it is guaranteed. Do not skip any, and do not add any outside the block.
- Be compact: your whole answer has a hard length limit. Use the keys below exactly, and leave why empty for a guaranteed invariant.
- Return one JSON object and nothing else, in this shape (v is G for guaranteed, V for violated, N for not_covered; carries is true, false or null as defined above; ev is a list of [rule name, verbatim quote] pairs):
{"invariants": [{"id": "I1", "v": "G", "carries": true, "ev": [["rule name", "verbatim sentence"]], "why": ""}],
 "loopholes": [{"quotes": [["rule name", "verbatim sentence"]], "invariant_id": "I3 or null", "why": "one short sentence"}],
 "rules_only": [{"quotes": [["rule name", "verbatim sentence"]], "why": "one short sentence"}]}
"""


def glossary_items(level: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """(concept, [(id, invariant), ...]) in glossary order. Ids are I1..In."""
    items: list[tuple[str, list[tuple[str, str]]]] = []
    counter = 0
    for name, entry in (level.get("Glossary") or {}).items():
        rows: list[tuple[str, str]] = []
        for item in entry.get("invariants") or []:
            counter += 1
            rows.append((f"I{counter}", item))
        items.append((name, rows))
    return items


def pack_blocks(items: list[tuple[str, list[tuple[str, str]]]], limit: int) -> list[dict]:
    """Pack concepts in glossary order. Never split a concept across blocks.

    A concept whose invariant count is already over the limit gets its own block.
    """
    blocks: list[dict] = []
    current: list[tuple[str, list[tuple[str, str]]]] = []
    total = 0
    for name, rows in items:
        count = len(rows)
        if current and total + count > limit:
            blocks.append(_block(len(blocks) + 1, current))
            current, total = [], 0
        current.append((name, rows))
        total += count
    if current:
        blocks.append(_block(len(blocks) + 1, current))
    return blocks


def _block(index: int, current: list[tuple[str, list[tuple[str, str]]]]) -> dict:
    ids = [iid for _name, rows in current for iid, _text in rows]
    return {
        "index": index,
        "concepts": [name for name, _rows in current],
        "ids": ids,
        "count": len(ids),
        "items": current,
    }


def scene_body(level: dict, items: list[tuple[str, list[tuple[str, str]]]]) -> str:
    glossary = level["Glossary"]
    behaviors = level["Behaviors"]
    contracts = level.get("RuleContracts", {})
    lines = ["# Glossary"]
    for name, rows in items:
        entry = glossary[name]
        lines.append(f"## Concept: {name}")
        lines.append(f"Definition: {entry.get('definition', '')}")
        lines.append(f"Role: {entry.get('role', '')}")
        lines.append("Invariants:" if rows else "Invariants: (none)")
        for iid, text in rows:
            lines.append(f"- [{iid}] {text}")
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


def build_prompt(level: dict, block: dict, items: list[tuple[str, list[tuple[str, str]]]], *, rules_only: bool) -> str:
    ids = ", ".join(block["ids"])
    concepts = ", ".join(block["concepts"])
    scope = [
        "",
        f"Invariants in this block ({block['count']}): {ids}.",
        f"Concepts in this block: {concepts}.",
    ]
    if rules_only:
        scope.append(
            "This block also does Task 3: report contradictions between rules that are not tied to any invariant."
        )
    else:
        scope.append("This block does not do Task 3. Return \"rules_only\": [].")
    return INSTRUCTIONS + "\n".join(scope) + "\n\n" + scene_body(level, items)


def verify_block(level: dict, parsed: dict, expected_ids: list[str]) -> dict:
    behaviors = level["Behaviors"]
    contracts = level.get("RuleContracts", {})
    haystack = {n: f"{(contracts.get(n) or {}).get('When') or ''}\n{t}" for n, t in behaviors.items()}

    def norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip()

    stats: dict = {"quotes": 0, "invalid": 0, "unknown_rule": 0, "invalid_list": []}

    def check(rule, quote, where):
        stats["quotes"] += 1
        text = haystack.get(rule)
        if text is None:
            stats["unknown_rule"] += 1
            stats["invalid"] += 1
            stats["invalid_list"].append({"where": where, "rule": rule, "quote": quote, "why": "unknown rule"})
        elif quote not in text:
            stats["invalid"] += 1
            stats["invalid_list"].append({
                "where": where, "rule": rule, "quote": quote,
                "why": "whitespace-only difference" if norm(quote) in norm(text) else "not found",
            })

    for row in parsed.get("invariants") or []:
        for ev in row.get("ev") or []:
            if isinstance(ev, list) and len(ev) == 2:
                check(ev[0], str(ev[1]), f"invariant:{row.get('id')}")
            else:
                stats["invalid"] += 1
                stats["invalid_list"].append({"where": row.get("id"), "why": "malformed ev"})
    for key in ("loopholes", "rules_only"):
        for row in parsed.get(key) or []:
            for ev in row.get("quotes") or []:
                if isinstance(ev, list) and len(ev) == 2:
                    check(ev[0], str(ev[1]), key)
                else:
                    stats["invalid"] += 1
                    stats["invalid_list"].append({"where": key, "why": "malformed quote"})
    answered = [r.get("id") for r in parsed.get("invariants") or []]
    stats["expected_invariants"] = len(expected_ids)
    stats["answered"] = len(set(answered) & set(expected_ids))
    stats["missing"] = [e for e in expected_ids if e not in answered]
    stats["outside_block"] = [a for a in answered if a not in expected_ids]
    stats["duplicates_or_unknown"] = [a for a in answered if a not in expected_ids or answered.count(a) > 1]
    return stats


def quote_key(quotes) -> tuple:
    """Canonical (rule, quote) set, order-independent, for dedup."""
    pairs = []
    for ev in quotes or []:
        if isinstance(ev, list) and len(ev) == 2:
            pairs.append((str(ev[0]), str(ev[1])))
    return tuple(sorted(set(pairs)))


def merge_sample(blocks: list[dict]) -> dict:
    invariants: dict[str, dict] = {}
    loopholes: list[dict] = []
    seen_loop: set[tuple] = set()
    rules_only: list[dict] = []
    seen_rules: set[tuple] = set()
    for block in blocks:
        parsed = block.get("parsed_obj") or {}
        for row in parsed.get("invariants") or []:
            iid = row.get("id")
            if isinstance(iid, str) and iid not in invariants:
                invariants[iid] = row
        for row in parsed.get("loopholes") or []:
            key = quote_key(row.get("quotes"))
            if key and key not in seen_loop:
                seen_loop.add(key)
                loopholes.append(row)
        for row in parsed.get("rules_only") or []:
            key = quote_key(row.get("quotes"))
            if key and key not in seen_rules:
                seen_rules.add(key)
                rules_only.append(row)
    return {"invariants": [invariants[k] for k in sorted(invariants, key=lambda s: int(s[1:]))],
            "loopholes": loopholes, "rules_only": rules_only}


async def one_block(client, prompt: str, model: str, reasoning: str, out: Path, sample: int, block: dict) -> dict:
    started = time.perf_counter()
    err = ""
    result = None
    try:
        result = await client.generate_with_usage(prompt, model=model, reasoning_effort=reasoning)
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
    wall = round(time.perf_counter() - started, 1)
    row: dict = {
        "sample": sample, "block": block["index"], "ids": block["ids"],
        "concepts": block["concepts"], "count": block["count"],
        "model": model, "reasoning": reasoning, "wall_s": wall, "error": err,
    }
    stem = f"sample{sample}_block{block['index']}"
    (out / f"{stem}.prompt.txt").write_text(prompt, encoding="utf-8")
    if result is not None:
        u = result.usage
        row.update(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            reasoning_tokens=getattr(u, "reasoning_tokens", None),
            cost_usd=cost_usd(u),
            cap_frac=round(u.output_tokens / OUTPUT_CAP, 3),
            truncated=u.output_tokens >= OUTPUT_CAP,
        )
        (out / f"{stem}.raw.txt").write_text(result.text or "", encoding="utf-8")
        parsed = parse_json_object(result.text or "")
        ok = isinstance(parsed, dict) and isinstance(parsed.get("invariants"), list)
        row["parsed"] = ok
        if ok:
            (out / f"{stem}.json").write_text(json.dumps(parsed, indent=1, ensure_ascii=False), encoding="utf-8")
            row["verify"] = verify_block(json.loads((out / "03_chess_develop.json").read_text()), parsed, block["ids"])
            row["parsed_obj"] = parsed
    (out / f"{stem}.meta.json").write_text(
        json.dumps({k: v for k, v in row.items() if k != "parsed_obj"}, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({k: v for k, v in row.items() if k not in ("verify", "parsed_obj", "ids", "concepts")}))
    return row


async def main() -> int:
    level_path, out = Path(sys.argv[1]), Path(sys.argv[2])
    samples = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    out.mkdir(parents=True, exist_ok=True)
    level = json.loads(level_path.read_text(encoding="utf-8"))
    (out / "03_chess_develop.json").write_text(json.dumps(level, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    items = glossary_items(level)
    blocks = pack_blocks(items, MAX_INVARIANTS_PER_BLOCK)
    # Task 3 (rules-only contradictions) lives in the last block only, so it
    # is not repeated N times and is not mixed into every invariant slice.
    plan = {
        "max_invariants_per_block": MAX_INVARIANTS_PER_BLOCK,
        "output_cap": OUTPUT_CAP,
        "target_fraction": TARGET_FRACTION,
        "block_count": len(blocks),
        "blocks": [
            {"index": b["index"], "count": b["count"], "ids": b["ids"], "concepts": b["concepts"],
             "rules_only": b["index"] == len(blocks)}
            for b in blocks
        ],
    }
    (out / "blocks.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    # Save a representative prompt (block 1, no Task 3) and the last-block prompt.
    (out / "prompt_instructions.txt").write_text(INSTRUCTIONS, encoding="utf-8")
    (out / "prompt_block1.txt").write_text(build_prompt(level, blocks[0], items, rules_only=False), encoding="utf-8")
    (out / f"prompt_block{len(blocks)}.txt").write_text(
        build_prompt(level, blocks[-1], items, rules_only=True), encoding="utf-8"
    )

    model, reasoning = default_model(), default_reasoning()
    client = CelerisClient(api_url=api_url_for_model(model), default_model=model, timeout=900)
    client.max_tokens = OUTPUT_CAP
    spent = 0.0
    summary: dict = {"samples": [], "spent_usd": 0.0, "stopped": ""}
    for s in range(1, samples + 1):
        started = time.perf_counter()
        tasks = [
            one_block(
                client,
                build_prompt(level, block, items, rules_only=(block["index"] == len(blocks))),
                model, reasoning, out, s, block,
            )
            for block in blocks
        ]
        rows = await asyncio.gather(*tasks)
        wall = round(time.perf_counter() - started, 1)
        cost = sum(float(r.get("cost_usd") or 0) for r in rows)
        spent += cost
        errors = [r for r in rows if r.get("error")]
        merged = merge_sample(rows)
        verify_all = {
            "quotes": 0, "invalid": 0, "unknown_rule": 0, "invalid_list": [],
            "expected_invariants": sum(len(rows_) for _n, rows_ in items),
        }
        # Re-verify the merged object against the whole level.
        all_ids = [iid for _n, rows_ in items for iid, _t in rows_]
        v = verify_block(level, merged, all_ids)
        (out / f"sample{s}.json").write_text(json.dumps(merged, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        sample_meta = {
            "sample": s, "wall_s": wall,
            "input_tokens": sum(int(r.get("input_tokens") or 0) for r in rows),
            "output_tokens": sum(int(r.get("output_tokens") or 0) for r in rows),
            "reasoning_tokens": sum(int(r.get("reasoning_tokens") or 0) for r in rows),
            "cost_usd": cost,
            "cap_frac_max": max((r.get("cap_frac") or 0) for r in rows),
            "truncated": any(r.get("truncated") for r in rows),
            "errors": [r["error"] for r in errors],
            "verify": v,
            "blocks": [{k: r[k] for k in r if k not in ("parsed_obj",)} for r in rows],
        }
        (out / f"sample{s}.meta.json").write_text(json.dumps(sample_meta, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        summary["samples"].append({k: sample_meta[k] for k in sample_meta if k not in ("blocks", "verify")})
        print(json.dumps({"sample": s, "wall_s": wall, "cost_usd": cost, "spent_usd": round(spent, 6),
                          "answered": v["answered"], "invalid": v["invalid"], "errors": len(errors)}))
        if spent > BUDGET_TOTAL_USD:
            summary["stopped"] = "total budget exceeded"
            print("total budget exceeded; stopping", file=sys.stderr)
            break
        if errors:
            summary["stopped"] = "block error"
            break
        over = [r for r in rows if (r.get("cost_usd") or 0) > 0.05]
        if over:
            # Soft guard: one block should stay well under the old $0.08 single-run cap.
            pass
    summary["spent_usd"] = spent
    (out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    close = getattr(client, "close", None)
    if close is not None:
        await close()
    print("total_usd", round(spent, 6))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
