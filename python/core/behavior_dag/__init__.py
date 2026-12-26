"""Compile-time Behavior DAG, facet linter, and runtime header selector.

Selected with BEHAVIOR_DAG=on (default off). When the flag is unset or off,
prompt layout, scheduling, and turn play stay exactly as they were.
"""

from .config import ENGINE_ALWAYS_ON, enabled
from .compile import (
    behaviors_sha256,
    clear_compile_cache,
    compile_now,
    lookup_compiled,
    schedule_compile,
)
from .dag import expand_causal, find_cycles, topological_order
from .linter import lint_compiled, lint_warnings_for_validate
from .runtime import TurnPlan, prepare_turn, split_for_prompt

__all__ = [
    "ENGINE_ALWAYS_ON",
    "TurnPlan",
    "behaviors_sha256",
    "clear_compile_cache",
    "compile_now",
    "enabled",
    "expand_causal",
    "find_cycles",
    "lint_compiled",
    "lint_warnings_for_validate",
    "lookup_compiled",
    "prepare_turn",
    "schedule_compile",
    "split_for_prompt",
    "topological_order",
]
