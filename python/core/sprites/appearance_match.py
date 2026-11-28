"""Ask Jev whether a new sprite description matches one already drawn.

Python applies the threshold. Jev only returns P(same appearance).
"""

from __future__ import annotations

import os
from typing import Protocol


SAME_TRUE = (
    "Same subject and the same visible traits. "
    "Synonyms and extra adjectives that do not change the picture count."
)
SAME_FALSE = (
    "A difference the sprite would have to show, including color, species, "
    "pose, injury, clothing, or a held object."
)

# Stay under the 32k token request budget. One request is enough for the
# current cache; chunks keep the same accept rule when it grows.
_MAX_QUESTIONS = 40
_MAX_BATCH_CHARS = 60_000


class AppearanceJudge(Protocol):
    async def same_appearance(
        self, description: str, candidates: dict[str, str]
    ) -> dict[str, float]:
        """Cache key to P(same appearance), from 0 to 1."""


def decide_match(
    scores: dict[str, float],
    min_noul: float,
    margin: float,
) -> tuple[str | None, str]:
    """Return (winning cache key, outcome).

    Outcome is "hit", "miss", or "ambiguous". A close pair is a miss so two
    different creatures are not drawn with one image.
    """
    if not scores:
        return None, "miss"
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_key, top = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if top < min_noul:
        return None, "miss"
    if top - second < margin:
        return None, "ambiguous"
    return top_key, "hit"


def chunk_candidates(
    candidates: dict[str, str],
    max_questions: int = _MAX_QUESTIONS,
    max_chars: int = _MAX_BATCH_CHARS,
) -> list[list[tuple[str, str]]]:
    """Split candidates into batches that fit one System One request."""
    batches: list[list[tuple[str, str]]] = []
    batch: list[tuple[str, str]] = []
    size = 0
    for item in candidates.items():
        cost = len(item[1]) + len(SAME_TRUE) + len(SAME_FALSE) + 80
        if batch and (len(batch) >= max_questions or size + cost > max_chars):
            batches.append(batch)
            batch = []
            size = 0
        batch.append(item)
        size += cost
    if batch:
        batches.append(batch)
    return batches


class JevAppearanceJudge:
    """One System One request (or several chunks) of Noul questions."""

    def __init__(self, model: str | None = None):
        self.model = model or os.getenv("TYPESAFE_DEFAULT_MODEL", "jev-latest")

    async def same_appearance(
        self, description: str, candidates: dict[str, str]
    ) -> dict[str, float]:
        if not candidates:
            return {}
        from typesafe_sdk import AsyncTypeSafeClient, Noul, NoulCriteria

        criteria = NoulCriteria(true=SAME_TRUE, false=SAME_FALSE)
        state = f'New sprite description:\n"{description}"'
        scores: dict[str, float] = {}
        async with AsyncTypeSafeClient(model=self.model) as client:
            for batch in chunk_candidates(candidates):
                questions = {}
                names: dict[str, str] = {}
                for index, (key, cached) in enumerate(batch):
                    name = f"c{index}"
                    names[name] = key
                    questions[name] = Noul(
                        instructions=f'Cached description: "{cached}". Same appearance?',
                        criteria=criteria,
                    )
                result = await client.system_one(state, questions)
                for name, key in names.items():
                    answer = result.nouls.get(name)
                    if answer is None:
                        raise RuntimeError(f"Jev response missing noul {name}")
                    scores[key] = float(answer.noul)
        return scores


def judge_from_env() -> AppearanceJudge | None:
    """Build a Jev judge when a key is configured. Missing key disables matching."""
    key = os.getenv("TYPESAFE_API_KEY", "").strip()
    if not key:
        return None
    return JevAppearanceJudge()
