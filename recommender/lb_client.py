"""Small ListenBrainz client: similar artists (Labs API), top recordings, recording metadata.

Only track and artist metadata is cached, in memory, for a limited time. Nothing about
users is stored. The HTTP session is injectable so tests never touch the network.

Response shapes follow the ListenBrainz docs. Check them on a real call with:
    python manage.py probe_listenbrainz <recording-mbid>
and adjust the parsing below if a field name differs.
"""
import time

import requests
from django.conf import settings


class UpstreamError(Exception):
    """A data source failed."""


class ListenBrainzClient:
    def __init__(self, session=None, ttl=3600):
        self.session = session or requests.Session()
        self.ttl = ttl
        self._cache = {}  # key -> (stored_at, data)

    def _request(self, method, url, params=None, body=None):
        key = (method, url, tuple(sorted((params or {}).items())), repr(body))
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self.ttl:
            return hit[1]
        headers = {'User-Agent': settings.LB_USER_AGENT}
        if settings.LB_TOKEN:
            headers['Authorization'] = f'Token {settings.LB_TOKEN}'
        try:
            resp = self.session.request(method, url, params=params, json=body,
                                        timeout=settings.LB_TIMEOUT, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise UpstreamError(f'ListenBrainz request failed: {exc}') from exc
        self._cache[key] = (time.time(), data)
        return data

    def get_json(self, url, params):
        return self._request('GET', url, params=params)

    def similar_artists(self, artist_mbid, limit=10):
        """[{'mbid', 'name', 'score'}] for artists similar to `artist_mbid`, best first."""
        data = self.get_json(f'{settings.LB_LABS_URL}/similar-artists/json',
                             {'artist_mbids': artist_mbid, 'algorithm': settings.LB_SIMILARITY_ALGORITHM})
        rows = data if isinstance(data, list) else (data.get('data') or [])
        out = [{'mbid': r['artist_mbid'], 'name': r.get('name', ''), 'score': float(r.get('score') or 0)}
               for r in rows if isinstance(r, dict) and r.get('artist_mbid') and r['artist_mbid'] != artist_mbid]
        out.sort(key=lambda r: r['score'], reverse=True)
        return out[:limit]

    def top_recordings(self, artist_mbid, limit=5):
        """[{'mbid', 'title', 'artist', 'listens'}] most listened recordings by an artist."""
        # artist MBID is a path parameter; this endpoint requires LB_TOKEN (401 without one)
        data = self.get_json(f'{settings.LB_API_URL}/1/popularity/top-recordings-for-artist/{artist_mbid}', {})
        rows = data if isinstance(data, list) else []
        out = [{'mbid': r['recording_mbid'], 'title': r.get('recording_name', ''),
                'artist': r.get('artist_name', ''), 'listens': int(r.get('total_listen_count') or 0)}
               for r in rows if isinstance(r, dict) and r.get('recording_mbid')]
        out.sort(key=lambda r: r['listens'], reverse=True)
        return out[:limit]

    def recording_metadata(self, mbids):
        """{mbid: {'title','artist','artist_mbids','year','tags'}} via POST /1/metadata/recording/."""
        mbids = list(dict.fromkeys(mbids))
        if not mbids:
            return {}
        data = self._request('POST', f'{settings.LB_API_URL}/1/metadata/recording/',
                             body={'recording_mbids': mbids, 'inc': 'artist tag release'})
        if not isinstance(data, dict):
            data = {}
        meta = {}
        for mbid in mbids:
            entry = data.get(mbid) or {}
            artist = entry.get('artist') or {}
            tag_block = entry.get('tag') or {}
            tags = [t['tag'].lower() for key in ('recording', 'artist')
                    for t in tag_block.get(key, []) if isinstance(t, dict) and t.get('tag')]
            year = (entry.get('release') or {}).get('year')
            meta[mbid] = {
                'title': (entry.get('recording') or {}).get('name') or '',
                'artist': artist.get('name') or '',
                'artist_mbids': [a['artist_mbid'] for a in artist.get('artists', [])
                                 if isinstance(a, dict) and a.get('artist_mbid')],
                'year': int(year) if str(year or '').isdigit() else None,
                'tags': list(dict.fromkeys(tags)),
            }
        return meta
