#!/usr/bin/env python3
"""
Aggregate bug report metrics from a folder of JSON bug reports.

Each bug report JSON file is expected to have the structure:
{
  "run_id": "...",
  "bugs": [ {"turn": "...", "type": "...", "description": "...", "severity": "high|medium|low"} , ... ],
  "source_file": "...",
  "total_turns": N
}

Corresponding game report JSONs (in game_reports/) may contain:
  "total_game_llm_latency_ms",
  "avg_game_llm_latency_per_turn_ms",
  "num_game_llm_calls_measured"

Computes:
- Average turns per report
- Average high/medium/low-severity bugs per report
- Pooled bugs-per-turn rates with Poisson normal-approx 95% CIs
- Turn-with-any-bug proportion with Wilson score 95% CI
- Scenario-stratified rate statistics (chess, fountain, etc.)
- Latency statistics from matching game reports

Always produces a human-readable console summary + a JSON summary file.
"""

import os
import json
import math
import argparse
import statistics
from collections import defaultdict

Z_95 = 1.96


def infer_scenario(run_id):
    """Infer scenario label from run_id prefix (e.g. chess_21 -> chess)."""
    if not run_id:
        return "other"
    return run_id.split("_", 1)[0].lower()


def medium_high_count(severity_counts):
    return severity_counts.get("medium", 0) + severity_counts.get("high", 0)


def turns_with_bug_count(bugs):
    """Count unique turn IDs that have at least one flagged bug."""
    return len({str(bug.get("turn", "")).strip() for bug in bugs if bug.get("turn")})


def poisson_rate_ci(count, exposure, z=Z_95):
    """
    Pooled rate = count / exposure with Poisson normal-approx 95% CI.

    For Poisson count X with exposure T, rate = X/T has Var(rate) = (X/T)/T.
    """
    if exposure <= 0:
        return {
            "count": count,
            "exposure_turns": exposure,
            "rate": 0.0,
            "variance": 0.0,
            "std_error": 0.0,
            "ci_95_low": 0.0,
            "ci_95_high": 0.0,
            "method": "poisson_normal_approx",
        }

    rate = count / exposure
    variance = rate / exposure
    std_error = math.sqrt(variance)
    ci_low = max(0.0, rate - z * std_error)
    ci_high = rate + z * std_error

    return {
        "count": count,
        "exposure_turns": exposure,
        "rate": round(rate, 6),
        "variance": round(variance, 8),
        "std_error": round(std_error, 6),
        "ci_95_low": round(ci_low, 6),
        "ci_95_high": round(ci_high, 6),
        "method": "poisson_normal_approx",
    }


def wilson_proportion_ci(successes, exposure, z=Z_95):
    """Wilson score interval for a binomial proportion (e.g. turns with any bug)."""
    if exposure <= 0:
        return {
            "count": successes,
            "exposure_turns": exposure,
            "rate": 0.0,
            "variance": 0.0,
            "std_error": 0.0,
            "ci_95_low": 0.0,
            "ci_95_high": 0.0,
            "method": "wilson_score",
        }

    p = successes / exposure
    z2 = z * z
    denom = 1.0 + z2 / exposure
    center = (p + z2 / (2.0 * exposure)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * exposure)) / exposure) / denom
    ci_low = max(0.0, center - margin)
    ci_high = min(1.0, center + margin)
    variance = p * (1.0 - p) / exposure if exposure > 0 else 0.0
    std_error = math.sqrt(variance) if variance > 0 else 0.0

    return {
        "count": successes,
        "exposure_turns": exposure,
        "rate": round(p, 6),
        "variance": round(variance, 8),
        "std_error": round(std_error, 6),
        "ci_95_low": round(ci_low, 6),
        "ci_95_high": round(ci_high, 6),
        "method": "wilson_score",
    }


def run_level_reference(values):
    """Optional reference: mean and sample SD across independent runs."""
    n = len(values)
    if n == 0:
        return {"n_runs": 0, "mean": 0.0, "std": 0.0}
    mean = statistics.mean(values)
    std = statistics.stdev(values) if n > 1 else 0.0
    return {
        "n_runs": n,
        "mean": round(mean, 6),
        "std": round(std, 6),
    }


def compute_rate_statistics(reports):
    """Compute pooled rate statistics for a list of per-run report dicts."""
    total_turns = sum(r["total_turns"] for r in reports)
    total_bugs = sum(r["total_bugs"] for r in reports)
    high_bugs = sum(r["severity_counts"].get("high", 0) for r in reports)
    medium_bugs = sum(r["severity_counts"].get("medium", 0) for r in reports)
    medium_high = medium_bugs + high_bugs
    turns_with_bug = sum(r["turns_with_bug"] for r in reports)

    return {
        "all_bugs_per_turn": poisson_rate_ci(total_bugs, total_turns),
        "medium_or_high_bugs_per_turn": poisson_rate_ci(medium_high, total_turns),
        "high_severity_bugs_per_turn": poisson_rate_ci(high_bugs, total_turns),
        "turns_with_any_bug": wilson_proportion_ci(turns_with_bug, total_turns),
        "run_level_reference": {
            "all_bugs_per_turn": run_level_reference([r["bugs_per_turn"] for r in reports]),
            "medium_or_high_bugs_per_turn": run_level_reference(
                [r["medium_high_per_turn"] for r in reports]
            ),
        },
    }


def format_rate_line(label, stats, width=24):
    """Format one pooled-rate line for console output."""
    rate = stats["rate"]
    lo = stats["ci_95_low"]
    hi = stats["ci_95_high"]
    count = stats["count"]
    exposure = stats["exposure_turns"]
    return (
        f"  {label:<{width}} {rate:>7.3f}  [{lo:.3f}, {hi:.3f}]  "
        f"({count} / {exposure} turns)"
    )


def process_report(filepath):
    """Load and extract metrics from a single bug report JSON."""
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)

    run_id = data.get("run_id", os.path.basename(filepath))
    total_turns = data.get("total_turns", 0)
    bugs = data.get("bugs", [])

    severity_counts = defaultdict(int)
    bug_type_counts = defaultdict(int)

    for bug in bugs:
        sev = str(bug.get("severity", "unknown")).lower().strip()
        severity_counts[sev] += 1

        btype = str(bug.get("type", "unknown")).lower().strip()
        bug_type_counts[btype] += 1

    sev_dict = dict(severity_counts)
    total_bugs = len(bugs)
    turns_with_bug = turns_with_bug_count(bugs)
    mh_count = medium_high_count(sev_dict)
    high_count = sev_dict.get("high", 0)

    bugs_per_turn = (total_bugs / total_turns) if total_turns > 0 else 0.0
    medium_high_per_turn = (mh_count / total_turns) if total_turns > 0 else 0.0
    high_per_turn = (high_count / total_turns) if total_turns > 0 else 0.0

    return {
        "run_id": run_id,
        "scenario": infer_scenario(run_id),
        "total_turns": total_turns,
        "total_bugs": total_bugs,
        "turns_with_bug": turns_with_bug,
        "bugs_per_turn": round(bugs_per_turn, 6),
        "medium_high_per_turn": round(medium_high_per_turn, 6),
        "high_per_turn": round(high_per_turn, 6),
        "severity_counts": sev_dict,
        "bug_type_counts": dict(bug_type_counts),
        "filepath": filepath,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Aggregate metrics (avg turns, avg bugs by severity) from bug report JSON files in a folder.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--folder",
        "-f",
        type=str,
        default="bug_reports",
        help="Path to the folder containing bug report JSON files",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default="aggregate_bug_reports_summary.json",
        help="Path to save the aggregated summary as JSON (default: aggregate_bug_reports_summary.json)",
    )
    parser.add_argument(
        "--game-reports-folder",
        "-g",
        type=str,
        default="game_reports",
        help="Path to the folder containing game report JSON files (for latency stats from final reports)",
    )
    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="Suppress per-report processing messages (only show final aggregates)",
    )
    args = parser.parse_args()

    folder = os.path.abspath(args.folder)

    if not os.path.isdir(folder):
        print(f"❌ Error: Folder not found: {folder}")
        print("   Create the folder and place your bug report JSON files inside it.")
        return 1

    json_files = sorted([f for f in os.listdir(folder) if f.lower().endswith(".json")])

    if not json_files:
        print(f"⚠️  No .json files found in {folder}")
        return 1

    if not args.quiet:
        print(f"📁 Found {len(json_files)} JSON file(s) in: {folder}\n")

    # Load game reports for latency stats (matched by run_id)
    game_folder = os.path.abspath(args.game_reports_folder)
    game_latency = {}
    if os.path.isdir(game_folder):
        game_json = [f for f in os.listdir(game_folder) if f.lower().endswith(".json")]
        for jf in game_json:
            fp = os.path.join(game_folder, jf)
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    gdata = json.load(f)
                run_id = gdata.get("run_id")
                if not run_id:
                    run_id = os.path.splitext(jf)[0]
                    if run_id.startswith("final_report_"):
                        run_id = run_id[len("final_report_") :]
                lat = {}
                for key in (
                    "total_game_llm_latency_ms",
                    "avg_game_llm_latency_per_turn_ms",
                    "num_game_llm_calls_measured",
                ):
                    val = gdata.get(key)
                    if val is None and isinstance(gdata.get("summary_from_report"), dict):
                        val = gdata["summary_from_report"].get(key)
                    if val is not None:
                        lat[key] = val
                if lat:
                    game_latency[run_id] = lat
            except Exception:
                pass
        if game_latency and not args.quiet:
            print(f"📁 Loaded latency data for {len(game_latency)} game report(s) from: {game_folder}\n")
    elif not args.quiet:
        print(f"ℹ️  Game reports folder not found: {game_folder} (latency stats will be omitted)\n")

    reports = []
    errors = []

    for jf in json_files:
        fp = os.path.join(folder, jf)
        try:
            rep = process_report(fp)
            reports.append(rep)
            rep["latency"] = game_latency.get(rep["run_id"])
            if not args.quiet:
                sev_str = ", ".join(f"{k}:{v}" for k, v in sorted(rep["severity_counts"].items()))
                lat_note = ""
                if rep["latency"]:
                    avg_lat = rep["latency"].get("avg_game_llm_latency_per_turn_ms")
                    if avg_lat is not None:
                        lat_note = f" | avg_lat: {avg_lat:.1f}ms"
                print(
                    f"  ✓ {rep['run_id']:<20} | turns: {rep['total_turns']:>3} | "
                    f"bugs: {rep['total_bugs']:>2} | {sev_str}{lat_note}"
                )
        except json.JSONDecodeError as e:
            errors.append((jf, f"Invalid JSON: {e}"))
        except Exception as e:
            errors.append((jf, str(e)))

    if errors:
        print("\n⚠️  Errors encountered:")
        for fname, err in errors:
            print(f"   - {fname}: {err}")

    if not reports:
        print("\n❌ No valid reports were processed.")
        return 1

    n = len(reports)

    # Aggregate sums
    total_turns_sum = sum(r["total_turns"] for r in reports)
    total_bugs_sum = sum(r["total_bugs"] for r in reports)

    high_sum = sum(r["severity_counts"].get("high", 0) for r in reports)
    medium_sum = sum(r["severity_counts"].get("medium", 0) for r in reports)
    low_sum = sum(r["severity_counts"].get("low", 0) for r in reports)

    # Averages
    avg_turns = total_turns_sum / n
    avg_high = high_sum / n
    avg_medium = medium_sum / n
    avg_low = low_sum / n
    avg_bugs = total_bugs_sum / n

    # Pooled rate statistics
    rate_statistics = compute_rate_statistics(reports)

    # Scenario-stratified rate statistics
    scenarios = sorted({r["scenario"] for r in reports})
    rate_statistics_by_scenario = {}
    for scenario in scenarios:
        scenario_reports = [r for r in reports if r["scenario"] == scenario]
        rate_statistics_by_scenario[scenario] = {
            "num_reports": len(scenario_reports),
            **compute_rate_statistics(scenario_reports),
        }

    # Latency statistics from game_reports (matched by run_id)
    latency_totals = []
    latency_avgs = []
    latency_nums = []
    for r in reports:
        lat = r.get("latency") or {}
        if lat.get("total_game_llm_latency_ms") is not None:
            latency_totals.append(lat["total_game_llm_latency_ms"])
        if lat.get("avg_game_llm_latency_per_turn_ms") is not None:
            latency_avgs.append(lat["avg_game_llm_latency_per_turn_ms"])
        if lat.get("num_game_llm_calls_measured") is not None:
            latency_nums.append(lat["num_game_llm_calls_measured"])

    n_with_latency = len(latency_avgs)
    avg_of_avg_latency = (sum(latency_avgs) / n_with_latency) if n_with_latency > 0 else 0.0
    avg_total_latency = (sum(latency_totals) / n_with_latency) if n_with_latency > 0 else 0.0
    avg_num_calls = (sum(latency_nums) / n_with_latency) if n_with_latency > 0 else 0.0

    # Collect all unique severities and bug types across reports
    all_severities = set()
    all_bug_types = set()
    for r in reports:
        all_severities.update(r["severity_counts"].keys())
        all_bug_types.update(r["bug_type_counts"].keys())

    global_bug_types = defaultdict(int)
    for r in reports:
        for bt, cnt in r["bug_type_counts"].items():
            global_bug_types[bt] += cnt

    # === OUTPUT ===
    print("\n" + "=" * 70)
    print("📊  BUG REPORT AGGREGATION SUMMARY")
    print("=" * 70)
    print(f"Reports processed: {n}")
    print(f"Total bugs across all reports: {total_bugs_sum}")
    print()

    print("RATE STATISTICS (pooled, 95% CI)")
    print("-" * 40)
    print(format_rate_line("All bugs/turn:", rate_statistics["all_bugs_per_turn"]))
    print(format_rate_line("Medium+high bugs/turn:", rate_statistics["medium_or_high_bugs_per_turn"]))
    print(format_rate_line("High bugs/turn:", rate_statistics["high_severity_bugs_per_turn"]))
    print(format_rate_line("Turns with any bug:", rate_statistics["turns_with_any_bug"]))
    print()

    if len(scenarios) > 1:
        print("RATE STATISTICS BY SCENARIO (pooled, 95% CI)")
        print("-" * 40)
        for scenario in scenarios:
            stats = rate_statistics_by_scenario[scenario]
            n_scenario = stats["num_reports"]
            all_rate = stats["all_bugs_per_turn"]
            mh_rate = stats["medium_or_high_bugs_per_turn"]
            print(
                f"  {scenario} ({n_scenario} runs): "
                f"all={all_rate['rate']:.3f} [{all_rate['ci_95_low']:.3f}, {all_rate['ci_95_high']:.3f}], "
                f"med+high={mh_rate['rate']:.3f} [{mh_rate['ci_95_low']:.3f}, {mh_rate['ci_95_high']:.3f}]"
            )
        print()

    print("AVERAGE METRICS PER REPORT")
    print("-" * 40)
    print(f"  Average turns per report:        {avg_turns:>8.2f}   (total turns: {total_turns_sum})")
    print(f"  Average high-severity bugs:      {avg_high:>8.2f}   (total high: {high_sum})")
    print(f"  Average medium-severity bugs:    {avg_medium:>8.2f}   (total medium: {medium_sum})")
    print(f"  Average low-severity bugs:       {avg_low:>8.2f}   (total low: {low_sum})")
    print(f"  Average total bugs per report:   {avg_bugs:>8.2f}")
    print()

    if n_with_latency > 0:
        print("LATENCY STATISTICS (from matching game_reports)")
        print("-" * 40)
        print(f"  Reports with latency data:           {n_with_latency}")
        print(f"  Avg of avg_game_llm_latency_per_turn: {avg_of_avg_latency:>7.2f} ms")
        print(f"  Average total_game_llm_latency:      {avg_total_latency:>8.1f} ms")
        print(f"  Average num_game_llm_calls_measured: {avg_num_calls:>6.1f}")
        print()

    if len(all_severities) > 3 or any(s not in ("high", "medium", "low") for s in all_severities):
        print("SEVERITY BREAKDOWN (all severities found)")
        print("-" * 40)
        for sev in sorted(all_severities):
            total_sev = sum(r["severity_counts"].get(sev, 0) for r in reports)
            avg_sev = total_sev / n
            print(f"  {sev:<12} : avg {avg_sev:>6.2f} per report   (total: {total_sev})")
        print()

    if global_bug_types:
        print("TOP BUG TYPES (across all reports)")
        print("-" * 40)
        sorted_types = sorted(global_bug_types.items(), key=lambda x: x[1], reverse=True)[:8]
        for bt, cnt in sorted_types:
            pct = (cnt / total_bugs_sum * 100) if total_bugs_sum > 0 else 0
            print(f"  {bt:<25} : {cnt:>4}  ({pct:>5.1f}%)")
        if len(global_bug_types) > 8:
            print(f"  ... and {len(global_bug_types) - 8} more types")
        print()

    print("=" * 70)

    out_path = os.path.abspath(args.output)
    summary = {
        "num_reports": n,
        "bug_reports_folder": folder,
        "game_reports_folder": game_folder,
        "averages": {
            "turns_per_report": round(avg_turns, 2),
            "high_severity_bugs_per_report": round(avg_high, 2),
            "medium_severity_bugs_per_report": round(avg_medium, 2),
            "low_severity_bugs_per_report": round(avg_low, 2),
            "total_bugs_per_report": round(avg_bugs, 2),
        },
        "totals": {
            "total_turns": total_turns_sum,
            "total_bugs": total_bugs_sum,
            "high_severity_bugs": high_sum,
            "medium_severity_bugs": medium_sum,
            "low_severity_bugs": low_sum,
            "turns_with_any_bug": sum(r["turns_with_bug"] for r in reports),
        },
        "rate_statistics": rate_statistics,
        "rate_statistics_by_scenario": rate_statistics_by_scenario,
        "all_severities_found": sorted(all_severities),
        "top_bug_types": dict(sorted(global_bug_types.items(), key=lambda x: x[1], reverse=True)[:10]),
        "latency_statistics": {
            "num_reports_with_latency_data": n_with_latency,
            "avg_of_avg_game_llm_latency_per_turn_ms": round(avg_of_avg_latency, 2),
            "avg_total_game_llm_latency_ms": round(avg_total_latency, 1),
            "avg_num_game_llm_calls_measured": round(avg_num_calls, 1),
            "note": "avg_of_avg_game_llm_latency_per_turn_ms is the mean (across reports) of each report's avg_game_llm_latency_per_turn_ms",
        },
        "reports": [
            {
                "run_id": r["run_id"],
                "scenario": r["scenario"],
                "total_turns": r["total_turns"],
                "total_bugs": r["total_bugs"],
                "turns_with_bug": r["turns_with_bug"],
                "bugs_per_turn": r["bugs_per_turn"],
                "medium_high_per_turn": r["medium_high_per_turn"],
                "high_per_turn": r["high_per_turn"],
                "severity_counts": r["severity_counts"],
                "latency": r.get("latency"),
            }
            for r in reports
        ],
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    print(f"💾 Detailed summary saved to: {out_path}")

    return 0


if __name__ == "__main__":
    exit(main())