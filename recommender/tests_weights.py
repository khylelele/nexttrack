"""Configurable scoring weights: score(c) = w_s*S + w_t*T - w_r*R."""
import math
import os
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config.settings import _env_number

from .checks import check_scoring_weights
from .strategies import SimilarityStrategy, scoring_weights
from .tests_similarity import FakeClient, m, rec


def world():
    """Richer fixture: two seeds, five similar artists, years and tags at both levels."""
    meta = {
        'seed1': m('Seed 1', 'Seed Artist', 's1', 1987, ['pop']),
        'seed2': m('Seed 2', 'Other Seed', 's2', 1999, ['rock']),
        's1a': m('S1 A', 'Seed Artist', 's1', 1988, ['pop', 'synth-pop']),
        's1b': m('S1 B', 'Seed Artist', 's1', None, [], ['pop']),
        'aa': m('A A', 'Artist A', 'a', 1983, ['rock'], ['pop']),
        'ab': m('A B', 'Artist A', 'a', 1991, [], ['rock']),
        'ac': m('A C', 'Artist A', 'a', 2004, ['pop']),
        'ba': m('B A', 'Artist B', 'b', 1979, ['synth-pop', 'pop']),
        'bb': m('B B', 'Artist B', 'b', 1985, ['rock', 'pop']),
        'ca': m('C A', 'Artist C', 'c', None, ['rock']),
        'cb': m('C B', 'Artist C', 'c', 1994, [], ['synth-pop']),
        'da': m('D A', 'Artist D', 'd', 1990, ['jazz']),
        's2a': m('S2 A', 'Other Seed', 's2', 2001, ['rock']),
        'ea': m('E A', 'Artist E', 'e', 1996, ['rock', 'synth-pop']),
    }
    similar = {
        's1': [{'mbid': 'a', 'name': 'Artist A', 'score': 90}, {'mbid': 'b', 'name': 'Artist B', 'score': 60},
               {'mbid': 'c', 'name': 'Artist C', 'score': 45}, {'mbid': 'd', 'name': 'Artist D', 'score': 10}],
        's2': [{'mbid': 'e', 'name': 'Artist E', 'score': 30}, {'mbid': 'a', 'name': 'Artist A', 'score': 20}],
    }
    top = {
        's1': [rec('seed1', 900), rec('s1a', 400), rec('s1b', 100)],
        'a': [rec('aa', 1000), rec('ab', 700), rec('ac', 50)],
        'b': [rec('ba', 300), rec('bb', 290)],
        'c': [rec('ca', 80), rec('cb', 5)],
        'd': [rec('da', 10)],
        's2': [rec('seed2', 500), rec('s2a', 250)],
        'e': [rec('ea', 120)],
    }
    return FakeClient(meta, similar, top)


PEN = 'same artist as an input track (penalised)'

# Recorded from the fixed-weight code before weights became settings (commit 85710fb):
# (tracks, preferences, exclude, expected id, score, alternatives, reasons as a set).
# Where diversity is 0 the old code also listed PEN for a penalty of 0; that reason is now
# omitted because it contributes nothing, so it is left out of the expected set here.
BASELINE = [
    (['seed1'], {'discovery': 0.0, 'diversity': 0.0, 'tags': []}, [],
     'aa', 1.0, ['ab', 'ba'], {'similar listeners also play Artist A'}),
    (['seed1'], {'discovery': 0.0, 'diversity': 0.0, 'tags': []}, ['aa'],
     'ab', 0.7, ['ba', 'bb'], {'similar listeners also play Artist A'}),
    (['seed1'], {'discovery': 0.0, 'diversity': 0.0, 'tags': ['rock']}, ['aa'],
     'bb', 1.644, ['ca', 'ab'], {'similar listeners also play Artist B', 'tag: rock (recording)'}),
    (['seed1'], {'discovery': 0.0, 'diversity': 0.0, 'tags': ['pop', 'synth-pop']}, [],
     'ba', 1.667, ['s1a', 'aa'], {'similar listeners also play Artist B', 'tag: pop, synth-pop (recording)'}),
    (['seed1'], {'discovery': 0.0, 'diversity': 0.0, 'era': [1980, 1995], 'tags': ['pop', 'synth-pop']}, [],
     's1a', 1.444, ['aa', 'bb'], {'similar listeners also play Seed Artist', 'tag: pop, synth-pop (recording)'}),
    (['seed1', 'seed2'], {'discovery': 0.0, 'diversity': 0.0, 'tags': []}, [],
     'ea', 1.0, ['aa', 's2a'], {'similar listeners also play Artist E'}),
    (['seed1', 'seed2'], {'discovery': 1.0, 'diversity': 0.0, 'tags': []}, [],
     's2a', 0.5, ['ea', 'aa'], {'similar listeners also play Other Seed'}),
    (['seed2', 'seed1'], {'discovery': 0.0, 'diversity': 0.0, 'era': [1980, 1995], 'tags': ['rock']}, ['aa'],
     'bb', 1.644, ['ab', 's1a'], {'similar listeners also play Artist B', 'tag: rock (recording)'}),
    (['seed1'], {'discovery': 1.0, 'diversity': 0.5, 'era': [1980, 1995], 'tags': ['pop', 'synth-pop']}, [],
     's1a', 1.0, ['bb', 'aa'], {PEN, 'similar listeners also play Seed Artist', 'tag: pop, synth-pop (recording)'}),
    (['seed1'], {'discovery': 0.0, 'diversity': 1.0, 'tags': ['pop', 'synth-pop']}, [],
     'ba', 1.667, ['aa', 'bb'], {'similar listeners also play Artist B', 'tag: pop, synth-pop (recording)'}),
    (['seed2', 'seed1'], {'discovery': 0.5, 'diversity': 1.0, 'tags': ['rock']}, [],
     'aa', 1.75, ['bb', 'ea'], {'similar listeners also play Artist A', 'tag: rock (recording)'}),
]


class DefaultWeightsRegressionTests(SimpleTestCase):
    def test_defaults_are_one(self):
        self.assertEqual(scoring_weights(), (1.0, 1.0, 1.0))

    def test_default_weights_reproduce_fixed_weight_results(self):
        for tracks, prefs, exclude, tid, score, alts, reasons in BASELINE:
            with self.subTest(tracks=tracks, prefs=prefs, exclude=exclude):
                r = SimilarityStrategy(world()).next_track(tracks, prefs, exclude)
                self.assertEqual(r['track']['id'], tid)
                self.assertEqual(r['score'], score)
                self.assertEqual(r['alternatives'], alts)
                self.assertEqual(set(r['reasons']), reasons)

    @override_settings(NEXTTRACK_W_SIMILARITY=1, NEXTTRACK_W_TAGS=1, NEXTTRACK_W_REPEAT=1)
    def test_integer_weights_accepted_and_equal_to_defaults(self):
        tracks, prefs, exclude, tid, score, alts, _ = BASELINE[-1]
        r = SimilarityStrategy(world()).next_track(tracks, prefs, exclude)
        self.assertEqual((r['track']['id'], r['score'], r['alternatives']), (tid, score, alts))


def weighted_world():
    """Seed artist S (1 recording 's1'), similar A (score 100 -> 1.0), B (50 -> 0.5).

    With discovery 1.0, S = 0.5 x artist score: s1 0.5, a1 0.5, b1 0.25.
    a1 is excluded in the repeat-penalty case. b1 carries the wanted tag 'rock'.
    """
    return FakeClient(
        meta={'seed': m('Seed', 'S', 's'), 's1': m('S1', 'S', 's'),
              'a1': m('A1', 'A', 'a'), 'b1': m('B1', 'B', 'b', tags=['rock'])},
        similar={'s': [{'mbid': 'a', 'name': 'A', 'score': 100}, {'mbid': 'b', 'name': 'B', 'score': 50}]},
        top={'s': [rec('s1', 10)], 'a': [rec('a1', 10)], 'b': [rec('b1', 10)]})


TAG_PREFS = {'discovery': 1.0, 'diversity': 1.0, 'tags': ['rock']}
REPEAT_PREFS = {'discovery': 1.0, 'diversity': 1.0, 'tags': []}


def top_id(prefs, exclude=()):
    return SimilarityStrategy(weighted_world()).next_track(['seed'], prefs, list(exclude))['track']['id']


class WeightsChangeRankingTests(SimpleTestCase):
    def test_tag_weight(self):
        # default: b1 = 0.25 + 1.0 (tag) beats a1 = 0.5
        self.assertEqual(top_id(TAG_PREFS), 'b1')
        with self.settings(NEXTTRACK_W_TAGS=0.0):
            self.assertEqual(top_id(TAG_PREFS), 'a1')

    def test_similarity_weight(self):
        with self.settings(NEXTTRACK_W_SIMILARITY=10.0):
            self.assertEqual(top_id(TAG_PREFS), 'a1')  # a1 5.0 vs b1 2.5 + 1.0

    def test_repeat_weight(self):
        # a1 excluded: s1 (same artist as the input, 0.5) vs b1 (0.25)
        self.assertEqual(top_id(REPEAT_PREFS, exclude=['a1']), 'b1')   # s1 0.5 - 1.0 < 0.25
        with self.settings(NEXTTRACK_W_REPEAT=0.0):
            self.assertEqual(top_id(REPEAT_PREFS, exclude=['a1']), 's1')  # no penalty
        with self.settings(NEXTTRACK_W_REPEAT=0.2):
            self.assertEqual(top_id(REPEAT_PREFS, exclude=['a1']), 's1')  # 0.5 - 0.2 = 0.3 > 0.25

    def test_score_is_the_weighted_sum(self):
        with self.settings(NEXTTRACK_W_SIMILARITY=2.0, NEXTTRACK_W_TAGS=3.0):
            rows = SimilarityStrategy(weighted_world()).rank(['seed'], TAG_PREFS, [])
        by_id = {r['id']: r['score'] for r in rows}
        self.assertEqual(by_id['b1'], round(2.0 * 0.25 + 3.0 * 1.0, 3))
        self.assertEqual(by_id['s1'], round(2.0 * 0.5 - 1.0 * 1.0, 3))


class ReasonsFollowWeightedTermsTests(SimpleTestCase):
    def reasons(self, prefs, exclude=(), **weights):
        with self.settings(**weights):
            rows = SimilarityStrategy(weighted_world()).rank(['seed'], prefs, list(exclude))
        return {r['id']: r['reasons'] for r in rows}

    def test_largest_term_first(self):
        # b1: tag 1.0 > similarity 0.25
        self.assertEqual(self.reasons(TAG_PREFS)['b1'],
                         ['tag: rock (recording)', 'similar listeners also play B'])
        # with w_s = 10: similarity 2.5 > tag 1.0
        self.assertEqual(self.reasons(TAG_PREFS, NEXTTRACK_W_SIMILARITY=10.0)['b1'],
                         ['similar listeners also play B', 'tag: rock (recording)'])

    def test_penalty_ordered_by_its_size(self):
        r = self.reasons(REPEAT_PREFS)['s1']  # penalty 1.0 > similarity 0.5
        self.assertEqual(r, [PEN, 'similar listeners also play S'])
        r = self.reasons(REPEAT_PREFS, NEXTTRACK_W_REPEAT=0.2)['s1']  # 0.2 < 0.5
        self.assertEqual(r, ['similar listeners also play S', PEN])

    def test_zero_weight_terms_give_no_reason(self):
        self.assertEqual(self.reasons(TAG_PREFS, NEXTTRACK_W_TAGS=0.0)['b1'], ['similar listeners also play B'])
        self.assertNotIn(PEN, self.reasons(REPEAT_PREFS, NEXTTRACK_W_REPEAT=0.0)['s1'])
        self.assertEqual(self.reasons(TAG_PREFS, NEXTTRACK_W_SIMILARITY=0.0)['b1'], ['tag: rock (recording)'])

    def test_zero_diversity_gives_no_penalty_reason(self):
        self.assertNotIn(PEN, self.reasons({**REPEAT_PREFS, 'diversity': 0.0})['s1'])

    def test_all_zero_weights_still_explain(self):
        r = self.reasons(TAG_PREFS, NEXTTRACK_W_SIMILARITY=0.0, NEXTTRACK_W_TAGS=0.0, NEXTTRACK_W_REPEAT=0.0)
        self.assertEqual(r['a1'], ['no weighted term contributed (all applicable weights are 0)'])


class WeightValidationTests(SimpleTestCase):
    BAD = [-0.1, -1, 'heavy', None, True, math.nan, math.inf]

    def test_invalid_weights_rejected(self):
        for name in ('NEXTTRACK_W_SIMILARITY', 'NEXTTRACK_W_TAGS', 'NEXTTRACK_W_REPEAT'):
            for bad in self.BAD:
                with self.subTest(name=name, value=bad), self.settings(**{name: bad}):
                    with self.assertRaisesMessage(ImproperlyConfigured, name):
                        scoring_weights()
                    errors = check_scoring_weights()
                    self.assertEqual([e.id for e in errors], ['recommender.E001'])
                    with self.assertRaises(ImproperlyConfigured):
                        SimilarityStrategy(weighted_world()).rank(['seed'], TAG_PREFS, [])

    def test_zero_and_large_weights_valid(self):
        with self.settings(NEXTTRACK_W_SIMILARITY=0, NEXTTRACK_W_TAGS=0.0, NEXTTRACK_W_REPEAT=100.0):
            self.assertEqual(check_scoring_weights(), [])
            self.assertEqual(scoring_weights(), (0.0, 0.0, 100.0))

    def test_every_invalid_setting_reported(self):
        with self.settings(NEXTTRACK_W_SIMILARITY=-1, NEXTTRACK_W_TAGS='x'):
            self.assertEqual(len(check_scoring_weights()), 2)

    def test_env_parsing_keeps_bad_text_for_the_check(self):
        with patch.dict(os.environ, {'NEXTTRACK_W_TAGS': '2.5'}):
            self.assertEqual(_env_number('NEXTTRACK_W_TAGS', 1.0), 2.5)
        with patch.dict(os.environ, {'NEXTTRACK_W_TAGS': 'heavy'}):
            self.assertEqual(_env_number('NEXTTRACK_W_TAGS', 1.0), 'heavy')
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('NEXTTRACK_W_TAGS', None)
            self.assertEqual(_env_number('NEXTTRACK_W_TAGS', 1.0), 1.0)
