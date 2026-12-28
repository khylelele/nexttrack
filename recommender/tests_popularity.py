"""Popularity baseline: same candidate pool and filters as the similarity strategy, ranked by p(c)."""
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .strategies import (PopularityStrategy, RandomStrategy, SimilarityStrategy, get_strategy)
from .tests_similarity import FakeClient, m, rec


def world():
    """Seed by artist S; similar artists A (big) and B (small).

    p(c) = listens / that artist's top listens:
      S: s1 100/100 = 1.0, s2 20/100 = 0.2
      A: a1 1000/1000 = 1.0, a2 500/1000 = 0.5
      B: b1 10/10 = 1.0, b2 9/10 = 0.9
    """
    return FakeClient(
        meta={'seed': m('Seed', 'S', 's', 1990),
              's1': m('S1', 'S', 's', 1991), 's2': m('S2', 'S', 's', 1992),
              'a1': m('A1', 'A', 'a', 1985), 'a2': m('A2', 'A', 'a', 2005),
              'b1': m('B1', 'B', 'b', None), 'b2': m('B2', 'B', 'b', 1988)},
        similar={'s': [{'mbid': 'a', 'name': 'A', 'score': 100}, {'mbid': 'b', 'name': 'B', 'score': 10}]},
        top={'s': [rec('s1', 100), rec('s2', 20)],
             'a': [rec('a1', 1000), rec('a2', 500)],
             'b': [rec('b1', 10), rec('b2', 9)]})


PREFS = {'discovery': 0.5, 'diversity': 0.5, 'tags': []}


class PopularityStrategyTests(SimpleTestCase):
    def rank_ids(self, prefs=PREFS, exclude=(), tracks=('seed',)):
        return [r['id'] for r in PopularityStrategy(world()).rank(list(tracks), prefs, list(exclude))]

    def test_ordered_by_popularity_ties_broken_by_listens(self):
        # p = 1.0 for a1, s1, b1 (ordered by raw listens 1000, 100, 10), then b2 0.9, a2 0.5, s2 0.2
        self.assertEqual(self.rank_ids(), ['a1', 's1', 'b1', 'b2', 'a2', 's2'])

    def test_popularity_is_relative_to_the_artists_own_top_recording(self):
        ids = self.rank_ids()
        # b2 has far fewer listens than a2 but a higher share of its artist's top: 0.9 > 0.5
        self.assertLess(ids.index('b2'), ids.index('a2'))

    def test_score_is_p_and_reason_names_the_artist(self):
        rows = PopularityStrategy(world()).rank(['seed'], PREFS, [])
        by_id = {r['id']: r for r in rows}
        self.assertEqual(by_id['a1']['score'], 1.0)
        self.assertEqual(by_id['a1']['reasons'], ['most listened recording by A'])
        self.assertEqual(by_id['b2']['score'], 0.9)
        self.assertEqual(by_id['b2']['reasons'], ["90% of the listens of B's most listened recording"])

    def test_next_track_returns_best_and_two_alternatives(self):
        r = PopularityStrategy(world()).next_track(['seed'], PREFS, [])
        self.assertEqual(r['track'], {'id': 'a1', 'title': 'A1', 'artist': 'A'})
        self.assertEqual(r['alternatives'], ['s1', 'b1'])

    def test_input_and_excluded_tracks_never_ranked(self):
        ids = self.rank_ids(exclude=['a1', 'b2'])
        self.assertNotIn('seed', ids)
        self.assertNotIn('a1', ids)
        self.assertNotIn('b2', ids)
        self.assertEqual(ids[0], 's1')

    def test_input_tracks_blocked_even_when_they_are_top_recordings(self):
        ids = self.rank_ids(tracks=('seed', 'a1'))
        self.assertNotIn('a1', ids)

    def test_era_filter_respected_and_unknown_year_skipped(self):
        ids = self.rank_ids(prefs={**PREFS, 'era': [1980, 1990]})
        self.assertEqual(ids, ['a1', 'b2'])  # s1 1991, s2 1992, a2 2005 out; b1 has no year

    @override_settings(NEXTTRACK_ERA_ALLOW_UNKNOWN=True)
    def test_era_filter_can_allow_unknown_year(self):
        self.assertIn('b1', self.rank_ids(prefs={**PREFS, 'era': [1980, 1990]}))

    def test_ignores_tags_diversity_and_discovery(self):
        base = self.rank_ids()
        for prefs in ({**PREFS, 'tags': ['jazz']}, {**PREFS, 'diversity': 1.0},
                      {**PREFS, 'diversity': 0.0}, {**PREFS, 'discovery': 1.0}):
            with self.subTest(prefs=prefs):
                self.assertEqual(self.rank_ids(prefs=prefs), base)

    def test_same_candidate_pool_as_similarity(self):
        for prefs in (PREFS, {**PREFS, 'era': [1980, 1990]}, {**PREFS, 'diversity': 1.0, 'tags': ['x']}):
            for exclude in ([], ['a1']):
                with self.subTest(prefs=prefs, exclude=exclude):
                    pop = {r['id'] for r in PopularityStrategy(world()).rank(['seed'], prefs, exclude)}
                    sim = {r['id'] for r in SimilarityStrategy(world()).rank(['seed'], prefs, exclude)}
                    self.assertEqual(pop, sim)

    def test_none_when_nothing_retrievable(self):
        self.assertIsNone(PopularityStrategy(world()).next_track(['unknown'], PREFS, []))
        self.assertEqual(PopularityStrategy(world()).rank(['unknown'], PREFS, []), [])


class ResponseShapeTests(SimpleTestCase):
    def test_all_strategies_return_the_same_shape(self):
        results = {
            'random': RandomStrategy().next_track(['mbid-1'], PREFS, []),
            'popularity': PopularityStrategy(world()).next_track(['seed'], PREFS, []),
            'similarity': SimilarityStrategy(world()).next_track(['seed'], PREFS, []),
        }
        for name, r in results.items():
            with self.subTest(strategy=name):
                self.assertEqual(set(r), {'track', 'score', 'reasons', 'alternatives'})
                self.assertEqual(set(r['track']), {'id', 'title', 'artist'})
                self.assertIsInstance(r['reasons'], list)
                self.assertTrue(r['reasons'])
                self.assertLessEqual(len(r['alternatives']), 2)

    def test_rank_rows_have_the_same_keys(self):
        for s, tracks in ((RandomStrategy(), ['mbid-1']), (PopularityStrategy(world()), ['seed']),
                          (SimilarityStrategy(world()), ['seed'])):
            with self.subTest(strategy=s.name):
                for row in s.rank(tracks, PREFS, []):
                    self.assertEqual(set(row), {'id', 'title', 'artist', 'artist_mbids', 'score', 'reasons'})


class RegistrationTests(SimpleTestCase):
    @override_settings(NEXTTRACK_STRATEGY='popularity')
    def test_selected_by_setting(self):
        with patch('recommender.strategies._client', world()):
            self.assertIsInstance(get_strategy(), PopularityStrategy)

    def test_selected_by_name(self):
        with patch('recommender.strategies._client', world()):
            self.assertIsInstance(get_strategy('popularity'), PopularityStrategy)
            self.assertIsInstance(get_strategy('similarity'), SimilarityStrategy)
            self.assertIsInstance(get_strategy('random'), RandomStrategy)

    @override_settings(NEXTTRACK_STRATEGY='popularity')
    def test_api_end_to_end(self):
        with patch('recommender.strategies._client', world()):
            r = APIClient().post('/api/v1/next-track', {'tracks': ['seed'], 'exclude': ['a1']}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['track']['id'], 's1')
        self.assertEqual(set(r.json()), {'track', 'score', 'reasons', 'alternatives'})


class StrategyNameValidationTests(SimpleTestCase):
    def test_unknown_name_raises_instead_of_falling_back(self):
        from django.core.exceptions import ImproperlyConfigured
        for bad in ('similarty', 'Popularity', 'popular', 'none'):
            with self.subTest(name=bad):
                with self.assertRaisesMessage(ImproperlyConfigured, 'random, similarity, popularity'):
                    get_strategy(bad)

    def test_unknown_setting_raises_and_is_reported_by_the_check(self):
        from django.core.exceptions import ImproperlyConfigured

        from .checks import check_strategy_name
        with self.settings(NEXTTRACK_STRATEGY='similarty'):
            with self.assertRaises(ImproperlyConfigured):
                get_strategy()
            errors = check_strategy_name()
        self.assertEqual([e.id for e in errors], ['recommender.E002'])
        self.assertIn("'similarty'", errors[0].msg)

    def test_known_names_pass_the_check(self):
        from .checks import check_strategy_name
        for name in ('random', 'similarity', 'popularity'):
            with self.subTest(name=name), self.settings(NEXTTRACK_STRATEGY=name):
                self.assertEqual(check_strategy_name(), [])
