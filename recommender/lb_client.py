"""Small ListenBrainz client: similar artists (Labs API), top recordings, recording metadata.

Only track and artist metadata is cached: in memory for a limited time and, optionally, in a
SQLite file (LB_CACHE_FILE) so evaluations can be replayed offline (LB_OFFLINE). Nothing about
users is stored, and request headers (including the token) never go into the cache. The HTTP
session is injectable so tests never touch the network.

Response shapes follow the ListenBrainz docs. Check them on a real call with:
    python manage.py probe_listenbrainz <recording-mbid>
and adjust the parsing below if a field name differs.
"""
import json
import os
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from django.conf import settings

# Responses worth retrying: rate limited, or the upstream briefly unavailable.
RETRY_STATUSES = {429, 502, 503}


class UpstreamError(Exception):
    """A data source failed."""


def retry_after_seconds(value):
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date), or None."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class DiskCache:
    """ListenBrainz responses in a SQLite file, keyed by method, URL, params and body.

    Entries do not expire: the file is a fixed snapshot, so an offline evaluation can be
    repeated with exactly the same data. Delete the file to refresh it.
    """

    def __init__(self, path):
        self.path = path
        folder = os.path.dirname(os.path.abspath(path))
        os.makedirs(folder, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute('CREATE TABLE IF NOT EXISTS responses '
                               '(key TEXT PRIMARY KEY, data TEXT NOT NULL, stored_at REAL NOT NULL)')

    def get(self, key):
        """(True, data) if stored, else (False, None)."""
        with self._lock:
            row = self._conn.execute('SELECT data FROM responses WHERE key = ?', (key,)).fetchone()
        return (True, json.loads(row[0])) if row else (False, None)

    def put(self, key, data):
        with self._lock, self._conn:
            self._conn.execute('INSERT OR REPLACE INTO responses VALUES (?, ?, ?)',
                               (key, json.dumps(data), time.time()))

    def __len__(self):
        with self._lock:
            return self._conn.execute('SELECT COUNT(*) FROM responses').fetchone()[0]

    def close(self):
        self._conn.close()


def cache_key(method, url, params, body):
    """Stable text key for a request. Headers are deliberately not part of it."""
    return json.dumps([method, url, sorted((params or {}).items()), body], sort_keys=True)


class ListenBrainzClient:
    """ListenBrainz access with retries, an in-memory cache and an optional disk cache.

    cache_path   SQLite file for responses (default settings.LB_CACHE_FILE; '' = none).
    offline      answer only from the caches; a miss raises UpstreamError and nothing is sent
                 (default settings.LB_OFFLINE).
    min_interval minimum seconds between live requests, to stay under rate limits
                 (default settings.LB_MIN_INTERVAL).
    stats        Counter of 'live', 'memory_hits', 'disk_hits' and 'offline_misses'.
    """

    def __init__(self, session=None, ttl=3600, sleep=time.sleep, cache_path=None, offline=None,
                 min_interval=None, clock=time.monotonic):
        self.session = session or requests.Session()
        self.ttl = ttl
        self._sleep = sleep  # injectable so tests do not actually wait
        self._clock = clock
        self._cache = {}  # key -> (stored_at, data)
        path = settings.LB_CACHE_FILE if cache_path is None else cache_path
        self.disk = DiskCache(path) if path else None
        self.offline = settings.LB_OFFLINE if offline is None else offline
        if self.offline and self.disk is None:
            raise ValueError('offline mode needs a cache file (LB_CACHE_FILE or cache_path)')
        self.min_interval = settings.LB_MIN_INTERVAL if min_interval is None else min_interval
        self._last_live = None
        self.stats = Counter()

    def _wait(self, attempt, retry_after=None):
        """Exponential backoff (base, 2*base, 4*base...), or Retry-After when given; capped."""
        delay = retry_after if retry_after is not None else settings.LB_BACKOFF * 2 ** (attempt - 1)
        self._sleep(min(delay, settings.LB_RETRY_MAX_WAIT))

    def _throttle(self):
        """Wait so that live requests are at least min_interval seconds apart."""
        if self.min_interval and self._last_live is not None:
            gap = self.min_interval - (self._clock() - self._last_live)
            if gap > 0:
                self._sleep(gap)
        self._last_live = self._clock()

    def _request(self, method, url, params=None, body=None):
        key = cache_key(method, url, params, body)
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self.ttl:
            self.stats['memory_hits'] += 1
            return hit[1]
        if self.disk is not None:
            found, data = self.disk.get(key)
            if found:
                self.stats['disk_hits'] += 1
                self._cache[key] = (time.time(), data)
                return data
        if self.offline:
            self.stats['offline_misses'] += 1
            raise UpstreamError(f'offline: not in the ListenBrainz cache: {method} {url}')
        headers = {'User-Agent': settings.LB_USER_AGENT}
        if settings.LB_TOKEN:
            headers['Authorization'] = f'Token {settings.LB_TOKEN}'
        attempts = max(1, settings.LB_RETRIES)
        for attempt in range(1, attempts + 1):
            self._throttle()
            self.stats['live'] += 1
            try:
                resp = self.session.request(method, url, params=params, json=body,
                                            timeout=settings.LB_TIMEOUT, headers=headers)
            except requests.ConnectionError as exc:  # includes SSLError and connect timeouts
                if attempt == attempts:
                    raise UpstreamError(f'ListenBrainz request failed after {attempts} attempts: {exc}') from exc
                self._wait(attempt)
                continue
            except requests.RequestException as exc:
                raise UpstreamError(f'ListenBrainz request failed: {exc}') from exc
            if resp.status_code in RETRY_STATUSES and attempt < attempts:
                self._wait(attempt, retry_after_seconds(resp.headers.get('Retry-After')))
                continue
            try:
                resp.raise_for_status()
                data = resp.json()
            except (requests.RequestException, ValueError) as exc:
                raise UpstreamError(f'ListenBrainz request failed: {exc}') from exc
            self._cache[key] = (time.time(), data)
            if self.disk is not None:
                self.disk.put(key, data)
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
        """{mbid: {'title','artist','artist_mbids','year','recording_tags','artist_tags'}}
        via POST /1/metadata/recording/. Recording and artist tags are kept apart because an
        artist's tags (e.g. Michael Jackson: synth-pop) do not necessarily describe each song."""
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
            rec_tags, art_tags = ([t['tag'].lower() for t in tag_block.get(key) or []
                                   if isinstance(t, dict) and t.get('tag')]
                                  for key in ('recording', 'artist'))
            year = (entry.get('release') or {}).get('year')
            meta[mbid] = {
                'title': (entry.get('recording') or {}).get('name') or '',
                'artist': artist.get('name') or '',
                'artist_mbids': [a['artist_mbid'] for a in artist.get('artists', [])
                                 if isinstance(a, dict) and a.get('artist_mbid')],
                'year': int(year) if str(year or '').isdigit() else None,
                'recording_tags': list(dict.fromkeys(rec_tags)),
                'artist_tags': list(dict.fromkeys(art_tags)),
            }
        return meta
