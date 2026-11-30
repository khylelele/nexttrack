"""Recommendation strategies. Each exposes next_track(tracks, preferences, exclude) and
returns the API result dict, or None when no candidate remains.

RandomStrategy   - prototype and evaluation baseline (works offline).
SimilarityStrategy - first real strategy: aggregate ListenBrainz similar recordings across
                   the input tracks (latest counts most), then filter and score by the
                   user's preferences. Weights start equal, as in the report (section 3.5).
"""
import random

from django.conf import settings

# Placeholder catalogue for the random baseline: (id, title, artist).
CATALOGUE = [
    ('mbid-1', 'Track One', 'Artist A'), ('mbid-2', 'Track Two', 'Artist B'),
    ('mbid-3', 'Track Three', 'Artist C'), ('mbid-4', 'Track Four', 'Artist A'),
    ('mbid-5', 'Track Five', 'Artist D'), ('mbid-6', 'Track Six', 'Artist E'),
    ('mbid-7', 'Track Seven', 'Artist B'), ('mbid-8', 'Track Eight', 'Artist F'),
]


class RandomStrategy:
    name = 'random'

    def __init__(self, rng=None):
        self.rng = rng or random.Random()

    def next_track(self, tracks, preferences, exclude):
        blocked = set(tracks) | set(exclude)
        candidates = [c for c in CATALOGUE if c[0] not in blocked]
        if not candidates:
            return None
        picks = self.rng.sample(candidates, k=min(3, len(candidates)))
        best, alts = picks[0], picks[1:]
        return {
            'track': {'id': best[0], 'title': best[1], 'artist': best[2]},
            'score': None,
            'reasons': ['random baseline (prototype)'],
            'alternatives': [a[0] for a in alts],
        }


class SimilarityStrategy:
    """Artist-level co-listening similarity, then track-level scoring.

    For each input track: find its artist, find similar artists (ListenBrainz), take their
    most popular recordings as candidates, then score (see the report, section 3.5).
    """
    name = 'similarity'
    W_SIMILARITY = 1.0   # w_s
    W_TAG = 1.0          # w_t
    W_REPEAT = 1.0       # w_r  (scaled by the diversity preference)
    ARTIST_TAG_FACTOR = 0.5  # an artist-level tag is weaker evidence than a recording-level one
    POOL = 40            # candidates whose metadata is fetched
    # Similar artists per input track and top recordings per artist come from settings
    # (NEXTTRACK_N_ARTISTS, NEXTTRACK_N_RECORDINGS) to keep upstream calls tunable.

    def __init__(self, client):
        self.client = client

    def next_track(self, tracks, preferences, exclude):
        blocked = set(tracks) | set(exclude)
        discovery = preferences.get('discovery', 0.5)
        diversity = preferences.get('diversity', 0.5)
        n = len(tracks)
        n_artists, n_recordings = settings.NEXTTRACK_N_ARTISTS, settings.NEXTTRACK_N_RECORDINGS
        input_meta = self.client.recording_metadata(tracks)
        input_artists = {a for t in tracks for a in input_meta.get(t, {}).get('artist_mbids', [])}

        sim, source = {}, {}
        for idx, seed in enumerate(tracks):
            weight = 1.0 / (1 + (n - 1 - idx))  # latest track = 1, the one before = 1/2, ...
            seed_artists = input_meta.get(seed, {}).get('artist_mbids', [])
            if not seed_artists:
                continue
            # the seed artist itself counts as fully similar; the diversity penalty handles repeats
            related = [{'mbid': seed_artists[0], 'score': 1.0, 'name': input_meta[seed]['artist']}]
            sims = self.client.similar_artists(seed_artists[0], limit=n_artists)
            top = max((s['score'] for s in sims), default=1.0) or 1.0
            related += [{**s, 'score': s['score'] / top} for s in sims]
            for art in related:
                recs = self.client.top_recordings(art['mbid'], limit=n_recordings)
                max_listens = max((r['listens'] for r in recs), default=1) or 1
                for r in recs:
                    if r['mbid'] in blocked:
                        continue
                    popularity = r['listens'] / max_listens
                    # low discovery favours popular tracks; high discovery treats them equally
                    value = weight * art['score'] * ((1 - discovery) * popularity + discovery * 0.5)
                    if value > sim.get(r['mbid'], 0.0):
                        sim[r['mbid']] = value
                        source[r['mbid']] = art['name'] or seed
        if not sim:
            return None

        pool = sorted(sim, key=sim.get, reverse=True)[:self.POOL]
        meta = self.client.recording_metadata(pool)
        wanted = {t.lower() for t in preferences.get('tags', [])}
        era = preferences.get('era')
        allow_unknown_year = settings.NEXTTRACK_ERA_ALLOW_UNKNOWN
        empty = {'title': '', 'artist': '', 'artist_mbids': [], 'year': None,
                 'recording_tags': [], 'artist_tags': []}

        ranked = []
        for mbid in pool:
            m = {**empty, **(meta.get(mbid) or {})}
            if era:
                if m['year'] is None:
                    if not allow_unknown_year:
                        continue  # strict by default: an unknown year cannot be shown to be in the era
                elif not (era[0] <= m['year'] <= era[1]):
                    continue
            score = self.W_SIMILARITY * sim[mbid]
            reasons = [f'similar listeners also play {source[mbid]}']
            rec_hits = sorted(wanted & set(m['recording_tags']))
            art_hits = sorted((wanted & set(m['artist_tags'])) - set(rec_hits))
            if rec_hits or art_hits:
                score += self.W_TAG * (len(rec_hits) + self.ARTIST_TAG_FACTOR * len(art_hits)) / len(wanted)
            if rec_hits:
                reasons.append(f"tag: {', '.join(rec_hits)} (recording)")
            if art_hits:
                reasons.append(f"tag: {', '.join(art_hits)} (artist)")
            if set(m['artist_mbids']) & input_artists:
                score -= self.W_REPEAT * diversity
                reasons.append('same artist as an input track (penalised)')
            ranked.append((score, mbid, m, reasons))
        if not ranked:
            return None
        ranked.sort(key=lambda r: r[0], reverse=True)
        score, mbid, m, reasons = ranked[0]
        return {
            'track': {'id': mbid, 'title': m['title'], 'artist': m['artist']},
            'score': round(score, 3),
            'reasons': reasons,
            'alternatives': [r[1] for r in ranked[1:3]],
        }


_client = None


def get_strategy():
    """Pick the strategy from settings. The ListenBrainz client is shared so its cache is reused."""
    global _client
    if settings.NEXTTRACK_STRATEGY == 'similarity':
        from .lb_client import ListenBrainzClient
        if _client is None:
            _client = ListenBrainzClient()
        return SimilarityStrategy(_client)
    return RandomStrategy()
