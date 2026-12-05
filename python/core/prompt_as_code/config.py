"""Knobs whose right default is still an open question for the owner.

PROMPT_AS_CODE selects this builder (default off). The three options below
change the compiled text. They are read at call time, not at import.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw not in {"off", "false", "0", "no"}


def enabled() -> bool:
    """True only when PROMPT_AS_CODE is on/true/1/yes. Unset means off."""
    return _env_flag("PROMPT_AS_CODE", False)


@dataclass(frozen=True)
class PromptAsCodeConfig:
    """Compile-time options. Defaults are the choices used until the owner answers.

    show_headers: the model sees Name / When / Prescribes / Text.
        Hiding them also hides dynamic guards, so a rule would look always-on.
    glossary_prose: "stored" emits definition, role, and invariants as written.
        Level text is English. "en" prefers definition_en, role_en, and
        invariants_en when a level also carries those fields.
    drop_static_false: drop a rule only when its whole guard is the word never.
        Every other When, including one that talks about tick or turn, is prose.
    rename: alpha-rename pairs applied to concept ids and prose. Empty is a no-op.
        Rule ids are not renamed; the engine matches them in PersistencyKeys.
    """

    show_headers: bool = True
    glossary_prose: str = "stored"
    drop_static_false: bool = True
    rename: tuple[tuple[str, str], ...] = ()

    def fingerprint(self) -> str:
        prose = self.glossary_prose if self.glossary_prose in {"stored", "en"} else "stored"
        return (
            f"headers={int(self.show_headers)}|prose={prose}|"
            f"drop={int(self.drop_static_false)}|rename={list(self.rename)}"
        )


def config_from_env() -> PromptAsCodeConfig:
    prose = os.getenv("PROMPT_AS_CODE_GLOSSARY_PROSE", "stored").strip().lower() or "stored"
    if prose not in {"stored", "en"}:
        prose = "stored"
    return PromptAsCodeConfig(
        show_headers=_env_flag("PROMPT_AS_CODE_HEADERS", True),
        glossary_prose=prose,
        drop_static_false=_env_flag("PROMPT_AS_CODE_DROP_FALSE_GUARDS", True),
    )
