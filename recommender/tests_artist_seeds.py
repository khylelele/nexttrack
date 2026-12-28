"""Artist-seeded ranking: the seeds are artist MBIDs, not recordings (artist-level evaluation)."""
from django.test import SimpleTestCase

from .strategies import PopularityStrategy, SimilarityStrategy
from .tests_popularity import PREFS, world
from .tests_similarity import FakeClient, m, rec

STRATEGIES = (PopularityStrategy, SimilarityStrategy)


class RecordingClient(FakeClient):
    """FakeClient that remembers which recordings metadata was requested for."""

    def __init__(self, base):
        super().__init__(base.meta, base.similar, base.top)
        self.meta_calls = []

    def recording_metadata(self, mbids):
        self.meta_calls.append(list(mbids))
        return super().recording_metadata(mbids)


class ArtistSeedTests(SimpleTestCase):
    def test_same_ranking_as_the_recording_seed_of_that_artist(self):
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                by_track = [(r['id'], r['score']) for r in cls(world()).rank(['seed'], PREFS, [])]
                by_artist = [(r['id'], r['score'])
                             for r in cls(world()).rank([], PREFS, [], artist_seeds=['s'])]
                self.assertEqual(by_artist, by_track)

    def test_input_recordings_are_not_looked_up(self):
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                client = RecordingClient(world())
                cls(client).rank([], PREFS, [], artist_seeds=['s'])
                self.assertEqual(len(client.meta_calls), 1)  # only the candidate pool
                self.assertNotIn('seed', client.meta_calls[0])

    def test_rows_carry_the_artist_mbid(self):
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                rows = cls(world()).rank([], PREFS, [], artist_seeds=['s'])
                by_id = {r['id']: r for r in rows}
                self.assertEqual(by_id['a1']['artist_mbids'], ['a'])
                self.assertEqual(by_id['s1']['artist_mbids'], ['s'])

    def test_artist_mbid_falls_back_to_the_artist_the_candidate_came_from(self):
        client = FakeClient(meta={}, similar={'s': [{'mbid': 'a', 'name': 'A', 'score': 10}]},
                            top={'s': [rec('s1', 5)], 'a': [rec('a1', 7)]})
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                rows = cls(client).rank([], PREFS, [], artist_seeds=['s'])
                self.assertEqual({r['id']: r['artist_mbids'] for r in rows}, {'a1': ['a'], 's1': ['s']})

    def test_excluded_recordings_are_still_dropped(self):
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                ids = [r['id'] for r in cls(world()).rank([], PREFS, ['a1'], artist_seeds=['s'])]
                self.assertNotIn('a1', ids)

    def test_unknown_seed_gives_nothing(self):
        for cls in STRATEGIES:
            with self.subTest(strategy=cls.name):
                self.assertEqual(cls(world()).rank([], PREFS, [], artist_seeds=['nobody']), [])

    def test_the_latest_seed_counts_most(self):
        client = FakeClient(
            meta={'x1': m('X1', 'X', 'x'), 'y1': m('Y1', 'Y', 'y')},
            similar={}, top={'x': [rec('x1', 10)], 'y': [rec('y1', 10)]})
        prefs = {**PREFS, 'diversity': 0}
        first = SimilarityStrategy(client).rank([], prefs, [], artist_seeds=['x', 'y'])
        self.assertEqual([r['id'] for r in first], ['y1', 'x1'])  # y is the latest input
        second = SimilarityStrategy(client).rank([], prefs, [], artist_seeds=['y', 'x'])
        self.assertEqual([r['id'] for r in second], ['x1', 'y1'])
