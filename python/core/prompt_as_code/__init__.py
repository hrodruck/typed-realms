"""Prompt-as-code builder.

Selected with PROMPT_AS_CODE=on (default off). The historical builder in
core.prompts.prompt_builder is unchanged and remains the default.
"""

from .builder import build_arrival_prompt, build_initial_prompt, build_turn_prompt
from .compile import alpha_rename, clear_compile_cache, compile_program
from .config import PromptAsCodeConfig, config_from_env, enabled

__all__ = [
    "PromptAsCodeConfig",
    "alpha_rename",
    "build_arrival_prompt",
    "build_initial_prompt",
    "build_turn_prompt",
    "clear_compile_cache",
    "compile_program",
    "config_from_env",
    "enabled",
]
