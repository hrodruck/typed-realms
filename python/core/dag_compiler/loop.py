"""Repeatable compile → fix cycles with early-stop and a final verification compile."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .client import JsonCompleter
from .compile import compile_and_lint, is_clean, warning_counts
from .fix import fix_behaviors, warnings_for_fix
from .hashutil import behaviors_sha256
from .log import merge_usage
from .validate import load_level


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def default_output_path(level_path: Path, report_dir: Path | None = None) -> Path:
    name = f"{level_path.stem}_dag.json"
    if report_dir is not None:
        return report_dir / name
    return level_path.with_name(name)


def compile_row(label: str, artifact: Mapping[str, Any], extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    totals = ((artifact.get("observability") or {}).get("totals")) or {}
    checks = artifact.get("graph_checks") or {}
    counts = artifact.get("warning_counts_by_kind") or warning_counts(artifact.get("semantic_warnings") or [])
    row = {
        "label": label,
        "rule_count": artifact.get("rule_count"),
        "warning_count": len(artifact.get("semantic_warnings") or []),
        "warnings_by_kind": counts,
        "edge_count": checks.get("edge_count", 0),
        "cycle_count": checks.get("cycle_count", 0),
        "max_blast_radius": checks.get("max_blast_radius", 0),
        "latency_ms": totals.get("wall_latency_ms", totals.get("latency_ms", 0.0)),
        "input_tokens": totals.get("input_tokens", 0),
        "output_tokens": totals.get("output_tokens", 0),
        "reasoning_tokens": totals.get("reasoning_tokens", 0),
        "cost_usd": totals.get("cost_usd"),
    }
    if extra:
        row.update(extra)
    return row


def format_progression_table(rows: list[Mapping[str, Any]]) -> str:
    headers = [
        "pass",
        "rules",
        "warn",
        "mw",
        "dead",
        "cycle/cpl",
        "mixed",
        "edges",
        "cycles",
        "blast",
        "latency_s",
        "tokens",
        "cost_usd",
    ]
    table: list[list[str]] = [headers]
    for row in rows:
        kinds = row.get("warnings_by_kind") or {}
        tokens = int(row.get("input_tokens") or 0) + int(row.get("output_tokens") or 0)
        cost = row.get("cost_usd")
        cost_txt = "null" if cost is None else f"{float(cost):.6f}"
        latency_s = float(row.get("latency_ms") or 0.0) / 1000.0
        table.append([
            str(row.get("label") or ""),
            str(row.get("rule_count") or 0),
            str(row.get("warning_count") or 0),
            str(kinds.get("multi_writer") or 0),
            str(kinds.get("dead_rule") or 0),
            str(kinds.get("cycle_or_coupling") or 0),
            str(kinds.get("mixed_responsibility") or 0),
            str(row.get("edge_count") or 0),
            str(row.get("cycle_count") or 0),
            str(row.get("max_blast_radius") or 0),
            f"{latency_s:.1f}",
            str(tokens),
            cost_txt,
        ])
    widths = [max(len(r[i]) for r in table) for i in range(len(headers))]
    lines = []
    for idx, row in enumerate(table):
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
        if idx == 0:
            lines.append("  ".join("-" * widths[i] for i in range(len(headers))))
    return "\n".join(lines)


async def run_lint_only(
    *,
    level: Mapping[str, Any],
    completer: JsonCompleter,
    level_file: str = "",
    model: str = "",
    effort: str = "",
    report_dir: Path | None = None,
) -> dict[str, Any]:
    behaviors = dict(level["Behaviors"])
    artifact = await compile_and_lint(
        behaviors=behaviors,
        objects=level.get("Objects") or {},
        completer=completer,
        level_file=level_file,
        model=model,
        effort=effort,
    )
    row = compile_row("lint", artifact)
    summary = {
        "mode": "lint-only",
        "level_file": level_file,
        "behaviors_sha256": behaviors_sha256(behaviors),
        "compile": artifact,
        "progression": [row],
        "clean": is_clean(artifact),
    }
    if report_dir is not None:
        _write_json(report_dir / "lint_compile.json", artifact)
        _write_json(report_dir / "summary.json", summary)
    return summary


async def run_cycles(
    *,
    level: Mapping[str, Any],
    completer: JsonCompleter,
    cycles: int = 3,
    early_stop: bool = True,
    level_file: str = "",
    model: str = "",
    effort: str = "",
    report_dir: Path | None = None,
) -> dict[str, Any]:
    if cycles < 1:
        raise ValueError("cycles must be >= 1")
    behaviors = dict(level["Behaviors"])
    objects = level.get("Objects") or {}
    progression: list[dict[str, Any]] = []
    cycle_reports: list[dict[str, Any]] = []
    usage_rows: list[Mapping[str, Any]] = []
    stopped_early = False
    last_compile: dict[str, Any] | None = None
    last_fix_applied = False

    for index in range(1, cycles + 1):
        artifact = await compile_and_lint(
            behaviors=behaviors,
            objects=objects,
            completer=completer,
            level_file=level_file,
            model=model,
            effort=effort,
        )
        last_compile = artifact
        last_fix_applied = False
        usage_rows.append(((artifact.get("observability") or {}).get("totals")) or {})
        row = compile_row(f"cycle-{index}-compile", artifact)
        progression.append(row)
        cycle_entry: dict[str, Any] = {"cycle": index, "compile": artifact, "fix": None, "diff": None}
        if report_dir is not None:
            _write_json(report_dir / f"cycle_{index:02d}_compile.json", artifact)

        clean = is_clean(artifact)
        if clean and early_stop:
            stopped_early = True
            cycle_reports.append(cycle_entry)
            break

        if clean:
            cycle_reports.append(cycle_entry)
            continue

        warnings = warnings_for_fix(artifact)
        fix_result = await fix_behaviors(
            behaviors=behaviors,
            objects=objects,
            warnings=warnings,
            completer=completer,
        )
        behaviors = dict(fix_result["behaviors"])
        last_fix_applied = True
        usage_rows.append(fix_result["metrics"])
        cycle_entry["fix"] = {
            "warning_count": fix_result["warning_count"],
            "metrics": fix_result["metrics"],
            "behaviors_sha256": behaviors_sha256(behaviors),
            "rule_count": len(behaviors),
        }
        cycle_entry["diff"] = fix_result["diff"]
        cycle_reports.append(cycle_entry)
        if report_dir is not None:
            _write_json(report_dir / f"cycle_{index:02d}_fix.json", {
                "behaviors": behaviors,
                "metrics": fix_result["metrics"],
                "raw": fix_result["raw"],
            })
            _write_json(report_dir / f"cycle_{index:02d}_diff.json", fix_result["diff"])

    # A compile certifies the Behaviors it just read. After a fix, those Behaviors
    # have changed, so run one verification compile before writing the level.
    if last_fix_applied:
        final = await compile_and_lint(
            behaviors=behaviors,
            objects=objects,
            completer=completer,
            level_file=level_file,
            model=model,
            effort=effort,
        )
        usage_rows.append(((final.get("observability") or {}).get("totals")) or {})
        progression.append(compile_row("final-verify", final))
        last_compile = final
        if report_dir is not None:
            _write_json(report_dir / "final_compile.json", final)

    assert last_compile is not None
    totals = merge_usage(usage_rows)
    summary = {
        "mode": "compile-fix",
        "level_file": level_file,
        "cycles_requested": cycles,
        "early_stop": early_stop,
        "stopped_early": stopped_early,
        "final_clean": is_clean(last_compile),
        "behaviors_sha256": behaviors_sha256(behaviors),
        "rule_count": len(behaviors),
        "behaviors": behaviors,
        "final_compile": last_compile,
        "cycles": cycle_reports,
        "progression": progression,
        "totals": totals,
    }
    if report_dir is not None:
        _write_json(report_dir / "summary.json", {
            k: v for k, v in summary.items() if k != "behaviors"
        } | {"behaviors_sha256": summary["behaviors_sha256"]})
    return summary


def write_level(level: Mapping[str, Any], behaviors: Mapping[str, str], path: Path) -> None:
    out = dict(level)
    out["Behaviors"] = dict(behaviors)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_level(path: Path) -> dict[str, Any]:
    return load_level(path.read_text(encoding="utf-8"))
