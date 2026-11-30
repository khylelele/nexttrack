from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .lb_client import ListenBrainzClient, UpstreamError
from .strategies import SimilarityStrategy


def m(title, artist, art_id, year=None, tags=()):
    return {'title': title, 'artist': artist, 'artist_mbids': [art_id], 'year': year, 'tags': list(tags)}


class FakeClient:
    """Stands in for ListenBrainzClient with fixed data."""

    def __init__(self, meta, similar, top):
        self.meta, self.similar, self.top = meta, similar, top

    def recording_metadata(self, mbids):
        return {x: self.meta[x] for x in mbids if x in self.meta}

    def similar_artists(self, artist_mbid, limit=10):
        return self.similar.get(artist_mbid, [])[:limit]

    def top_recordings(self, artist_mbid, limit=5):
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
        self.assertIn('tag: rock', r['reasons'])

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
                                     'year': 1994, 'tags': ['rock', 'indie']})
        self.assertEqual(sess.calls[0][0], 'POST')

    def test_metadata_missing_fields_do_not_crash(self):
        out = ListenBrainzClient(FakeSession({'r1': {}})).recording_metadata(['r1'])
        self.assertEqual(out['r1']['year'], None)
        self.assertEqual(out['r1']['artist_mbids'], [])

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
