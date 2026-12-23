"""Unit tests for the offline Behavior DAG compiler CLI (mocked LLM, no API keys)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from core.dag_compiler.cli import main, parse_args, resolve_output_path
from core.dag_compiler.client import Completion
from core.dag_compiler.compile import compile_and_lint, is_clean, normalize_pass1
from core.dag_compiler.dag import blast_radius, find_cycles, topological_order
from core.dag_compiler.hashutil import behaviors_sha256
from core.dag_compiler.loop import default_output_path, run_cycles, run_lint_only
from core.dag_compiler.pinned import PINNED_ENGINE_ALWAYS_ON, merge_always_on
from core.dag_compiler.validate import (
    DagCompilerError,
    behaviors_diff,
    behaviors_from_fix_payload,
    extract_json_object,
    load_level,
    validate_behaviors,
)
from core.llm.usage import LLMUsage


SAMPLE_LEVEL = {
    "Entrypoint": False,
    "Objects": {
        "PlayerBody": {"in_grid": True, "state": "Healthy"},
        "Crate": {"in_grid": True, "state": "closed wooden crate"},
    },
    "Behaviors": {
        "Movement": "Walk to an adjacent open tile.",
        "CrateOpen": "When the player opens the crate, mark it open.",
        "DeadRule": "When the moon dial is turned, rotate the observatory roof.",
    },
}


def _usage() -> LLMUsage:
    return LLMUsage("celeris-1-magnus", 100, 40, 10, False)


def _completion(data: dict[str, Any], label: str) -> Completion:
    return Completion(
        data=data,
        text=json.dumps(data),
        usage=_usage(),
        latency_ms=12.0,
        metrics={
            "label": label,
            "model": "celeris-1-magnus",
            "thinking": True,
            "reasoning_effort": "xhigh",
            "latency_ms": 12.0,
            "input_tokens": 100,
            "output_tokens": 40,
            "reasoning_tokens": 10,
            "cached_tokens": 0,
            "cost_usd": 0.000048,
            "cost_source": "price_table",
        },
    )


class ScriptedCompleter:
    """Deterministic stand-in for Celeris. Labels come from the compiler."""

    def __init__(self, *, dirty_until_fixed: bool = True, persist_warnings: bool = False) -> None:
        self.labels: list[str] = []
        self.prompts: list[str] = []
        self.dirty_until_fixed = dirty_until_fixed
        self.persist_warnings = persist_warnings
        self.fixed = False

    async def complete(self, prompt: str, *, label: str) -> Completion:
        self.labels.append(label)
        self.prompts.append(prompt)
        if label == "pass1":
            return _completion(self._pass1(prompt), label)
        if label == "pass2a":
            return _completion({"semantic_warnings": self._pass2a(prompt)}, label)
        if label == "pass2b":
            return _completion({"semantic_warnings": []}, label)
        if label == "fix":
            self.fixed = True
            return _completion({"Behaviors": self._fixed_behaviors(prompt)}, label)
        raise AssertionError(f"unexpected label {label}")

    async def close(self) -> None:
        return None

    def _pass1(self, prompt: str) -> dict[str, Any]:
        block = prompt.split("Behaviors:", 1)[-1]
        keys = []
        for line in block.splitlines():
            if line.startswith("- ") and ": " in line:
                keys.append(line[2:].split(":", 1)[0].strip())
        rules = {}
        for key in keys:
            rules[key] = {
                "header": f"When {key} applies",
                "always_on": False,
                "reads": ["scene: state"],
                "writes": ["scene: state"] if key != "Movement" else [],
            }
        edges = []
        if "CrateOpen" in keys and "Movement" in keys:
            edges.append({"from": "Movement", "to": "CrateOpen", "why": "opening follows arrival"})
        return {"rules": rules, "causal_edges": edges}

    def _pass2a(self, prompt: str) -> list[dict[str, Any]]:
        behaviors_txt = prompt.split("Raw Behaviors:", 1)[-1]
        if self.persist_warnings:
            dirty = True
        elif not self.dirty_until_fixed:
            dirty = False
        else:
            dirty = "DeadRule" in behaviors_txt
        if not dirty:
            return []
        return [{
            "kind": "dead_rule",
            "severity": "high",
            "rules": ["DeadRule"],
            "facet_or_topic": "absent observatory mechanic",
            "detail": "The governed objects are not in this scene.",
            "suggested_fix": "Delete the unreachable rule.",
        }]

    def _fixed_behaviors(self, prompt: str) -> dict[str, str]:
        behaviors = dict(SAMPLE_LEVEL["Behaviors"])
        if self.persist_warnings:
            behaviors["CrateOpen"] = "When the player opens the crate, mark it open and empty."
            return behaviors
        behaviors.pop("DeadRule", None)
        return behaviors


def _write_level(path: Path, level: dict[str, Any] | None = None) -> Path:
    path.write_text(json.dumps(level or SAMPLE_LEVEL, indent=2) + "\n", encoding="utf-8")
    return path


def test_find_cycles_detects_and_clears():
    cyclic = [
        {"from": "A", "to": "B"},
        {"from": "B", "to": "C"},
        {"from": "C", "to": "A"},
    ]
    cycles = find_cycles(cyclic)
    assert cycles
    assert set(cycles[0][:-1]) == {"A", "B", "C"}
    assert find_cycles([{"from": "A", "to": "B"}, {"from": "B", "to": "C"}]) == []


def test_blast_radius_and_topological_order():
    edges = [{"from": "A", "to": "B"}, {"from": "B", "to": "C"}]
    assert blast_radius("A", edges) == 2
    assert blast_radius("C", edges) == 0
    assert topological_order(["A", "B", "C"], edges, ["C", "B", "A"]) == ["A", "B", "C"]
    cyclic = [{"from": "A", "to": "B"}, {"from": "B", "to": "A"}]
    assert topological_order(["A", "B"], cyclic, ["B", "A"]) == ["B", "A"]


def test_pinned_always_on_merging():
    assert "Movement" in PINNED_ENGINE_ALWAYS_ON
    assert merge_always_on("Movement", False) is True
    assert merge_always_on("CrateOpen", False) is False
    assert merge_always_on("CrateOpen", True) is True
    rules, edges = normalize_pass1(
        {
            "rules": {
                "Movement": {"header": "When moving", "always_on": False, "reads": [], "writes": []},
                "CrateOpen": {"header": "When opening", "always_on": False, "reads": [], "writes": []},
            },
            "causal_edges": [{"from": "Movement", "to": "CrateOpen", "why": "after a step"}],
        },
        {"Movement": "walk", "CrateOpen": "open"},
    )
    assert rules["Movement"]["always_on"] is True
    assert rules["Movement"]["pinned_engine"] is True
    assert rules["CrateOpen"]["always_on"] is False
    assert edges == [{"from": "Movement", "to": "CrateOpen", "why": "after a step"}]


def test_json_extraction_and_behavior_validation():
    fenced = 'Here:\n```json\n{"Behaviors": {"Movement": "Walk."}}\n```\n'
    assert extract_json_object(fenced)["Behaviors"]["Movement"] == "Walk."
    with pytest.raises(DagCompilerError):
        extract_json_object("no json here")
    parsed = behaviors_from_fix_payload({"Behaviors": {"Movement": " Walk. ", "CrateOpen": "Open."}})
    assert parsed == {"Movement": "Walk.", "CrateOpen": "Open."}
    with pytest.raises(DagCompilerError):
        validate_behaviors({"bad key": "x"})
    with pytest.raises(DagCompilerError):
        validate_behaviors({"Movement": 3})
    with pytest.raises(DagCompilerError):
        load_level('{"Objects": {}}')
    diff = behaviors_diff(
        {"A": "one", "B": "two", "C": "three"},
        {"A": "one", "B": "TWO", "D": "four"},
    )
    assert diff["added"] == ["D"]
    assert diff["edited"] == ["B"]
    assert diff["removed"] == ["C"]
    assert diff["unchanged"] == ["A"]


@pytest.mark.asyncio
async def test_compile_and_lint_merges_pinned_and_dead_rule():
    completer = ScriptedCompleter()
    artifact = await compile_and_lint(
        behaviors=SAMPLE_LEVEL["Behaviors"],
        objects=SAMPLE_LEVEL["Objects"],
        completer=completer,
    )
    assert artifact["rules"]["Movement"]["always_on"] is True
    assert artifact["pinned_engine_keys"] == ["Movement"]
    assert artifact["graph_checks"]["edge_count"] == 1
    assert artifact["warning_counts_by_kind"]["dead_rule"] == 1
    assert not is_clean(artifact)
    assert completer.labels[0] == "pass1"
    assert set(completer.labels[1:]) == {"pass2a", "pass2b"}


@pytest.mark.asyncio
async def test_three_cycle_loop_runs_fix_until_clean(tmp_path: Path):
    completer = ScriptedCompleter()
    summary = await run_cycles(
        level=SAMPLE_LEVEL,
        completer=completer,
        cycles=3,
        report_dir=tmp_path,
    )
    assert "DeadRule" not in summary["behaviors"]
    assert summary["final_clean"] is True
    assert summary["stopped_early"] is True
    labels = completer.labels
    assert labels.count("fix") == 1
    assert labels.count("pass1") == 2  # dirty compile, then clean compile after fix
    assert (tmp_path / "cycle_01_compile.json").is_file()
    assert (tmp_path / "cycle_01_fix.json").is_file()
    assert (tmp_path / "cycle_01_diff.json").is_file()
    assert (tmp_path / "summary.json").is_file()
    diff = json.loads((tmp_path / "cycle_01_diff.json").read_text(encoding="utf-8"))
    assert diff["removed"] == ["DeadRule"]


@pytest.mark.asyncio
async def test_full_three_cycles_without_early_stop_and_final_verify():
    completer = ScriptedCompleter(persist_warnings=True)
    summary = await run_cycles(
        level=SAMPLE_LEVEL,
        completer=completer,
        cycles=3,
        early_stop=True,
    )
    # persist_warnings keeps DeadRule warnings even after a no-op-ish fix, so all 3 cycles run
    assert completer.labels.count("fix") == 3
    assert completer.labels.count("pass1") == 4  # 3 cycles + final verify
    assert summary["progression"][-1]["label"] == "final-verify"
    assert summary["final_clean"] is False


@pytest.mark.asyncio
async def test_early_stop_when_first_compile_is_clean():
    completer = ScriptedCompleter(dirty_until_fixed=False)
    summary = await run_cycles(level=SAMPLE_LEVEL, completer=completer, cycles=3)
    assert summary["stopped_early"] is True
    assert summary["final_clean"] is True
    assert "fix" not in completer.labels
    assert completer.labels.count("pass1") == 1
    assert [row["label"] for row in summary["progression"]] == ["cycle-1-compile"]


@pytest.mark.asyncio
async def test_no_early_stop_runs_all_compiles_when_already_clean():
    completer = ScriptedCompleter(dirty_until_fixed=False)
    summary = await run_cycles(
        level=SAMPLE_LEVEL, completer=completer, cycles=3, early_stop=False
    )
    assert summary["stopped_early"] is False
    assert "fix" not in completer.labels
    assert completer.labels.count("pass1") == 3


@pytest.mark.asyncio
async def test_lint_only_does_not_require_fix(tmp_path: Path):
    completer = ScriptedCompleter()
    summary = await run_lint_only(
        level=SAMPLE_LEVEL, completer=completer, report_dir=tmp_path
    )
    assert summary["mode"] == "lint-only"
    assert "fix" not in completer.labels
    assert (tmp_path / "lint_compile.json").is_file()
    assert (tmp_path / "summary.json").is_file()
    assert summary["compile"]["warning_counts_by_kind"]["dead_rule"] == 1


def test_cli_argument_handling(tmp_path: Path):
    level = tmp_path / "scene.json"
    args = parse_args([str(level)])
    assert args.cycles == 3
    assert args.model == "celeris-1-magnus"
    assert args.reasoning_effort == "xhigh"
    assert args.timeout == 300.0
    assert args.lint_only is False
    assert args.no_early_stop is False
    parsed = parse_args([
        str(level), "--cycles", "2", "--lint-only", "--report-dir", str(tmp_path / "r"),
        "--model", "celeris-1-magnus", "--reasoning-effort", "xhigh", "--timeout", "450",
    ])
    assert parsed.cycles == 2 and parsed.lint_only and parsed.timeout == 450.0
    with pytest.raises(SystemExit):
        parse_args([str(level), "--cycles", "0"])
    with pytest.raises(SystemExit):
        parse_args([str(level), "--in-place", "-o", str(tmp_path / "out.json")])
    with pytest.raises(SystemExit):
        parse_args([str(level), "--lint-only", "--in-place"])


def test_default_output_is_non_destructive(tmp_path: Path):
    level = tmp_path / "scene.json"
    assert default_output_path(level) == tmp_path / "scene_dag.json"
    report = tmp_path / "reports"
    assert default_output_path(level, report) == report / "scene_dag.json"
    args = parse_args([str(level)])
    args.level_path = level
    assert resolve_output_path(args) == tmp_path / "scene_dag.json"
    inplace = parse_args([str(level), "--in-place"])
    assert resolve_output_path(inplace) == level
    lint = parse_args([str(level), "--lint-only"])
    assert resolve_output_path(lint) is None


def test_cli_writes_sidecar_and_leaves_input_untouched(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    level_path = _write_level(tmp_path / "scene.json")
    original = level_path.read_text(encoding="utf-8")
    completer = ScriptedCompleter()
    code = main([str(level_path), "--cycles", "3", "--report-dir", str(tmp_path / "reports")], completer=completer)
    captured = capsys.readouterr()
    assert code == 0
    assert level_path.read_text(encoding="utf-8") == original
    out = tmp_path / "reports" / "scene_dag.json"
    assert out.is_file()
    written = json.loads(out.read_text(encoding="utf-8"))
    assert "DeadRule" not in written["Behaviors"]
    assert written["Objects"] == SAMPLE_LEVEL["Objects"]
    assert "cycle-1-compile" in captured.out
    assert "cost_usd" in captured.out


def test_cli_lint_only_and_in_place(tmp_path: Path):
    level_path = _write_level(tmp_path / "scene.json")
    original = json.loads(level_path.read_text(encoding="utf-8"))
    lint_code = main([str(level_path), "--lint-only"], completer=ScriptedCompleter())
    assert lint_code == 1  # dirty sample
    assert json.loads(level_path.read_text(encoding="utf-8")) == original
    assert not (tmp_path / "scene_dag.json").exists()

    clean_level = {
        **SAMPLE_LEVEL,
        "Behaviors": {
            "Movement": SAMPLE_LEVEL["Behaviors"]["Movement"],
            "CrateOpen": SAMPLE_LEVEL["Behaviors"]["CrateOpen"],
        },
    }
    clean_path = _write_level(tmp_path / "clean.json", clean_level)
    code = main(
        [str(clean_path), "--in-place"],
        completer=ScriptedCompleter(dirty_until_fixed=False),
    )
    assert code == 0
    rewritten = json.loads(clean_path.read_text(encoding="utf-8"))
    assert rewritten["Behaviors"] == clean_level["Behaviors"]


def test_cli_missing_file_and_help(tmp_path: Path):
    missing = tmp_path / "nope.json"
    assert main([str(missing)], completer=ScriptedCompleter()) == 2
    with pytest.raises(SystemExit) as exc:
        parse_args(["--help"])
    assert exc.value.code == 0


def test_prompts_stay_generic():
    from core.dag_compiler import prompts

    blob = "\n".join([
        prompts.PASS1_PROMPT,
        prompts.PASS2A_PROMPT,
        prompts.PASS2B_PROMPT,
        prompts.FIX_PROMPT,
    ])
    for banned in ("Hall of Three Lamps", "WestDoor", "Don't Wake", "CrateOpen", "observatory"):
        assert banned not in blob
    assert "Behaviors" in prompts.FIX_PROMPT
    assert "free-text" in prompts.FIX_PROMPT


def test_runtime_engine_does_not_import_dag_compiler():
    engine_root = Path(__file__).resolve().parents[1] / "core"
    for rel in ("main.py", "engine/orchestrator.py", "engine/session.py", "engine/__init__.py"):
        text = (engine_root / rel).read_text(encoding="utf-8")
        assert "dag_compiler" not in text
        assert "behavior_dag" not in text


def test_behaviors_sha256_is_order_independent():
    a = {"B": "two", "A": "one"}
    b = {"A": "one", "B": "two"}
    assert behaviors_sha256(a) == behaviors_sha256(b)
