"""Score a recommender strategy on sessions, using the strategy's own rank() method."""
import random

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


def top_artists(rows, k):
    """The first k different artist MBIDs of ranked rows, in rank order."""
    seen = []
    for row in rows:
        for artist in row.get('artist_mbids') or []:
            if artist not in seen:
                seen.append(artist)
    return seen[:k]


class RandomArtists:
    """Artist-level random baseline: random artists from the log, never one of the inputs."""
    name = 'random'
    LIST = 50  # more than any cut-off k

    def __init__(self, catalogue, seed=0):
        self.catalogue = sorted(catalogue)
        self.rng = random.Random(seed)

    def rank(self, tracks, preferences, exclude, artist_seeds=None):
        blocked = set(artist_seeds or [])
        pool = [a for a in self.catalogue if a not in blocked]
        picks = self.rng.sample(pool, k=min(self.LIST, len(pool)))
        return [{'id': a, 'title': '', 'artist': '', 'artist_mbids': [a], 'score': None,
                 'reasons': ['random artist from the log']} for a in picks]


def evaluate(strategy, cases, catalogue, k=10, preferences=None, errors=(Exception,), level='recording'):
    """Run strategy.rank() on every case and return a results dict.

    level 'recording': inputs and target are recording IDs, and the ranked list is recording IDs.
    level 'artist': inputs and target are artist MBIDs; the strategy ranks from artist seeds and
    the ranked list is the first k different artists of its recommendations, so a hit means the
    true next artist is among them.

    A case where the strategy returns nothing counts as a miss ('no_recommendation'). A case
    whose call raises one of `errors` (e.g. an upstream failure) also counts as a miss and is
    counted under 'errors', so one bad case does not stop the run.
    """
    prefs = preferences or DEFAULT_PREFERENCES
    scored, ranked_lists = [], []
    failed = 0
    for inputs, target in cases:
        try:
            if level == 'artist':
                rows = strategy.rank([], prefs, [], artist_seeds=inputs)
            else:
                rows = strategy.rank(inputs, prefs, [])
        except errors:
            failed += 1
            rows = []
        ids = top_artists(rows, k) if level == 'artist' else [r['id'] for r in rows][:k]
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
