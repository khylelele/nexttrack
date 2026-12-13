"""Ranking metrics for next-track prediction. Each case has one true next track."""


def hit_at_k(ranked, target, k=10):
    """1 if target is among the first k items of ranked, else 0."""
    return 1 if target in list(ranked)[:k] else 0


def reciprocal_rank(ranked, target, k=10):
    """1 / (1-based position of target) within the first k items, else 0.
    Averaging this over cases gives MRR@k."""
    for pos, item in enumerate(list(ranked)[:k], start=1):
        if item == target:
            return 1.0 / pos
    return 0.0


def hit_rate_at_k(cases, k=10):
    """Mean hit_at_k over [(ranked, target), ...]; 0.0 for no cases."""
    cases = list(cases)
    return sum(hit_at_k(r, t, k) for r, t in cases) / len(cases) if cases else 0.0


def mean_reciprocal_rank(cases, k=10):
    """MRR@k over [(ranked, target), ...]; 0.0 for no cases."""
    cases = list(cases)
    return sum(reciprocal_rank(r, t, k) for r, t in cases) / len(cases) if cases else 0.0


def coverage(ranked_lists, catalogue, k=10):
    """Share of the catalogue that appears in at least one top-k list.

    Only recommended items that are in the catalogue count, so the value is between 0 and 1.
    Returns (share, number_covered, catalogue_size).
    """
    catalogue = set(catalogue)
    if not catalogue:
        return 0.0, 0, 0
    seen = {item for ranked in ranked_lists for item in list(ranked)[:k]} & catalogue
    return len(seen) / len(catalogue), len(seen), len(catalogue)
