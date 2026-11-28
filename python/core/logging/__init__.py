"""Logging utilities for the Prompt Warrior core engine.

This package handles persistent, player-invisible logging of internal
engine activity (primarily LLM simulator interactions).

Nothing from here is ever exposed through the thin client API.
"""

from .llm_interactions import (
    get_llm_logs_dir,
    get_session_log_dir,
    log_llm_interaction,
)
from .metrics import get_metrics, log_structured, log_error, Metrics

__all__ = [
    "get_llm_logs_dir",
    "get_session_log_dir",
    "log_llm_interaction",
    "get_metrics",
    "log_structured",
    "log_error",
    "Metrics",
]
