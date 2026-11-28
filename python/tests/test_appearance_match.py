"""Decision rule for sprite appearance matches. No network."""

from core.sprites.appearance_match import chunk_candidates, decide_match


def test_decide_match_requires_margin():
    winner, outcome = decide_match({"a": 0.91, "b": 0.80}, min_noul=0.85, margin=0.15)
    assert winner is None
    assert outcome == "ambiguous"


def test_decide_match_accepts_a_clear_winner():
    winner, outcome = decide_match({"a": 0.96, "b": 0.40}, min_noul=0.85, margin=0.15)
    assert winner == "a"
    assert outcome == "hit"


def test_decide_match_rejects_a_weak_top_score():
    winner, outcome = decide_match({"a": 0.70}, min_noul=0.85, margin=0.15)
    assert winner is None
    assert outcome == "miss"


def test_chunk_candidates_splits_long_catalogs():
    candidates = {f"k{i}": "blue slime " * 20 for i in range(50)}
    batches = chunk_candidates(candidates, max_questions=40, max_chars=10_000)
    assert len(batches) > 1
    assert sum(len(batch) for batch in batches) == 50
