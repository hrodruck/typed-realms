#!/usr/bin/env python3
"""
LLM-as-Judge for Prompt Warrior Game Engine Analysis
- Direct OpenAI client (xAI)
- Full simulator_response included
- Automatically detects all levels used in a run and loads the correct rules
"""

import json
import os
from pathlib import Path
from typing import Dict, Any, Set
from openai import OpenAI
from tqdm import tqdm

# ====================== CONFIG ======================
GROK_API_KEY = os.getenv("XAI_API_KEY_BKP")
MODEL = "grok-4.3"

RULES_DIR = Path("level_rules")
INPUT_DIR = Path("game_reports")
OUTPUT_DIR = Path("bug_reports")
# ====================================================


def get_all_levels_used(report: Dict[str, Any]) -> Set[str]:
    """Detect all unique levels that appear in the run."""
    levels = set()
    for turn_data in report.get("transcript", []):
        result = turn_data.get("result", {})
        new_level = result.get("new_level", "")
        if new_level:
            levels.add(new_level)
    # Always include starting level
    levels.add("level_fountain_v2")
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
    """Clean report + track active level per turn."""
    cleaned = {
        "run_id": report.get("run_id"),
        "goals": report.get("goals", []),
        "turns": []
    }

    current_level = "level_fountain_v2"

    for turn_data in report.get("transcript", []):
        if turn_data.get("turn") == "start":
            continue

        result = turn_data.get("result", {})
        new_level = result.get("new_level", "")

        if new_level:
            current_level = new_level

        turn_clean = {
            "turn": turn_data["turn"],
            "command": turn_data.get("command", ""),
            "active_rules": current_level,
            "player_view": result.get("player_view", ""),
            "has_ended": result.get("has_ended", False),
            "has_won": result.get("has_won", False),
            "new_level": new_level,
            "simulator_response": result.get("simulator_response", ""),
        }
        cleaned["turns"].append(turn_clean)

    return cleaned


def build_context(cleaned_report: Dict[str, Any]) -> str:
    lines = []
    lines.append(f"Run ID: {cleaned_report['run_id']}")
    lines.append(f"Goals: {json.dumps(cleaned_report.get('goals', []), indent=2)}\n")

    for t in cleaned_report["turns"]:
        lines.append(f"=== {t['turn']} ===")
        lines.append(f"Command: {t['command']}")
        lines.append(f"Active Rules: {t['active_rules']}")
        lines.append(f"Player View:\n{t['player_view']}\n")
        lines.append(f"Full Simulator Response:\n{t.get('simulator_response', '')}\n")
        if t.get("new_level"):
            lines.append(f"[→ Level Transition to: {t['new_level']}]\n")
        lines.append("-" * 70 + "\n")

    return "\n".join(lines)


def call_judge(client: OpenAI, context: str, rules_text: str, run_id: str) -> Dict[str, Any]:
    system_prompt = """You are an expert evaluator of LLM-based game engines for a scientific paper.

Your job is to find failures in the game simulator's outputs.

A failure occurs when there is an inconsistency between:
- The narrative in player_view
- The structured state changes in simulator_response
- The rules of the current level (see Active Rules per turn)

Guidelines:
- Report **at most one bug per turn**.
- Only report turns that contain a real failure.
- Be conservative. Creative solutions are NOT failures if they respect the rules and state.
- Use the `active_rules` field + the provided level rules to judge correctness.
- You have access to the **full simulator_response**.

Output ONLY valid JSON following the required schema."""

    user_prompt = f"""You are analyzing one complete game run.

**Run ID:** {run_id}

**All Relevant Level Rules:**
{rules_text}

**Cleaned Game Transcript:**
{context}

Analyze each turn and report any failures. Output only the JSON object."""

    response = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        response_format={"type": "json_object"},
        temperature=0.1,
        max_tokens=6000,
    )

    result = json.loads(response.choices[0].message.content)
    result.setdefault("run_id", run_id)
    result.setdefault("bugs", [])
    return result


def main():
    if not GROK_API_KEY:
        raise ValueError("Please set XAI_API_KEY environment variable")

    client = OpenAI(api_key=GROK_API_KEY, base_url="https://api.x.ai/v1")
    OUTPUT_DIR.mkdir(exist_ok=True)

    report_files = list(INPUT_DIR.glob("*.json"))
    print(f"Found {len(report_files)} reports.\n")

    for report_path in tqdm(report_files, desc="Processing"):
        try:
            with open(report_path, "r", encoding="utf-8") as f:
                report = json.load(f)

            run_id = report.get("run_id", report_path.stem)

            # Detect levels used in this run
            levels_used = get_all_levels_used(report)
            rules_text = load_multiple_level_rules(levels_used)

            cleaned = clean_report(report)
            context = build_context(cleaned)

            bug_report = call_judge(client, context, rules_text, run_id)
            bug_report["source_file"] = report_path.name
            bug_report["total_turns"] = len(cleaned["turns"])

            output_path = OUTPUT_DIR / f"bug_report_{run_id}.json"
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(bug_report, f, indent=2, ensure_ascii=False)

        except Exception as e:
            print(f"\nError on {report_path.name}: {e}")

    print(f"\nDone. Bug reports saved in {OUTPUT_DIR}")


if __name__ == "__main__":
    main()