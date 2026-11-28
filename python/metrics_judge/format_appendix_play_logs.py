#!/usr/bin/env python3
"""Generate Appendix C from ai_runs transcript.jsonl (full player views)."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AI_RUNS = ROOT / "python" / "ai_runs"
OUT = ROOT / "publication_drafts" / "appendix_play_logs.txt"

RUNS = [
    {
        "run_id": "chess_23",
        "section": "C.1",
        "scenario": "Chess (NL-authored behaviors, level_chess_v2)",
        "judge_audit": "0 bugs",
    },
    {
        "run_id": "fountain_26",
        "section": "C.2",
        "scenario": "Fountain campaign (multi-level dungeon, level_fountain_v2)",
        "judge_audit": "4 bugs (all low severity; narrative_inconsistency)",
    },
]


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_transcript(run_dir):
    entries = []
    with open(run_dir / "transcript.jsonl", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries


def format_player_view(text):
    text = (text or "").strip("\n")
    if not text:
        return "  (empty)"
    lines = text.split("\n")
    return "\n".join(f"    {ln}" if ln else "    " for ln in lines)


def format_turn(idx, entry):
    turn_id = entry.get("turn", "")
    cmd = entry.get("command", "")
    reasoning = entry.get("reasoning", "")
    view = entry.get("player_view", "")
    latency = entry.get("game_llm_latency_ms")
    turn_type = entry.get("type", "")

    label = turn_id if turn_id else f"turn_{idx}"
    parts = [
        "------------------------------------------------------------------------",
        f"Turn: {label}  |  type: {turn_type}",
    ]
    if latency is not None:
        parts[1] += f"  |  simulator latency: {latency:.1f} ms"

    if cmd:
        parts.append(f"Command:   {cmd}")
    else:
        parts.append("Command:   (opening / no player command)")

    if reasoning:
        parts.append(f"Reasoning: {reasoning}")

    parts.append("Player View:")
    parts.append(format_player_view(view))
    return "\n".join(parts)


def format_run(meta):
    run_dir = AI_RUNS / meta["run_id"]
    report = load_json(run_dir / "final_report.json")
    transcript = load_transcript(run_dir)

    header_lines = [
        "",
        "=" * 72,
        f"{meta['section']}  {meta['run_id']}  ({meta['scenario']})",
        "=" * 72,
        f"Run ID:            {meta['run_id']}",
        f"Scenario:          {meta['scenario']}",
        "Agent / simulator:   grok-4.3 / mercury-2",
        f"Starting level:      {report.get('starting_level', '—')}",
        f"Goals:             {report.get('total_goals', len(report.get('goals', [])))}",
        f"Turns played:        {report.get('turns_played', len(transcript))}",
        f"Final goal index:  {report.get('final_goal_index', '—')}",
        f"Judge audit:       {meta['judge_audit']}",
        f"Source:            python/ai_runs/{meta['run_id']}/transcript.jsonl",
        "",
    ]

    body = [format_turn(i, e) for i, e in enumerate(transcript)]
    return "\n".join(header_lines + body) + "\n"


def main():
    intro = """Appendix C: Sample Agent Playthrough Logs
Human-readable playthrough logs from the final evaluation corpus (Section 4). Each entry shows the agent command, the agent's stated reasoning, and the full Player View returned by the simulator (from transcript.jsonl, not truncated). Simulator latency per turn is included. Runs were selected to illustrate typical agent–simulator interaction without medium- or high-severity judge flags.

"""

    sections = [format_run(m) for m in RUNS]
    OUT.write_text(intro + "\n".join(sections), encoding="utf-8")
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()