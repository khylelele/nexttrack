"""Score a recommender strategy on sessions, using the strategy's own rank() method."""
from . import metrics

CONTEXT = 5  # input tracks per case
DEFAULT_PREFERENCES = {'discovery': 0.5, 'diversity': 0.5, 'tags': []}


def make_cases(sessions, context=CONTEXT):
    """One case per session: (input_tracks, target).

    target is the session's last track. input_tracks are the up to `context` most recent
    distinct tracks before it, oldest first (the order the API expects), leaving out the
    target itself, which the API would otherwise block. Sessions with no input are skipped.
    """
    cases = []
    for session in sessions:
        target, history = session[-1], session[:-1]
        inputs = []
        for mbid in reversed(history):
            if mbid != target and mbid not in inputs:
                inputs.append(mbid)
            if len(inputs) == context:
                break
        if inputs:
            cases.append((list(reversed(inputs)), target))
    return cases


def evaluate(strategy, cases, catalogue, k=10, preferences=None, errors=(Exception,)):
    """Run strategy.rank() on every case and return a results dict.

    A case where the strategy returns nothing counts as a miss ('no_recommendation'). A case
    whose call raises one of `errors` (e.g. an upstream failure) also counts as a miss and is
    counted under 'errors', so one bad case does not stop the run.
    """
    prefs = preferences or DEFAULT_PREFERENCES
    scored, ranked_lists = [], []
    failed = 0
    for inputs, target in cases:
        try:
            rows = strategy.rank(inputs, prefs, [])
        except errors:
            failed += 1
            rows = []
        ids = [r['id'] for r in rows][:k]
        scored.append((ids, target))
        ranked_lists.append(ids)
    share, covered, size = metrics.coverage(ranked_lists, catalogue, k)
    return {
        'cases': len(cases),
        'k': k,
        'hit_rate': metrics.hit_rate_at_k(scored, k),
        'mrr': metrics.mean_reciprocal_rank(scored, k),
        'coverage': share,
        'covered': covered,
        'catalogue': size,
        'no_recommendation': sum(1 for ids, _ in scored if not ids) - failed,
        'errors': failed,
    }
