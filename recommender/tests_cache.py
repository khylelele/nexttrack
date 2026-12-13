"""Disk cache, offline replay and throttling of the ListenBrainz client. No network."""
import os
import tempfile

from django.test import SimpleTestCase, override_settings

from .lb_client import DiskCache, ListenBrainzClient, UpstreamError, cache_key
from .strategies import PopularityStrategy, SimilarityStrategy


class FakeResp:
    def __init__(self, data, status=200):
        self.data, self.status_code, self.headers = data, status, {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f'{self.status_code}', response=self)

    def json(self):
        return self.data


class FakeLBSession:
    """Answers the three ListenBrainz endpoints in their real JSON shapes from a small world.

    world = {'meta': {rec: (title, artist_name, artist_mbid, year, rec_tags, artist_tags)},
             'similar': {artist: [(artist_mbid, name, score)]},
             'top': {artist: [(rec, listens)]}}
    """

    def __init__(self, world):
        self.world, self.calls = world, []

    def request(self, method, url, params=None, json=None, headers=None, **kw):
        self.calls.append((method, url, params, json, headers))
        w = self.world
        if url.endswith('/similar-artists/json'):
            a = params['artist_mbids']
            return FakeResp([{'artist_mbid': m, 'name': n, 'score': s} for m, n, s in w['similar'].get(a, [])])
        if '/top-recordings-for-artist/' in url:
            a = url.rsplit('/', 1)[-1]
            return FakeResp([{'recording_mbid': r, 'recording_name': w['meta'].get(r, (r,))[0],
                              'artist_name': '', 'total_listen_count': n} for r, n in w['top'].get(a, [])])
        if url.endswith('/metadata/recording/'):
            out = {}
            for r in json['recording_mbids']:
                if r in w['meta']:
                    title, artist, amb, year, rtags, atags = w['meta'][r]
                    out[r] = {'recording': {'name': title}, 'release': {'year': year},
                              'artist': {'name': artist, 'artists': [{'artist_mbid': amb}]},
                              'tag': {'recording': [{'tag': t} for t in rtags],
                                      'artist': [{'tag': t} for t in atags]}}
            return FakeResp(out)
        return FakeResp({}, status=404)


class NoNetwork:
    """A session that fails the test if anything tries to go upstream."""

    def request(self, *a, **kw):
        raise AssertionError('network access attempted')


WORLD = {
    'meta': {'seed': ('Seed', 'S', 's', 1990, [], []),
             'a1': ('A1', 'A', 'a', 1985, ['rock'], []), 'a2': ('A2', 'A', 'a', 1988, [], ['pop']),
             'b1': ('B1', 'B', 'b', 1992, ['pop'], [])},
    'similar': {'s': [('a', 'A', 80), ('b', 'B', 40)]},
    'top': {'s': [('seed', 50)], 'a': [('a1', 100), ('a2', 60)], 'b': [('b1', 10)]},
}
PREFS = {'discovery': 0.5, 'diversity': 0.5, 'tags': ['pop']}


class CacheTestCase(SimpleTestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.sqlite3')
        os.close(fd)
        os.remove(self.path)  # let DiskCache create it
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def make_client(self, session, **kw):
        c = ListenBrainzClient(session, cache_path=self.path, sleep=lambda s: None, **kw)
        self.addCleanup(c.disk.close)
        return c


class DiskCacheTests(CacheTestCase):
    def test_record_then_replay_offline_gives_identical_results(self):
        live = FakeLBSession(WORLD)
        recorded = SimilarityStrategy(self.make_client(live)).rank(['seed'], PREFS, [])
        self.assertTrue(live.calls)
        replayed = SimilarityStrategy(self.make_client(NoNetwork(), offline=True)).rank(['seed'], PREFS, [])
        self.assertEqual(recorded, replayed)

    def test_offline_replay_works_for_the_popularity_strategy_too(self):
        recorded = PopularityStrategy(self.make_client(FakeLBSession(WORLD))).rank(['seed'], PREFS, [])
        replayed = PopularityStrategy(self.make_client(NoNetwork(), offline=True)).rank(['seed'], PREFS, [])
        self.assertEqual(recorded, replayed)

    def test_cache_persists_across_clients_without_offline_mode(self):
        self.make_client(FakeLBSession(WORLD)).similar_artists('s')
        again = FakeLBSession(WORLD)
        c = self.make_client(again)
        self.assertEqual([x['mbid'] for x in c.similar_artists('s')], ['a', 'b'])
        self.assertEqual(again.calls, [])
        self.assertEqual(c.stats['disk_hits'], 1)

    def test_offline_miss_raises_and_sends_nothing(self):
        c = self.make_client(NoNetwork(), offline=True)
        with self.assertRaisesMessage(UpstreamError, 'offline: not in the ListenBrainz cache'):
            c.similar_artists('s')
        self.assertEqual(c.stats['offline_misses'], 1)

    def test_offline_needs_a_cache_file(self):
        with self.assertRaises(ValueError):
            ListenBrainzClient(NoNetwork(), cache_path='', offline=True)

    def test_failed_responses_are_not_cached(self):
        c = self.make_client(FakeLBSession(WORLD))
        with self.assertRaises(UpstreamError):
            c.get_json('https://example.invalid/unknown', {})
        self.assertEqual(len(c.disk), 0)

    @override_settings(LB_TOKEN='secret-token-value')
    def test_token_never_written_to_the_cache(self):
        live = FakeLBSession(WORLD)
        c = self.make_client(live)
        SimilarityStrategy(c).rank(['seed'], PREFS, [])
        self.assertEqual(live.calls[0][4]['Authorization'], 'Token secret-token-value')  # it was sent
        c.disk.close()
        with open(self.path, 'rb') as f:
            self.assertNotIn(b'secret-token-value', f.read())

    def test_key_ignores_param_order(self):
        self.assertEqual(cache_key('GET', 'u', {'a': 1, 'b': 2}, None), cache_key('GET', 'u', {'b': 2, 'a': 1}, None))
        self.assertNotEqual(cache_key('GET', 'u', {'a': 1}, None), cache_key('GET', 'u', {'a': 2}, None))

    def test_disk_cache_round_trip(self):
        d = DiskCache(self.path)
        self.addCleanup(d.close)
        self.assertEqual(d.get('k'), (False, None))
        d.put('k', {'x': [1, 2]})
        self.assertEqual(d.get('k'), (True, {'x': [1, 2]}))
        self.assertEqual(len(d), 1)


class FakeClock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


class ThrottleTests(SimpleTestCase):
    def test_live_calls_are_spaced(self):
        clock = FakeClock()
        c = ListenBrainzClient(FakeLBSession(WORLD), cache_path='', min_interval=1.0,
                               sleep=clock.sleep, clock=clock)
        for artist in ('s', 'a', 'b'):
            c.top_recordings(artist)
        self.assertEqual(clock.sleeps, [1.0, 1.0])  # nothing before the first call

    def test_no_wait_when_enough_time_has_passed(self):
        clock = FakeClock()
        c = ListenBrainzClient(FakeLBSession(WORLD), cache_path='', min_interval=1.0,
                               sleep=clock.sleep, clock=clock)
        c.top_recordings('s')
        clock.now += 5
        c.top_recordings('a')
        self.assertEqual(clock.sleeps, [])

    def test_cached_answers_are_not_throttled(self):
        clock = FakeClock()
        c = ListenBrainzClient(FakeLBSession(WORLD), cache_path='', min_interval=1.0,
                               sleep=clock.sleep, clock=clock)
        c.top_recordings('s')
        c.top_recordings('s')
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(dict(c.stats), {'live': 1, 'memory_hits': 1})

    def test_default_is_no_throttle(self):
        clock = FakeClock()
        c = ListenBrainzClient(FakeLBSession(WORLD), cache_path='', sleep=clock.sleep, clock=clock)
        c.top_recordings('s')
        c.top_recordings('a')
        self.assertEqual(clock.sleeps, [])
