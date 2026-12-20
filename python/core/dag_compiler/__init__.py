"""Standalone offline Behavior DAG compiler and refactor CLI.

This package is invoked manually when authoring or refactoring a level. It does
not hook into the runtime game engine, prompt builder, or turn loop.

From python/:

  uv run python -m core.dag_compiler levels/98_magic_template.json
  uv run python -m core.dag_compiler levels/98_magic_template.json --cycles 3 --report-dir reports/magic
  uv run python -m core.dag_compiler levels/98_magic_template.json --lint-only
  uv run python -m core.dag_compiler levels/98_magic_template.json -o out/level_dag.json
  uv run python -m core.dag_compiler levels/98_magic_template.json --in-place --no-early-stop

Each cycle compiles free-text Behaviors into a DAG (headers, always_on, reads/writes,
same-turn causal edges), runs semantic lint, then rewrites only the warned rules.
Default: 3 cycles, stop early at 0 warnings and 0 cycles, write <stem>_dag.json.
"""

from .cli import main
from .compile import compile_and_lint
from .dag import blast_radius, find_cycles, topological_order
from .loop import run_cycles, run_lint_only
from .pinned import PINNED_ENGINE_ALWAYS_ON

__all__ = [
    "PINNED_ENGINE_ALWAYS_ON",
    "blast_radius",
    "compile_and_lint",
    "find_cycles",
    "main",
    "run_cycles",
    "run_lint_only",
    "topological_order",
]
