"""Recommendation strategies.

Each strategy exposes:
  rank(tracks, preferences, exclude, artist_seeds=None) -> list of rows, best first, where a row is
      {'id', 'title', 'artist', 'artist_mbids', 'score', 'reasons'}; [] when no candidate remains.
      artist_seeds (artist MBIDs) replaces `tracks` as the input: used by the artist-level
      offline evaluation.
  next_track(tracks, preferences, exclude) -> the API result dict (best row plus up to two
      alternative IDs), or None when no candidate remains.

RandomStrategy     - prototype and evaluation baseline (works offline, placeholder catalogue).
PopularityStrategy - evaluation baseline: same ListenBrainz candidate pool and filters as the
                     similarity strategy, ranked only by p(c), a recording's listen count divided
                     by the highest count among that artist's retrieved recordings.
SimilarityStrategy - main strategy: aggregate ListenBrainz similar artists across the input
                     tracks (latest counts most), then filter and score by the user's
                     preferences. Weights start equal, as in the report (section 3.5).
"""
import math
import random

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

# score(c) = w_s*S + w_t*T - w_r*R; each weight comes from a setting.
WEIGHT_SETTINGS = ('NEXTTRACK_W_SIMILARITY', 'NEXTTRACK_W_TAGS', 'NEXTTRACK_W_REPEAT')


def weight_errors():
    """Messages for weight settings that are not non-negative finite numbers ([] when all valid)."""
    errors = []
    for name in WEIGHT_SETTINGS:
        value = getattr(settings, name, 1.0)
        ok = (isinstance(value, (int, float)) and not isinstance(value, bool)
              and math.isfinite(value) and value >= 0)
        if not ok:
            errors.append(f'{name} must be a non-negative number, got {value!r}.')
    return errors


def scoring_weights():
    """(w_s, w_t, w_r) from settings; ImproperlyConfigured if any is invalid."""
    errors = weight_errors()
    if errors:
        raise ImproperlyConfigured(' '.join(errors))
    return tuple(float(getattr(settings, name, 1.0)) for name in WEIGHT_SETTINGS)

# Placeholder catalogue for the random baseline: (id, title, artist).
CATALOGUE = [
    ('mbid-1', 'Track One', 'Artist A'), ('mbid-2', 'Track Two', 'Artist B'),
    ('mbid-3', 'Track Three', 'Artist C'), ('mbid-4', 'Track Four', 'Artist A'),
    ('mbid-5', 'Track Five', 'Artist D'), ('mbid-6', 'Track Six', 'Artist E'),
    ('mbid-7', 'Track Seven', 'Artist B'), ('mbid-8', 'Track Eight', 'Artist F'),
]


def result_from_rows(rows):
    """API result from ranked rows: the best row plus up to two alternative IDs."""
    if not rows:
        return None
    best = rows[0]
    return {
        'track': {'id': best['id'], 'title': best['title'], 'artist': best['artist']},
        'score': best['score'],
        'reasons': best['reasons'],
        'alternatives': [r['id'] for r in rows[1:3]],
    }


class RandomStrategy:
    name = 'random'

    def __init__(self, rng=None):
        self.rng = rng or random.Random()

    def rank(self, tracks, preferences, exclude, artist_seeds=None):
        blocked = set(tracks) | set(exclude)
        candidates = [c for c in CATALOGUE if c[0] not in blocked]
        picks = self.rng.sample(candidates, k=len(candidates))
        return [{'id': c[0], 'title': c[1], 'artist': c[2], 'artist_mbids': [], 'score': None,
                 'reasons': ['random baseline (prototype)']} for c in picks]

    def next_track(self, tracks, preferences, exclude):
        return result_from_rows(self.rank(tracks, preferences, exclude))


EMPTY_META = {'title': '', 'artist': '', 'artist_mbids': [], 'year': None,
              'recording_tags': [], 'artist_tags': []}


class ListenBrainzPoolStrategy:
    """Candidate retrieval shared by the ListenBrainz-based strategies.

    For each input track: find its artist, find similar artists (ListenBrainz), take their
    most popular recordings as candidates. Input and excluded tracks are dropped, the pool is
    the POOL candidates with the highest similarity, and the era filter is applied to it.
    Subclasses only rank the pool, so baselines and the main strategy see the same candidates.
    """
    POOL = 40  # candidates whose metadata is fetched
    # Similar artists per input track and top recordings per artist come from settings
    # (NEXTTRACK_N_ARTISTS, NEXTTRACK_N_RECORDINGS) to keep upstream calls tunable.

    def __init__(self, client):
        self.client = client

    def candidate_pool(self, tracks, preferences, exclude, artist_seeds=None):
        """Return (pool, info) or None when nothing can be retrieved.

        The seeds are normally the artists of the input `tracks`. With `artist_seeds` (a list of
        artist MBIDs, oldest first) they are those artists directly and `tracks` is ignored; this
        is used by the artist-level offline evaluation, whose listening data has no recording IDs.

        pool: [(mbid, metadata)] in similarity order, already era-filtered.
        info: {'cands': {mbid: {'sim', 'source', 'popularity', 'listens', 'pop_artist'}},
               'input_artists': set of artist MBIDs of the input tracks}
        """
        discovery = preferences.get('discovery', 0.5)
        n_artists, n_recordings = settings.NEXTTRACK_N_ARTISTS, settings.NEXTTRACK_N_RECORDINGS
        # seeds: (recency weight, artist MBID, artist name, fallback label), oldest first
        seeds = []
        if artist_seeds is None:
            blocked = set(tracks) | set(exclude)
            n = len(tracks)
            input_meta = self.client.recording_metadata(tracks)
            input_artists = {a for t in tracks for a in input_meta.get(t, {}).get('artist_mbids', [])}
            for idx, seed in enumerate(tracks):
                weight = 1.0 / (1 + (n - 1 - idx))  # latest track = 1, the one before = 1/2, ...
                seed_artists = input_meta.get(seed, {}).get('artist_mbids', [])
                if seed_artists:
                    seeds.append((weight, seed_artists[0], input_meta[seed]['artist'], seed))
        else:
            blocked = set(exclude)
            n = len(artist_seeds)
            input_artists = set(artist_seeds)
            for idx, artist in enumerate(artist_seeds):
                seeds.append((1.0 / (1 + (n - 1 - idx)), artist, '', artist))

        sim, source, pop = {}, {}, {}
        for weight, seed_artist, seed_name, seed in seeds:
            # the seed artist itself counts as fully similar; the diversity penalty handles repeats
            related = [{'mbid': seed_artist, 'score': 1.0, 'name': seed_name}]
            sims = self.client.similar_artists(seed_artist, limit=n_artists)
            top = max((s['score'] for s in sims), default=1.0) or 1.0
            related += [{**s, 'score': s['score'] / top} for s in sims]
            for art in related:
                recs = self.client.top_recordings(art['mbid'], limit=n_recordings)
                max_listens = max((r['listens'] for r in recs), default=1) or 1
                for r in recs:
                    if r['mbid'] in blocked:
                        continue
                    popularity = r['listens'] / max_listens  # p(c): relative to this artist's top
                    # low discovery favours popular tracks; high discovery treats them equally
                    value = weight * art['score'] * ((1 - discovery) * popularity + discovery * 0.5)
                    if value > sim.get(r['mbid'], 0.0):
                        sim[r['mbid']] = value
                        source[r['mbid']] = art['name'] or seed
                    if popularity > pop.get(r['mbid'], {}).get('popularity', -1.0):
                        pop[r['mbid']] = {'popularity': popularity, 'listens': r['listens'],
                                          'pop_artist': art['name'] or '', 'pop_artist_mbid': art['mbid']}
        if not sim:
            return None

        ids = sorted(sim, key=sim.get, reverse=True)[:self.POOL]
        meta = self.client.recording_metadata(ids)
        era = preferences.get('era')
        allow_unknown_year = settings.NEXTTRACK_ERA_ALLOW_UNKNOWN
        pool = []
        for mbid in ids:
            m = {**EMPTY_META, **(meta.get(mbid) or {})}
            if era:
                if m['year'] is None:
                    if not allow_unknown_year:
                        continue  # strict by default: an unknown year cannot be shown to be in the era
                elif not (era[0] <= m['year'] <= era[1]):
                    continue
            pool.append((mbid, m))
        cands = {mbid: {'sim': sim[mbid], 'source': source[mbid], **pop[mbid]} for mbid in ids}
        return pool, {'cands': cands, 'input_artists': input_artists}

    def next_track(self, tracks, preferences, exclude):
        return result_from_rows(self.rank(tracks, preferences, exclude))


class PopularityStrategy(ListenBrainzPoolStrategy):
    """Baseline: the similarity strategy's candidate pool, ranked only by p(c).

    p(c) = listen count / highest listen count among that artist's retrieved recordings.
    No similarity, tag or diversity terms. Every artist's top recording has p = 1, so ties are
    broken by the raw listen count, then by pool order.
    """
    name = 'popularity'

    def rank(self, tracks, preferences, exclude, artist_seeds=None):
        found = self.candidate_pool(tracks, preferences, exclude, artist_seeds)
        if found is None:
            return []
        pool, info = found
        rows = []
        for mbid, m in pool:
            c = info['cands'][mbid]
            artist = m['artist'] or c['pop_artist']
            if c['popularity'] >= 1.0:
                reason = f'most listened recording by {artist}'
            else:
                reason = f"{c['popularity']:.0%} of the listens of {artist}'s most listened recording"
            rows.append({'id': mbid, 'title': m['title'], 'artist': m['artist'],
                         'artist_mbids': m['artist_mbids'] or [c['pop_artist_mbid']],
                         'score': round(c['popularity'], 3), 'reasons': [reason],
                         '_key': (c['popularity'], c['listens'])})
        rows.sort(key=lambda r: r['_key'], reverse=True)  # stable: equal keys keep pool order
        for r in rows:
            del r['_key']
        return rows


class SimilarityStrategy(ListenBrainzPoolStrategy):
    """Artist-level co-listening similarity, then track-level scoring (report, section 3.5).

    score(c) = w_s*S + w_t*T - w_r*R, where
      S = similarity (seed-artist similarity x popularity/discovery blend x recency weight),
      T = share of wanted tags matched (recording tags count 1, artist-only tags 0.5),
      R = the diversity preference if c shares an artist with an input track, else 0,
    and the weights come from NEXTTRACK_W_SIMILARITY, NEXTTRACK_W_TAGS, NEXTTRACK_W_REPEAT.
    Reasons are the terms that contribute, largest weighted contribution first.
    """
    name = 'similarity'
    ARTIST_TAG_FACTOR = 0.5  # an artist-level tag is weaker evidence than a recording-level one

    def rank(self, tracks, preferences, exclude, artist_seeds=None):
        w_s, w_t, w_r = scoring_weights()  # validated before any upstream call
        found = self.candidate_pool(tracks, preferences, exclude, artist_seeds)
        if found is None:
            return []
        pool, info = found
        diversity = preferences.get('diversity', 0.5)
        wanted = {t.lower() for t in preferences.get('tags', [])}
        input_artists = info['input_artists']

        ranked = []
        for mbid, m in pool:
            c = info['cands'][mbid]
            rec_hits = sorted(wanted & set(m['recording_tags']))
            art_hits = sorted((wanted & set(m['artist_tags'])) - set(rec_hits))
            S = c['sim']
            T = (len(rec_hits) + self.ARTIST_TAG_FACTOR * len(art_hits)) / len(wanted) if wanted else 0.0
            R = diversity if set(m['artist_mbids']) & input_artists else 0.0
            # same operation order as the original fixed-weight code, so default weights give
            # bit-identical scores
            score = w_s * S
            if rec_hits or art_hits:
                score += w_t * T
            if R:
                score -= w_r * R
            # (weighted contribution, reason) per term; the tag term is split by source
            terms = [(w_s * S, f"similar listeners also play {c['source']}")]
            if rec_hits:
                terms.append((w_t * len(rec_hits) / len(wanted), f"tag: {', '.join(rec_hits)} (recording)"))
            if art_hits:
                terms.append((w_t * self.ARTIST_TAG_FACTOR * len(art_hits) / len(wanted),
                              f"tag: {', '.join(art_hits)} (artist)"))
            if R:
                terms.append((-w_r * R, 'same artist as an input track (penalised)'))
            terms.sort(key=lambda t: abs(t[0]), reverse=True)  # stable for equal sizes
            reasons = [reason for value, reason in terms if value != 0]
            if not reasons:
                reasons = ['no weighted term contributed (all applicable weights are 0)']
            ranked.append((score, mbid, m, reasons, m['artist_mbids'] or [c['pop_artist_mbid']]))
        ranked.sort(key=lambda r: r[0], reverse=True)
        return [{'id': mbid, 'title': m['title'], 'artist': m['artist'], 'artist_mbids': artist_mbids,
                 'score': round(score, 3), 'reasons': reasons}
                for score, mbid, m, reasons, artist_mbids in ranked]


# Strategies that need the ListenBrainz client, by NEXTTRACK_STRATEGY name.
LB_STRATEGIES = {'similarity': SimilarityStrategy, 'popularity': PopularityStrategy}
STRATEGY_NAMES = ('random', *LB_STRATEGIES)


def strategy_error(name):
    """A message if `name` is not a known strategy, else None."""
    if name in STRATEGY_NAMES:
        return None
    return f'Unknown strategy {name!r}; choose one of: {", ".join(STRATEGY_NAMES)}.'


_client = None


def get_strategy(name=None):
    """Pick the strategy by name (default: settings.NEXTTRACK_STRATEGY).

    The ListenBrainz client is shared so its cache is reused. An unknown name raises
    ImproperlyConfigured instead of silently falling back to the random baseline.
    """
    global _client
    name = name or settings.NEXTTRACK_STRATEGY
    error = strategy_error(name)
    if error:
        raise ImproperlyConfigured(error)
    if name in LB_STRATEGIES:
        from .lb_client import ListenBrainzClient
        if _client is None:
            _client = ListenBrainzClient()
        return LB_STRATEGIES[name](_client)
    return RandomStrategy()
