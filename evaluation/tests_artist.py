"""Artist-level evaluation: synthetic sessions only, no network, no dataset."""
import io
import os
import tempfile

from django.test import SimpleTestCase

from recommender.strategies import PopularityStrategy
from recommender.tests_popularity import world

from .__main__ import main
from .runner import RandomArtists, evaluate, make_cases, top_artists
from .sessions import read_log


def rows(*artist_lists):
    """Ranked rows whose artists are the given lists of artist MBIDs."""
    return [{'id': f'r{i}', 'artist_mbids': a} for i, a in enumerate(artist_lists)]


class FixedRanking:
    """Strategy that returns the same rows for every case and records the seeds it was given."""

    def __init__(self, ranked_rows):
        self.ranked_rows = ranked_rows
        self.seeds = []

    def rank(self, tracks, preferences, exclude, artist_seeds=None):
        self.seeds.append((list(tracks), artist_seeds))
        return self.ranked_rows


class ReadArtistLogTests(SimpleTestCase):
    def test_reads_the_artist_column(self):
        text = 'user,timestamp,artist_mbid\nu1,100,a1\nu1,160,a2\n'
        self.assertEqual(read_log(io.StringIO(text), id_column='artist_mbid'),
                         [('u1', 100.0, 'a1'), ('u1', 160.0, 'a2')])

    def test_missing_artist_column_is_named(self):
        text = 'user,timestamp,recording_mbid\nu1,100,r1\n'
        with self.assertRaisesRegex(ValueError, 'artist_mbid'):
            read_log(io.StringIO(text), id_column='artist_mbid')

    def test_recording_column_is_still_the_default(self):
        text = 'user,timestamp,recording_mbid\nu1,100,r1\n'
        self.assertEqual(read_log(io.StringIO(text)), [('u1', 100.0, 'r1')])


class TopArtistsTests(SimpleTestCase):
    def test_first_k_different_artists_in_rank_order(self):
        ranked = rows(['a'], ['b'], ['a'], ['c'], ['d'])
        self.assertEqual(top_artists(ranked, 3), ['a', 'b', 'c'])

    def test_a_recording_with_two_artists_counts_for_both(self):
        self.assertEqual(top_artists(rows(['a', 'b'], ['c']), 10), ['a', 'b', 'c'])

    def test_rows_without_artists_are_skipped(self):
        self.assertEqual(top_artists(rows([], ['a']), 10), ['a'])


class EvaluateArtistLevelTests(SimpleTestCase):
    def test_seeds_are_passed_as_artist_seeds_and_tracks_stay_empty(self):
        strategy = FixedRanking(rows(['x']))
        evaluate(strategy, [(['s1', 's2'], 'x')], {'x'}, level='artist')
        self.assertEqual(strategy.seeds, [([], ['s1', 's2'])])

    def test_hit_when_the_target_artist_is_in_the_top_k_artists(self):
        ranked = rows(['a'], ['a'], ['a'], ['b'], ['c'])  # three recordings by a count once
        res = evaluate(FixedRanking(ranked), [(['s'], 'c')], {'a', 'b', 'c'}, k=3, level='artist')
        self.assertEqual(res['hit_rate'], 1.0)
        self.assertAlmostEqual(res['mrr'], 1 / 3)
        miss = evaluate(FixedRanking(ranked), [(['s'], 'c')], {'a', 'b', 'c'}, k=2, level='artist')
        self.assertEqual(miss['hit_rate'], 0.0)

    def test_coverage_counts_artists_of_the_log(self):
        res = evaluate(FixedRanking(rows(['a'], ['b'])), [(['s'], 'a')], {'a', 'b', 'c', 'd'}, level='artist')
        self.assertEqual((res['covered'], res['catalogue']), (2, 4))

    def test_real_popularity_strategy_from_an_artist_seed(self):
        # popularity order is a1, s1, b1, b2, a2, s2: artists a, s, b
        res = evaluate(PopularityStrategy(world()), [(['s'], 'b')], {'a', 's', 'b'}, level='artist')
        self.assertEqual(res['hit_rate'], 1.0)
        self.assertAlmostEqual(res['mrr'], 1 / 3)

    def test_no_recommendation_is_a_miss(self):
        res = evaluate(PopularityStrategy(world()), [(['nobody'], 'a')], {'a'}, level='artist')
        self.assertEqual((res['hit_rate'], res['no_recommendation']), (0.0, 1))

    def test_make_cases_works_on_artist_sequences(self):
        cases = make_cases([['a', 'b', 'a', 'c', 'd', 'e', 'b']], context=3)
        self.assertEqual(cases, [(['c', 'd', 'e'], 'b')])  # inputs: latest distinct, target left out


class RandomArtistsTests(SimpleTestCase):
    CATALOGUE = {f'a{i}' for i in range(100)}

    def test_never_returns_a_seed_and_has_no_repeats(self):
        r = RandomArtists(self.CATALOGUE, seed=1).rank([], {}, [], artist_seeds=['a1', 'a2'])
        artists = [a for row in r for a in row['artist_mbids']]
        self.assertEqual(len(artists), len(set(artists)))
        self.assertFalse({'a1', 'a2'} & set(artists))
        self.assertEqual(len(r), RandomArtists.LIST)

    def test_same_seed_same_picks(self):
        one = RandomArtists(self.CATALOGUE, seed=7).rank([], {}, [], artist_seeds=['a1'])
        two = RandomArtists(self.CATALOGUE, seed=7).rank([], {}, [], artist_seeds=['a1'])
        self.assertEqual(one, two)

    def test_small_catalogue(self):
        r = RandomArtists({'a', 'b', 'c'}, seed=0).rank([], {}, [], artist_seeds=['a'])
        self.assertEqual({row['artist_mbids'][0] for row in r}, {'b', 'c'})


class ArtistCliTests(SimpleTestCase):
    def run_cli(self, text, *args):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'log.csv')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
            out = io.StringIO()
            res = main([path, '--level', 'artist', *args], out=out)
        return res, out.getvalue()

    @staticmethod
    def log(users=1, tracks=7):
        lines = ['user,timestamp,artist_mbid']
        for u in range(users):
            for i in range(tracks):
                lines.append(f'u{u},{1000 + 100 * i},u{u}a{i}')
        return '\n'.join(lines) + '\n'

    def test_random_baseline_runs_offline_and_names_the_level(self):
        # 7 artists, 5 inputs: only the target and one other artist remain, so the target is a hit
        res, text = self.run_cli(self.log(), '--strategy', 'random', '--seed', '1')
        self.assertEqual(res['hit_rate'], 1.0)
        self.assertIn('strategy: random (artist level)', text)
        self.assertIn('distinct artists', text)

    def test_wrong_column_for_the_level_is_an_error(self):
        with self.assertRaisesRegex(ValueError, 'artist_mbid'):
            self.run_cli('user,timestamp,recording_mbid\nu,1,r\n', '--strategy', 'random')

    def test_seed_offset_and_max_sessions_pick_sessions(self):
        text = self.log(users=5)
        every, _ = self.run_cli(text, '--strategy', 'random')
        self.assertEqual(every['cases'], 5)
        part, _ = self.run_cli(text, '--strategy', 'random', '--offset', '3')
        self.assertEqual(part['cases'], 2)
        capped, _ = self.run_cli(text, '--strategy', 'random', '--seed', '3', '--offset', '1', '--max-sessions', '2')
        self.assertEqual(capped['cases'], 2)
