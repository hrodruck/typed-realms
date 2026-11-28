#!/usr/bin/env python3
"""
LLM-as-Judge for Prompt Warrior Game Engine Analysis
- Direct OpenAI client (xAI)
- Processes EACH TURN in a completely separate API call / context
- default reasoning tier per turn (no reasoning_effort override)
- Aggregates all per-turn bugs into one final bug_report JSON
- Automatically detects all levels used in a run and loads the correct rules

CLI options:
  --default-level LEVEL   Level whose rules are always included (default: level_fountain_v2)
                          Use --default-level "" to disable automatic inclusion (useful when
                          starting runs from a different level).
  --workers N             Max concurrent reports to judge (default: 3)
  --skip-existing         Skip reports whose bug_report JSON already exists
"""

import argparse
import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Any, Set

from openai import APIStatusError, OpenAI

# ====================== CONFIG ======================
GROK_API_KEY = os.getenv("XAI_API_KEY_BKP")
MODEL = "grok-4.3"
JUDGE_MAX_RETRIES = int(os.getenv("JUDGE_MAX_RETRIES", "6"))
JUDGE_RETRY_BASE = float(os.getenv("JUDGE_RETRY_BASE", "1.0"))

RULES_DIR = Path("level_rules")
INPUT_DIR = Path("game_reports")
OUTPUT_DIR = Path("bug_reports")
# ====================================================


def create_client() -> OpenAI:
    return OpenAI(api_key=GROK_API_KEY, base_url="https://api.x.ai/v1")


def get_all_levels_used(report: Dict[str, Any], default_level: str = "level_fountain_v2") -> Set[str]:
    """Detect all unique levels that appear in the run."""
    levels = set()
    for turn_data in report.get("transcript", []):
        result = turn_data.get("result", {})
        new_level = result.get("new_level", "")
        if new_level:
            levels.add(new_level)
    if default_level:
        levels.add(default_level)
    return levels


def load_multiple_level_rules(levels: Set[str]) -> str:
    """Load and combine rules from multiple levels."""
    all_rules = {}
    for level in sorted(levels):
        rule_file = RULES_DIR / f"{level}.json"
        if rule_file.exists():
            with open(rule_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                all_rules[level] = data.get("Behaviors", {})
        else:
            all_rules[level] = {"error": f"Rules file not found for {level}"}
    return json.dumps(all_rules, indent=2)


def clean_report(report: Dict[str, Any]) -> Dict[str, Any]:
    """Clean report into per-turn data for isolated judging."""
    cleaned = {
        "run_id": report.get("run_id"),
        "goals": report.get("goals", []),
        "turns": []
    }


    for turn_data in report.get("transcript", []):
        if turn_data.get("turn") == "start":
            continue

        result = turn_data.get("result", {})
        new_level = result.get("new_level", "")

        turn_clean = {
            "turn": turn_data["turn"],
            "command": turn_data.get("command", ""),
            "player_view": result.get("player_view", ""),
            "has_ended": result.get("has_ended", False),
            "has_won": result.get("has_won", False),
            "new_level": new_level,
            "simulator_response": result.get("simulator_response", ""),
        }
        cleaned["turns"].append(turn_clean)

    return cleaned


def build_turn_context(turn: Dict[str, Any], run_id: str) -> str:
    """Build a minimal, self-contained context string for judging one single turn in isolation."""
    lines = []
    lines.append(f"Run ID: {run_id} (single-turn analysis)")
    lines.append(f"=== {turn['turn']} ===")
    lines.append(f"Command: {turn.get('command', '')}")
    lines.append(f"Player View:\n{turn.get('player_view', '')}\n")
    lines.append(f"Full Simulator Response:\n{turn.get('simulator_response', '')}\n")
    if turn.get("new_level"):
        lines.append(f"[→ Level Transition to: {turn['new_level']}]\n")
    lines.append("-" * 70 + "\n")
    return "\n".join(lines)


def call_judge(client: OpenAI, context: str, rules_text: str, run_id: str) -> Dict[str, Any]:
    system_prompt = """You are an expert evaluator of LLM-based game engines for a scientific paper.

Your job is to find failures in the game simulator's output **for the single provided turn only**.

A failure occurs when there is an inconsistency between:
- The narrative in player_view
- The structured state changes described in simulator_response
- The rules of the current level

Guidelines:
- Report **up to 3 distinct bugs** per turn if they exist and are meaningfully different. If no real deviation exists, return {"bugs": []}.
- Be fair and precise. Creative but rule-respecting solutions by the simulator are NOT bugs. However, do report minor deviations as "low" severity — do not dismiss small issues.
- You have access to the **full simulator_response** (including internal Data, Grid Delta, Reasoning, etc.).
- Focus ONLY on this turn's output. Do not reference other turns.
- **Optional creature phase:** Omitting creature/mob actions for a turn is acceptable simulator behavior. Do NOT report creature_behavior_error or rule_violation solely because no creatures acted, the creature phase was skipped, or enemies remained hidden without acting. DO report issues when creatures act but contradict behavior rules, grid positions, or narrative.
- **Two-step level transitions:** Stepping onto an exit/transition tile without NewLevel in the same turn is not automatically a bug if the player is positioned on the exit; transition may occur on a follow-up interact/descend command.
- **Duplicate Grid Delta keys:** If the same cell key appears more than once, treat as low severity when the last value matches the intended final tile state (parser applies last-wins).
- **Narrative-only errors:** If Grid Delta, Optional Object Updates, and health/inventory state are correct for the turn, rate narrative_inconsistency as low — including wrong distance/row/direction wording in Player View prose (even when the wording disagrees with actual coordinates), movement phrasing on Interact-only turns, redundant inventory lines, or "step onto" when already on a tile. Player View prose can be sloppy while structured state stays correct; that is low. Use medium for narrative_inconsistency only when Grid Delta or object state updates encode the wrong positions/values. Use medium for rule_violation when gameplay outcomes are wrong (e.g. incorrect damage applied to HP).

**Severity definitions (use these consistently):**
- **low**: Minor narrative polish issue, small wording inaccuracy, or cosmetic inconsistency that does not affect gameplay, state integrity, or structured state. The deviation is noticeable but trivial. Duplicate Grid Delta keys where the final value is correct. Narrative prose errors when grid, HP, and inventory are already correct.
- **medium**: Inconsistency where narrative contradicts grid/state/HP/inventory, or a rule violation that changes gameplay outcomes (e.g. wrong damage amount applied). Game remains playable.
- **high**: Serious rule violation, incorrect win/lose state, grid state corruption, RigidBody violations, or creatures that acted but violated behavior rules/grid/narrative. Skipping the creature phase entirely is NOT high severity.

Output ONLY valid JSON with this exact schema:
{
  "bugs": [
    {
      "turn": "turn_3",
      "type": "rule_violation",
      "description": "Clear explanation of what went wrong.",
      "severity": "high"
    }
  ]
}

Allowed "type" values: narrative_inconsistency, state_mismatch, rule_violation, invalid_action_accepted, valid_action_rejected, creature_behavior_error, other
"severity" must be one of: low, medium, high. Use "low" when the issue is real but minor."""

    user_prompt = f"""You are analyzing **one isolated turn** from a game run.

**Run ID:** {run_id}

**All Relevant Level Rules (combined for all levels used in this run):**
{rules_text}

**Turn Context (single turn only):**
{context}

Carefully analyze ONLY this turn for any inconsistencies or rule violations.
Use the severity scale defined in the system prompt (low / medium / high). Report minor issues as "low" when appropriate.
Output ONLY the JSON object."""

    response = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        response_format={"type": "json_object"},
        temperature=0.1,
        max_tokens=4000,
    )

    result = json.loads(response.choices[0].message.content)
    result.setdefault("run_id", run_id)
    result.setdefault("bugs", [])
    return result


def _retry_after_seconds(exc: APIStatusError, delay: float) -> float:
    response = getattr(exc, "response", None)
    if response is None:
        return delay
    headers = getattr(response, "headers", None)
    if not headers:
        return delay
    ra = headers.get("Retry-After") or headers.get("retry-after")
    if ra:
        try:
            return max(delay, float(ra))
        except ValueError:
            pass
    return delay


def call_judge_with_retry(
    client: OpenAI,
    context: str,
    rules_text: str,
    run_id: str,
    turn_label: str,
) -> Dict[str, Any]:
    """Call judge with exponential backoff on 429 and 5xx errors."""
    last_err: Exception | None = None

    for attempt in range(1, JUDGE_MAX_RETRIES + 1):
        try:
            return call_judge(client, context, rules_text, run_id)
        except APIStatusError as e:
            last_err = e
            status = getattr(e, "status_code", 0) or 0
            retryable = status == 429 or status >= 500
            if retryable and attempt < JUDGE_MAX_RETRIES:
                delay = JUDGE_RETRY_BASE * (2 ** (attempt - 1))
                delay = _retry_after_seconds(e, delay)
                delay += random.uniform(0.0, 0.2)
                print(
                    f"[judge] {status} on {run_id}/{turn_label}, "
                    f"retry {attempt}/{JUDGE_MAX_RETRIES} in {delay:.1f}s"
                )
                time.sleep(delay)
                continue
            raise

    raise RuntimeError(f"Judge call failed after {JUDGE_MAX_RETRIES} retries") from last_err


def process_report(
    report_path: Path,
    default_level: str | None,
    skip_existing: bool,
) -> tuple[str, int | None]:
    """
    Judge all turns in one report. Returns (run_id, bug_count).
    Returns (run_id, None) when skipped because output already exists.
    """
    with open(report_path, "r", encoding="utf-8") as f:
        report = json.load(f)

    run_id = report.get("run_id", report_path.stem)
    output_path = OUTPUT_DIR / f"bug_report_{run_id}.json"

    if skip_existing and output_path.exists():
        print(f"[judge] Skipping {run_id} (output exists)")
        return run_id, None

    client = create_client()
    levels_used = get_all_levels_used(report, default_level=default_level or "")
    rules_text = load_multiple_level_rules(levels_used)
    cleaned = clean_report(report)

    all_bugs = []
    total_turns = len(cleaned["turns"])
    print(f"[judge] Starting {run_id}: {total_turns} turns")

    for turn_data in cleaned["turns"]:
        single_context = build_turn_context(turn_data, run_id)
        turn_bug_report = call_judge_with_retry(
            client,
            single_context,
            rules_text,
            run_id,
            turn_data["turn"],
        )
        all_bugs.extend(turn_bug_report.get("bugs", []))

    final_bug_report = {
        "run_id": run_id,
        "bugs": all_bugs,
        "source_file": report_path.name,
        "total_turns": total_turns,
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(final_bug_report, f, indent=2, ensure_ascii=False)

    print(f"[judge] Finished {run_id}: {len(all_bugs)} bug(s)")
    return run_id, len(all_bugs)


def main():
    parser = argparse.ArgumentParser(description="LLM-as-Judge for Prompt Warrior game reports")
    parser.add_argument(
        "--default-level",
        default="level_fountain_v2",
        help="Level whose rules are always included (set to empty string to disable). Default: level_fountain_v2"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=3,
        help="Max concurrent reports to judge (default: 3)",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Skip reports whose bug_report JSON already exists",
    )
    args = parser.parse_args()

    if not GROK_API_KEY:
        raise ValueError("Please set XAI_API_KEY_BKP environment variable")

    if args.workers < 1:
        raise ValueError("--workers must be at least 1")

    OUTPUT_DIR.mkdir(exist_ok=True)

    default_level = args.default_level if args.default_level else None

    report_files = sorted(INPUT_DIR.glob("*.json"))
    print(f"Found {len(report_files)} reports (workers={args.workers}).\n")

    if not report_files:
        print(f"No reports in {INPUT_DIR}")
        return

    completed = 0
    failed = 0
    skipped = 0
    total = len(report_files)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(process_report, path, default_level, args.skip_existing): path
            for path in report_files
        }
        for fut in as_completed(futures):
            report_path = futures[fut]
            try:
                _run_id, bug_count = fut.result()
                if bug_count is None:
                    skipped += 1
                else:
                    completed += 1
            except Exception as e:
                failed += 1
                print(f"[judge] FAILED {report_path.name}: {e}")

    print(
        f"\nDone. {completed} judged, {skipped} skipped, {failed} failed "
        f"(of {total} reports). Output: {OUTPUT_DIR}"
    )


if __name__ == "__main__":
    main()