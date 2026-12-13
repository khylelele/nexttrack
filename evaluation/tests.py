"""Evaluation tests: small synthetic sessions only, no network, no dataset."""
import io
import os
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase

from recommender.lb_client import UpstreamError
from recommender.strategies import PopularityStrategy
from recommender.tests_cache import FakeLBSession, NoNetwork
from recommender.tests_similarity import FakeClient, m, rec

from . import metrics
from .__main__ import main
from .runner import evaluate, make_cases
from .sessions import parse_timestamp, read_log, sessionize

MIN = 60


def listens(user, start, mbids, step=MIN):
    """Events for consecutive listens `step` seconds apart."""
    return [(user, start + i * step, mbid) for i, mbid in enumerate(mbids)]


class TimestampTests(SimpleTestCase):
    def test_unix_and_iso_agree(self):
        self.assertEqual(parse_timestamp('1700000000'), 1700000000.0)
        self.assertEqual(parse_timestamp('2023-11-14T22:13:20Z'), 1700000000.0)
        self.assertEqual(parse_timestamp('2023-11-14T23:13:20+01:00'), 1700000000.0)
        self.assertEqual(parse_timestamp('2023-11-14 22:13:20'), 1700000000.0)  # no zone = UTC

    def test_bad_timestamp(self):
        with self.assertRaises(ValueError):
            parse_timestamp('yesterday')


class ReadLogTests(SimpleTestCase):
    def test_reads_columns_in_any_order(self):
        f = io.StringIO('recording_mbid,user,timestamp,extra\nr1,u1,100,x\n\nr2,u1,160,y\n')
        self.assertEqual(read_log(f), [('u1', 100.0, 'r1'), ('u1', 160.0, 'r2')])

    def test_missing_column(self):
        with self.assertRaisesMessage(ValueError, 'missing: recording_mbid'):
            read_log(io.StringIO('user,timestamp\nu1,100\n'))

    def test_bad_timestamp_names_the_line(self):
        with self.assertRaisesMessage(ValueError, 'line 3'):
            read_log(io.StringIO('user,timestamp,recording_mbid\nu1,100,r1\nu1,soon,r2\n'))


class SessionizeTests(SimpleTestCase):
    SIX = ['a', 'b', 'c', 'd', 'e', 'f']

    def test_gap_over_30_minutes_splits(self):
        ev = listens('u', 0, self.SIX) + listens('u', 5 * MIN + 30 * MIN + 1, ['g', 'h', 'i', 'j', 'k', 'l'])
        self.assertEqual(sessionize(ev), [self.SIX, ['g', 'h', 'i', 'j', 'k', 'l']])

    def test_gap_of_exactly_30_minutes_does_not_split(self):
        ev = listens('u', 0, ['a', 'b', 'c']) + listens('u', 2 * MIN + 30 * MIN, ['d', 'e', 'f'])
        self.assertEqual(sessionize(ev), [self.SIX])

    def test_needs_six_distinct_tracks(self):
        five_distinct = ['a', 'b', 'c', 'a', 'd', 'e', 'b']  # 7 listens, 5 distinct
        self.assertEqual(sessionize(listens('u', 0, five_distinct)), [])
        self.assertEqual(sessionize(listens('u', 0, five_distinct + ['f'])), [five_distinct + ['f']])

    def test_users_are_separate_and_input_order_does_not_matter(self):
        ev = listens('u1', 0, self.SIX) + listens('u2', 0, list('ghijkl'))
        ev = ev[::-1]  # reverse the file order
        self.assertEqual(sorted(sessionize(ev)), sorted([self.SIX, list('ghijkl')]))

    def test_interleaved_users_do_not_merge(self):
        a = listens('u1', 0, self.SIX, step=2 * MIN)
        b = listens('u2', MIN, list('ghijkl'), step=2 * MIN)
        ev = [x for pair in zip(a, b) for x in pair]
        self.assertEqual(sessionize(ev), [self.SIX, list('ghijkl')])

    def test_custom_gap_and_minimum(self):
        ev = listens('u', 0, ['a', 'b']) + listens('u', MIN + 11 * MIN, ['c', 'd'])
        self.assertEqual(sessionize(ev, gap_minutes=10, min_distinct=2), [['a', 'b'], ['c', 'd']])


class MetricsTests(SimpleTestCase):
    ranked = ['x1', 'x2', 'x3', 'x4', 'x5', 'x6', 'x7', 'x8', 'x9', 'x10', 'x11']

    def test_hit_at_k(self):
        self.assertEqual(metrics.hit_at_k(self.ranked, 'x10'), 1)
        self.assertEqual(metrics.hit_at_k(self.ranked, 'x11'), 0)  # rank 11 is outside the top 10
        self.assertEqual(metrics.hit_at_k(self.ranked, 'nope'), 0)
        self.assertEqual(metrics.hit_at_k(self.ranked, 'x3', k=2), 0)

    def test_reciprocal_rank(self):
        self.assertEqual(metrics.reciprocal_rank(self.ranked, 'x1'), 1.0)
        self.assertEqual(metrics.reciprocal_rank(self.ranked, 'x4'), 0.25)
        self.assertEqual(metrics.reciprocal_rank(self.ranked, 'x11'), 0.0)
        self.assertEqual(metrics.reciprocal_rank([], 'x1'), 0.0)

    def test_aggregates(self):
        cases = [(['t', 'a'], 't'), (['a', 't'], 't'), (['a', 'b'], 't'), ([], 't')]
        self.assertEqual(metrics.hit_rate_at_k(cases), 0.5)
        self.assertEqual(metrics.mean_reciprocal_rank(cases), (1 + 0.5 + 0 + 0) / 4)
        self.assertEqual(metrics.hit_rate_at_k([]), 0.0)
        self.assertEqual(metrics.mean_reciprocal_rank([]), 0.0)

    def test_coverage(self):
        share, covered, size = metrics.coverage([['a', 'b', 'zz'], ['b', 'c']], {'a', 'b', 'c', 'd'})
        self.assertEqual((share, covered, size), (0.75, 3, 4))  # 'zz' is not in the catalogue
        self.assertEqual(metrics.coverage([['a', 'b']], {'a', 'b'}, k=1), (0.5, 1, 2))
        self.assertEqual(metrics.coverage([['a']], set()), (0.0, 0, 0))


class MakeCasesTests(SimpleTestCase):
    def test_target_is_last_and_inputs_are_last_distinct_tracks(self):
        session = ['a', 'b', 'c', 'b', 'd', 'e', 'f', 'g']
        self.assertEqual(make_cases([session]), [(['c', 'b', 'd', 'e', 'f'], 'g')])

    def test_target_is_left_out_of_inputs(self):
        session = ['a', 'b', 'c', 'd', 'e', 'b', 'f', 'b']
        inputs, target = make_cases([session])[0]
        self.assertEqual(target, 'b')
        self.assertNotIn('b', inputs)
        self.assertEqual(inputs, ['a', 'c', 'd', 'e', 'f'])

    def test_context_size(self):
        self.assertEqual(make_cases([list('abcdefg')], context=2), [(['e', 'f'], 'g')])


class ListStrategy:
    """Returns a fixed ranking per input tuple; raises for inputs marked 'boom'."""

    def __init__(self, table):
        self.table = table

    def rank(self, tracks, preferences, exclude):
        if 'boom' in tracks:
            raise UpstreamError('down')
        return [{'id': i, 'title': '', 'artist': '', 'score': None, 'reasons': []}
                for i in self.table.get(tuple(tracks), [])]


class EvaluateTests(SimpleTestCase):
    def test_scores_known_rankings(self):
        cases = [(['a'], 't1'), (['b'], 't2'), (['c'], 't3'), (['boom'], 't4')]
        strategy = ListStrategy({('a',): ['t1', 'x'], ('b',): ['x', 'y', 't2'], ('c',): []})
        res = evaluate(strategy, cases, catalogue={'t1', 't2', 't3', 't4', 'x', 'y'}, errors=(UpstreamError,))
        self.assertEqual(res['cases'], 4)
        self.assertEqual(res['hit_rate'], 0.5)
        self.assertAlmostEqual(res['mrr'], (1 + 1 / 3) / 4)
        self.assertEqual((res['covered'], res['catalogue']), (4, 6))  # t1, x, y, t2
        self.assertEqual(res['no_recommendation'], 1)
        self.assertEqual(res['errors'], 1)

    def test_only_top_k_counts(self):
        strategy = ListStrategy({('a',): [f'x{i}' for i in range(10)] + ['t']})
        res = evaluate(strategy, [(['a'], 't')], catalogue={'t'}, k=10)
        self.assertEqual((res['hit_rate'], res['mrr'], res['covered']), (0.0, 0.0, 0))

    def test_runs_the_real_popularity_strategy(self):
        client = FakeClient(
            meta={'seed': m('Seed', 'S', 's'), 'a1': m('A1', 'A', 'a'), 'a2': m('A2', 'A', 'a')},
            similar={'s': [{'mbid': 'a', 'name': 'A', 'score': 1}]},
            top={'a': [rec('a1', 100), rec('a2', 50)]})
        res = evaluate(PopularityStrategy(client), [(['seed'], 'a2')], catalogue={'seed', 'a1', 'a2'})
        self.assertEqual((res['hit_rate'], res['mrr']), (1.0, 0.5))  # ranked a1, a2


class CliTests(SimpleTestCase):
    def write_csv(self, rows):
        fd, path = tempfile.mkstemp(suffix='.csv')
        with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
            f.write('user,timestamp,recording_mbid\n')
            for row in rows:
                f.write(','.join(map(str, row)) + '\n')
        self.addCleanup(os.remove, path)
        return path

    CLI_WORLD = {
        'meta': {'seed': ('Seed', 'S', 's', 1990, [], []), 'a1': ('A1', 'A', 'a', 1990, [], []),
                 'a2': ('A2', 'A', 'a', 1990, [], [])},
        'similar': {'s': [('a', 'A', 1)]},
        'top': {'a': [('a1', 100), ('a2', 50)]},
    }

    def two_session_csv(self):
        # two sessions of seven tracks; the first ends on the track the fake ListenBrainz ranks first
        rows = listens('u1', 0, ['p1', 'p2', 'p3', 'p4', 'p5', 'seed', 'a1'])
        rows += listens('u1', 10 * 3600, ['q1', 'q2', 'q3', 'q4', 'q5', 'seed', 'zz'])
        return self.write_csv(rows)

    def run_cli(self, argv, session):
        out = io.StringIO()
        with patch('sys.stderr', io.StringIO()) as err:
            res = main(argv, out=out, session=session)
        return res, out.getvalue(), err.getvalue()

    def temp_cache(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, 'lb_cache.sqlite3')
        self.addCleanup(lambda: (os.path.exists(path) and os.remove(path), os.rmdir(folder)))
        return path

    def test_cli_with_the_popularity_strategy_and_a_fake_listenbrainz(self):
        path, cache = self.two_session_csv(), self.temp_cache()
        res, text, err = self.run_cli([path, '--strategy', 'popularity', '--cache', cache, '--throttle', '0'],
                                      FakeLBSession(self.CLI_WORLD))
        self.assertIn('popularity uses ListenBrainz data (online', err)
        self.assertEqual(res['cases'], 2)
        self.assertEqual(res['hit_rate'], 0.5)  # a1 hit at rank 1, zz missed
        self.assertIn('log: 14 listens, 1 users, 13 distinct tracks', text)  # 'seed' is in both sessions
        self.assertIn('sessions: 2', text)
        self.assertIn('hit rate@10: 0.500', text)
        self.assertIn('MRR@10: 0.500', text)
        # both cases rank a1, a2; only a1 occurs in the log
        self.assertIn('coverage@10: 0.077 (1 of 13 distinct tracks in the log)', text)
        self.assertGreater(res['upstream']['live'], 0)

    def test_cli_offline_replay_matches_the_online_run_without_network(self):
        path, cache = self.two_session_csv(), self.temp_cache()
        online, _, _ = self.run_cli([path, '--strategy', 'similarity', '--cache', cache, '--throttle', '0'],
                                    FakeLBSession(self.CLI_WORLD))
        offline, text, err = self.run_cli([path, '--strategy', 'similarity', '--cache', cache, '--offline'],
                                          NoNetwork())
        self.assertIn('offline, cache only', err)
        for key in ('cases', 'hit_rate', 'mrr', 'coverage', 'no_recommendation', 'errors'):
            self.assertEqual(online[key], offline[key], key)
        self.assertEqual(offline['upstream'].get('live', 0), 0)
        self.assertGreater(offline['upstream']['disk_hits'], 0)
        self.assertIn('0 live calls', text)

    def test_cli_offline_with_an_empty_cache_counts_errors_and_sends_nothing(self):
        path, cache = self.two_session_csv(), self.temp_cache()
        res, text, _ = self.run_cli([path, '--strategy', 'popularity', '--cache', cache, '--offline'], NoNetwork())
        self.assertEqual(res['errors'], 2)
        self.assertEqual(res['hit_rate'], 0.0)
        self.assertIn('upstream errors: 2', text)

    def test_cli_random_strategy_runs_offline(self):
        path = self.write_csv(listens('u', 0, ['a', 'b', 'c', 'd', 'e', 'f', 'g']))
        out = io.StringIO()
        res = main([path, '--strategy', 'random', '--max-sessions', '1'], out=out)
        self.assertEqual(res['cases'], 1)
        self.assertEqual(res['hit_rate'], 0.0)  # placeholder catalogue never matches real IDs
        self.assertIn('strategy: random', out.getvalue())
