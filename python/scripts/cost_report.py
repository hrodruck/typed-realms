#!/usr/bin/env python3
"""Cost report over the LLM cost ledger (llm_logs/costs*.jsonl).

Reads costs.jsonl, costs.jsonl.1, dated rotations (costs.<stamp>.jsonl) and costs_baseline_*.jsonl
from a directory (default: the server's llm_logs) or from explicit files, removes duplicates
(same ts + source + session_id), and prints plain-text tables for the period before and after a
split time (--split, default 2026-12-12T13:14Z), optionally limited by --since / --until.

Usage:
  python scripts/cost_report.py [DIR_OR_FILE ...] [--split ISO] [--since ISO] [--until ISO]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

GAME_SOURCES = {"game_llm", "start", "tick", "arrival", "multiplayer", "background", "speculation", "recompute"}
DEFAULT_SPLIT = "2026-12-12T13:14Z"


def parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def find_files(paths: List[str]) -> List[str]:
    out: List[str] = []
    for p in paths:
        if os.path.isdir(p):
            for pattern in ("costs.jsonl", "costs.jsonl.1", "costs.*.jsonl", "costs_baseline_*.jsonl"):
                out += sorted(glob.glob(os.path.join(p, pattern)))
        elif os.path.exists(p):
            out.append(p)
    seen = set()
    return [f for f in out if not (f in seen or seen.add(f))]


def load(files: Iterable[str]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen = set()
    for f in files:
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                key = (r.get("ts"), r.get("source"), r.get("session_id"))
                if key in seen:
                    continue
                seen.add(key)
                r["_t"] = parse_ts(r.get("ts"))
                rows.append(r)
    return rows


def priced(r: Dict[str, Any]) -> float:
    return float(r.get("cost_usd") or 0.0) if r.get("cost_status") == "priced" else 0.0


def is_call(r: Dict[str, Any]) -> bool:
    return r.get("cost_status") != "event"


def table(title: str, header: List[str], rows: List[List[Any]]) -> str:
    cells = [header] + [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]
    out = [title]
    for n, row in enumerate(cells):
        out.append("  " + "  ".join(c.ljust(widths[i]) if i == 0 else c.rjust(widths[i]) for i, c in enumerate(row)))
        if n == 0:
            out.append("  " + "  ".join("-" * w for w in widths))
    return "\n".join(out)


def usd(x: float) -> str:
    return f"{x:.4f}"


def section(label: str, rows: List[Dict[str, Any]], outcomes: Dict[str, str]) -> str:
    calls = [r for r in rows if is_call(r)]
    parts = [f"=== {label}: {len(calls)} calls, priced USD {usd(sum(priced(r) for r in calls))} ==="]

    by_source: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in calls:
        by_source[str(r.get("source"))].append(r)
    parts.append(table("Per source", ["source", "calls", "priced USD"],
                       [[k, len(v), usd(sum(priced(r) for r in v))]
                        for k, v in sorted(by_source.items(), key=lambda kv: -sum(priced(r) for r in kv[1]))]))

    by_trigger: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in calls:
        if r.get("source") in GAME_SOURCES:
            by_trigger[str(r.get("trigger") or "(untagged)")].append(r)
    parts.append(table("Per trigger (game calls)", ["trigger", "calls", "priced USD"],
                       [[k, len(v), usd(sum(priced(r) for r in v))]
                        for k, v in sorted(by_trigger.items(), key=lambda kv: -sum(priced(r) for r in kv[1]))]))

    spec = [r for r in calls if r.get("source") == "speculation"]
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in spec:
        groups[outcomes.get(_ref(r), "unknown")].append(r)
    parts.append(table("Speculation", ["outcome", "calls", "priced USD"],
                       [[k, len(groups.get(k, [])), usd(sum(priced(r) for r in groups.get(k, [])))]
                        for k in ("used", "discarded", "unknown")]))

    mp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in calls:
        if r.get("source") in GAME_SOURCES:
            flag = r.get("multiplayer")
            mp["multiplayer" if flag is True else "single" if flag is False else "(untagged)"].append(r)
    parts.append(table("Multiplayer vs single (game calls)", ["mode", "calls", "priced USD"],
                       [[k, len(v), usd(sum(priced(r) for r in v))] for k, v in sorted(mp.items())]))

    sessions: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in calls:
        if r.get("session_id"):
            sessions[str(r["session_id"])].append(r)
    per_session = [sum(priced(r) for r in v) for v in sessions.values()]
    per_hour: List[float] = []
    for v in sessions.values():
        hours = {r["_t"].strftime("%Y-%m-%dT%H") for r in v if r.get("_t")}
        per_hour.append(sum(priced(r) for r in v) / max(1, len(hours)))
    rows_s = []
    if per_session:
        rows_s = [["sessions", len(per_session), ""],
                  ["priced USD per session (mean)", usd(statistics.mean(per_session)), ""],
                  ["priced USD per session (median)", usd(statistics.median(per_session)), ""],
                  ["priced USD per active hour (mean)", usd(statistics.mean(per_hour)), ""],
                  ["priced USD per active hour (median)", usd(statistics.median(per_hour)), ""]]
    parts.append(table("Per session (all sources)", ["measure", "value", ""], rows_s) if rows_s
                 else "Per session: no sessions")
    return "\n\n".join(parts)


def _ref(r: Dict[str, Any]) -> str:
    return f"{r.get('ts')}|{r.get('session_id')}"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="ledger files or directories (default: $LLM_LOGS_DIR or ./llm_logs)")
    ap.add_argument("--split", default=DEFAULT_SPLIT)
    ap.add_argument("--since")
    ap.add_argument("--until")
    args = ap.parse_args(argv)
    paths = args.paths or [os.getenv("LLM_LOGS_DIR") or "llm_logs"]
    files = find_files(paths)
    rows = load(files)
    outcomes: Dict[str, str] = {}
    for r in rows:
        if r.get("source") == "speculation_outcome":
            for ref in r.get("refs") or []:
                outcomes[f"{ref}|{r.get('session_id')}"] = str(r.get("outcome"))
    split, since, until = parse_ts(args.split), parse_ts(args.since), parse_ts(args.until)
    rows = [r for r in rows if r.get("_t") is not None
            and (since is None or r["_t"] >= since) and (until is None or r["_t"] < until)]
    print("Files: " + (", ".join(files) if files else "(none)"))
    print(f"Records after de-dup and time limits: {len(rows)}; split at {args.split}")
    before = [r for r in rows if split is None or r["_t"] < split]
    after = [r for r in rows if split is not None and r["_t"] >= split]
    print()
    print(section(f"Before {args.split}", before, outcomes))
    print()
    print(section(f"After {args.split}", after, outcomes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
