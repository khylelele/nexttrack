from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .lb_client import ListenBrainzClient, UpstreamError
from .strategies import SimilarityStrategy


def m(title, artist, art_id, year=None, tags=(), artist_tags=()):
    return {'title': title, 'artist': artist, 'artist_mbids': [art_id], 'year': year,
            'recording_tags': list(tags), 'artist_tags': list(artist_tags)}


class FakeClient:
    """Stands in for ListenBrainzClient with fixed data."""

    def __init__(self, meta, similar, top):
        self.meta, self.similar, self.top = meta, similar, top
        self.limits = []  # (call, limit) pairs, to check how much is requested upstream

    def recording_metadata(self, mbids):
        return {x: self.meta[x] for x in mbids if x in self.meta}

    def similar_artists(self, artist_mbid, limit=10):
        self.limits.append(('similar', limit))
        return self.similar.get(artist_mbid, [])[:limit]

    def top_recordings(self, artist_mbid, limit=5):
        self.limits.append(('top', limit))
        return self.top.get(artist_mbid, [])[:limit]


def rec(mbid, listens):
    return {'mbid': mbid, 'title': mbid, 'artist': '', 'listens': listens}


class SimilarityStrategyTests(SimpleTestCase):
    def setUp(self):
        self.client = FakeClient(
            meta={'seed': m('Seed', 'Band X', 'ax'),
                  'x2': m('X2', 'Band X', 'ax', 1999, ['rock']),
                  'y1': m('Y1', 'Band Y', 'ay', 2015, ['jazz']),
                  'z1': m('Z1', 'Band Z', 'az', 2001, ['rock'])},
            similar={'ax': [{'mbid': 'ay', 'name': 'Band Y', 'score': 100},
                            {'mbid': 'az', 'name': 'Band Z', 'score': 50}]},
            top={'ax': [rec('x2', 10)], 'ay': [rec('y1', 10)], 'az': [rec('z1', 10)]})
        self.s = SimilarityStrategy(self.client)
        self.prefs = {'discovery': 0.5, 'diversity': 0.5, 'tags': [], 'era': None}

    def test_most_similar_artist_wins_when_no_repeat_penalty(self):
        r = self.s.next_track(['seed'], {**self.prefs, 'diversity': 0}, [])
        self.assertEqual(r['track']['id'], 'x2')  # seed artist counts as fully similar

    def test_diversity_pushes_to_other_artist(self):
        r = self.s.next_track(['seed'], {**self.prefs, 'diversity': 1.0}, [])
        self.assertEqual(r['track']['id'], 'y1')

    def test_input_and_excluded_tracks_never_returned(self):
        r = self.s.next_track(['seed'], {**self.prefs, 'diversity': 1.0}, ['y1'])
        self.assertEqual(r['track']['id'], 'z1')

    def test_tag_preference_boosts_match(self):
        r = self.s.next_track(['seed'], {**self.prefs, 'diversity': 1.0, 'tags': ['rock']}, [])
        self.assertEqual(r['track']['id'], 'z1')
        self.assertIn('tag: rock (recording)', r['reasons'])

    def test_era_filter(self):
        r = self.s.next_track(['seed'], {**self.prefs, 'diversity': 0, 'era': [2010, 2020]}, [])
        self.assertEqual(r['track']['id'], 'y1')

    def test_none_when_artist_unknown(self):
        self.assertIsNone(self.s.next_track(['unknown'], self.prefs, []))

    def test_latest_input_weighted_more(self):
        c = FakeClient(
            meta={'old': m('O', 'A', 'a1'), 'new': m('N', 'B', 'b1'),
                  'p': m('P', 'C', 'c1'), 'q': m('Q', 'D', 'd1')},
            similar={'a1': [{'mbid': 'c1', 'name': 'C', 'score': 10}],
                     'b1': [{'mbid': 'd1', 'name': 'D', 'score': 10}]},
            top={'c1': [rec('p', 5)], 'd1': [rec('q', 5)]})
        r = SimilarityStrategy(c).next_track(['old', 'new'], {**self.prefs, 'diversity': 1.0}, [])
        self.assertEqual(r['track']['id'], 'q')

    def test_low_discovery_prefers_popular_tracks(self):
        c = FakeClient(
            meta={'seed': m('S', 'A', 'a1'), 'hit': m('Hit', 'B', 'b1'), 'deep': m('Deep', 'B', 'b1')},
            similar={'a1': [{'mbid': 'b1', 'name': 'B', 'score': 10}]},
            top={'b1': [rec('hit', 1000), rec('deep', 10)]})
        r = SimilarityStrategy(c).next_track(['seed'], {**self.prefs, 'discovery': 0.0}, [])
        self.assertEqual(r['track']['id'], 'hit')


class FakeResponse:
    def __init__(self, data, ok=True):
        self.data, self.ok = data, ok
        self.status_code, self.headers = (200 if ok else 500), {}

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError('500')

    def json(self):
        return self.data


class FakeSession:
    def __init__(self, data, ok=True):
        self.data, self.ok, self.calls = data, ok, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return FakeResponse(self.data, self.ok)


class ClientTests(SimpleTestCase):
    def test_similar_artists_parsed_sorted_and_self_removed(self):
        rows = [{'artist_mbid': 'a2', 'name': 'Two', 'score': 5}, {'artist_mbid': 'seed', 'score': 99},
                {'artist_mbid': 'a1', 'name': 'One', 'score': 9}]
        out = ListenBrainzClient(FakeSession(rows)).similar_artists('seed')
        self.assertEqual([r['mbid'] for r in out], ['a1', 'a2'])

    def test_top_recordings_parsed(self):
        rows = [{'recording_mbid': 'r1', 'recording_name': 'S', 'artist_name': 'B', 'total_listen_count': 7},
                {'recording_mbid': 'r2', 'recording_name': 'T', 'artist_name': 'B', 'total_listen_count': 9}]
        sess = FakeSession(rows)
        out = ListenBrainzClient(sess).top_recordings('a')
        self.assertEqual([r['mbid'] for r in out], ['r2', 'r1'])
        self.assertTrue(sess.calls[0][1].endswith('/top-recordings-for-artist/a'))

    @override_settings(LB_TOKEN='secret')
    def test_token_sent_as_authorization_header(self):
        sess = FakeSession([])
        ListenBrainzClient(sess).top_recordings('a')
        self.assertEqual(sess.calls[0][2]['headers']['Authorization'], 'Token secret')

    def test_metadata_parsed_and_posted(self):
        data = {'r1': {'recording': {'name': 'Song'},
                       'artist': {'name': 'Band', 'artists': [{'artist_mbid': 'a1', 'name': 'Band'}]},
                       'release': {'year': 1994},
                       'tag': {'recording': [{'tag': 'Rock', 'count': 3}], 'artist': [{'tag': 'indie', 'count': 1}]}}}
        sess = FakeSession(data)
        out = ListenBrainzClient(sess).recording_metadata(['r1'])
        self.assertEqual(out['r1'], {'title': 'Song', 'artist': 'Band', 'artist_mbids': ['a1'],
                                     'year': 1994, 'recording_tags': ['rock'], 'artist_tags': ['indie']})
        self.assertEqual(sess.calls[0][0], 'POST')

    def test_metadata_missing_fields_do_not_crash(self):
        out = ListenBrainzClient(FakeSession({'r1': {}})).recording_metadata(['r1'])
        self.assertEqual(out['r1']['year'], None)
        self.assertEqual(out['r1']['artist_mbids'], [])
        self.assertEqual((out['r1']['recording_tags'], out['r1']['artist_tags']), ([], []))

    def test_http_error_becomes_upstream_error(self):
        with self.assertRaises(UpstreamError):
            ListenBrainzClient(FakeSession([], ok=False)).similar_artists('seed')

    def test_responses_are_cached(self):
        s = FakeSession([])
        c = ListenBrainzClient(s)
        c.similar_artists('seed'); c.similar_artists('seed')
        self.assertEqual(len(s.calls), 1)


@override_settings(NEXTTRACK_STRATEGY='similarity')
class ApiUpstreamTests(SimpleTestCase):
    def test_upstream_failure_returns_502(self):
        with patch('recommender.strategies.SimilarityStrategy.next_track', side_effect=UpstreamError('down')):
            r = APIClient().post('/api/v1/next-track', {'tracks': ['seed']}, format='json')
        self.assertEqual(r.status_code, 502)


class StrategyTuningTests(SimpleTestCase):
    """Tag source weighting, strict era filter and the configurable call sizes."""

    prefs = {'discovery': 0.5, 'diversity': 1.0, 'tags': ['synth-pop'], 'era': None}

    def two_candidates(self, a_meta, b_meta):
        # 'a' comes from the more similar artist, so it wins unless tags or filters change things.
        return FakeClient(
            meta={'seed': m('S', 'Seed', 's1'), 'a': a_meta, 'b': b_meta},
            similar={'s1': [{'mbid': 'ar', 'name': 'Artist A', 'score': 100},
                            {'mbid': 'br', 'name': 'Artist B', 'score': 80}]},
            top={'ar': [rec('a', 10)], 'br': [rec('b', 10)]})

    def test_artist_tag_reported_with_source(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar', 1985, artist_tags=['synth-pop']),
                                m('B', 'Artist B', 'br', 1985))
        r = SimilarityStrategy(c).next_track(['seed'], self.prefs, [])
        self.assertEqual(r['track']['id'], 'a')
        self.assertIn('tag: synth-pop (artist)', r['reasons'])
        self.assertNotIn('tag: synth-pop (recording)', r['reasons'])

    def test_recording_tag_beats_artist_tag(self):
        # 'a' is more similar but only its artist is tagged; 'b' itself is tagged.
        c = self.two_candidates(m('A', 'Artist A', 'ar', 1985, artist_tags=['synth-pop']),
                                m('B', 'Artist B', 'br', 1985, tags=['synth-pop']))
        r = SimilarityStrategy(c).next_track(['seed'], self.prefs, [])
        self.assertEqual(r['track']['id'], 'b')
        self.assertIn('tag: synth-pop (recording)', r['reasons'])

    def test_artist_tag_scores_half_of_recording_tag(self):
        prefs = {**self.prefs, 'discovery': 1.0}  # flat popularity: similarity part is 0.5 for 'a'
        only_artist = SimilarityStrategy(self.two_candidates(
            m('A', 'Artist A', 'ar', 1985, artist_tags=['synth-pop']), m('B', 'Artist B', 'br', 1985)))
        only_rec = SimilarityStrategy(self.two_candidates(
            m('A', 'Artist A', 'ar', 1985, tags=['synth-pop']), m('B', 'Artist B', 'br', 1985)))
        self.assertAlmostEqual(only_artist.next_track(['seed'], prefs, [])['score'], 0.5 + 0.5)
        self.assertAlmostEqual(only_rec.next_track(['seed'], prefs, [])['score'], 0.5 + 1.0)

    def test_tag_on_both_levels_counted_once_as_recording(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar', 1985, tags=['synth-pop'], artist_tags=['synth-pop']),
                                m('B', 'Artist B', 'br', 1985))
        r = SimilarityStrategy(c).next_track(['seed'], {**self.prefs, 'discovery': 1.0}, [])
        self.assertEqual(r['score'], 1.5)
        self.assertEqual([x for x in r['reasons'] if x.startswith('tag:')], ['tag: synth-pop (recording)'])

    def test_era_filter_skips_unknown_year_by_default(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar', None), m('B', 'Artist B', 'br', 1990))
        r = SimilarityStrategy(c).next_track(['seed'], {**self.prefs, 'tags': [], 'era': [1980, 1995]}, [])
        self.assertEqual(r['track']['id'], 'b')
        self.assertNotIn('a', r['alternatives'])

    @override_settings(NEXTTRACK_ERA_ALLOW_UNKNOWN=True)
    def test_era_filter_can_allow_unknown_year(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar', None), m('B', 'Artist B', 'br', 1990))
        r = SimilarityStrategy(c).next_track(['seed'], {**self.prefs, 'tags': [], 'era': [1980, 1995]}, [])
        self.assertEqual(r['track']['id'], 'a')

    def test_no_era_preference_keeps_unknown_year(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar', None), m('B', 'Artist B', 'br', 1990))
        r = SimilarityStrategy(c).next_track(['seed'], {**self.prefs, 'tags': []}, [])
        self.assertEqual(r['track']['id'], 'a')

    def test_default_call_sizes(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar'), m('B', 'Artist B', 'br'))
        SimilarityStrategy(c).next_track(['seed'], self.prefs, [])
        self.assertIn(('similar', 5), c.limits)
        tops = [lim for kind, lim in c.limits if kind == 'top']
        self.assertTrue(tops and all(lim == 3 for lim in tops))

    @override_settings(NEXTTRACK_N_ARTISTS=1, NEXTTRACK_N_RECORDINGS=2)
    def test_call_sizes_come_from_settings(self):
        c = self.two_candidates(m('A', 'Artist A', 'ar'), m('B', 'Artist B', 'br'))
        SimilarityStrategy(c).next_track(['seed'], self.prefs, [])
        self.assertEqual(c.limits, [('similar', 1), ('top', 2), ('top', 2)])  # seed artist + 1 similar


class ScriptedResponse:
    def __init__(self, status=200, data=None, headers=None):
        self.status_code, self.data, self.headers = status, data, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'{self.status_code} error', response=self)

    def json(self):
        return self.data


class ScriptedSession:
    """Returns (or raises) the scripted outcomes in order, one per request."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    def request(self, method, url, **kw):
        self.calls += 1
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


@override_settings(LB_RETRIES=3, LB_BACKOFF=0.5, LB_RETRY_MAX_WAIT=10)
class RetryTests(SimpleTestCase):
    def make_client(self, *outcomes):
        self.waits = []
        self.session = ScriptedSession(*outcomes)
        return ListenBrainzClient(self.session, sleep=self.waits.append)

    def test_ssl_error_retried_then_succeeds(self):
        c = self.make_client(requests.exceptions.SSLError('eof'), ScriptedResponse(200, []))
        self.assertEqual(c.similar_artists('seed'), [])
        self.assertEqual(self.session.calls, 2)
        self.assertEqual(self.waits, [0.5])

    def test_backoff_is_exponential(self):
        c = self.make_client(requests.ConnectionError('reset'), requests.ConnectionError('reset'),
                        ScriptedResponse(200, []))
        c.similar_artists('seed')
        self.assertEqual(self.waits, [0.5, 1.0])

    def test_connection_errors_exhaust_attempts_then_upstream_error(self):
        c = self.make_client(*[requests.ConnectionError('down')] * 3)
        with self.assertRaises(UpstreamError):
            c.similar_artists('seed')
        self.assertEqual(self.session.calls, 3)
        self.assertEqual(self.waits, [0.5, 1.0])  # no wait after the last attempt

    def test_retryable_statuses(self):
        for status in (429, 502, 503):
            with self.subTest(status=status):
                c = self.make_client(ScriptedResponse(status), ScriptedResponse(200, []))
                self.assertEqual(c.similar_artists('seed'), [])
                self.assertEqual(self.session.calls, 2)

    def test_retry_after_seconds_honoured(self):
        c = self.make_client(ScriptedResponse(429, headers={'Retry-After': '7'}), ScriptedResponse(200, []))
        c.similar_artists('seed')
        self.assertEqual(self.waits, [7.0])

    def test_retry_after_http_date_honoured(self):
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime
        when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=5), usegmt=True)
        c = self.make_client(ScriptedResponse(503, headers={'Retry-After': when}), ScriptedResponse(200, []))
        c.similar_artists('seed')
        self.assertTrue(3 <= self.waits[0] <= 5, self.waits)

    def test_retry_after_capped(self):
        c = self.make_client(ScriptedResponse(429, headers={'Retry-After': '3600'}), ScriptedResponse(200, []))
        c.similar_artists('seed')
        self.assertEqual(self.waits, [10])

    def test_persistent_429_becomes_upstream_error(self):
        c = self.make_client(*[ScriptedResponse(429)] * 3)
        with self.assertRaises(UpstreamError):
            c.similar_artists('seed')
        self.assertEqual(self.session.calls, 3)

    def test_other_errors_not_retried(self):
        for status in (401, 404, 500):
            with self.subTest(status=status):
                c = self.make_client(ScriptedResponse(status))
                with self.assertRaises(UpstreamError):
                    c.similar_artists('seed')
                self.assertEqual(self.session.calls, 1)
                self.assertEqual(self.waits, [])

    def test_successful_retry_result_is_cached(self):
        c = self.make_client(requests.ConnectionError('x'), ScriptedResponse(200, []))
        c.similar_artists('seed'); c.similar_artists('seed')
        self.assertEqual(self.session.calls, 2)


@override_settings(NEXTTRACK_STRATEGY='similarity', LB_RETRIES=3)
class ApiRetryExhaustedTests(SimpleTestCase):
    def test_502_when_all_retries_fail(self):
        failing = ListenBrainzClient(ScriptedSession(*[requests.exceptions.SSLError('eof')] * 3),
                                     sleep=lambda s: None)
        with patch('recommender.strategies._client', failing):
            r = APIClient().post('/api/v1/next-track', {'tracks': ['seed']}, format='json')
        self.assertEqual(r.status_code, 502)
        self.assertIn('after 3 attempts', r.json()['detail'])
