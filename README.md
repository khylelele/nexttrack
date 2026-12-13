# NextTrack: A Music Recommendation API

CM3070 Final Year Project. A stateless REST API that takes recent track IDs plus user
preferences and returns the next track to play, with the reasons it was chosen. No login,
no listening history stored.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py test
python manage.py runserver
```

## Endpoint (prototype)

`POST /api/v1/next-track`

```json
{
  "tracks": ["mbid-1", "mbid-2"],
  "preferences": {"discovery": 0.7, "diversity": 0.4, "tags": ["chill"], "era": [1990, 2010]},
  "exclude": ["mbid-4"]
}
```

Response: `{"track": {"id","title","artist"}, "score", "reasons": [], "alternatives": []}`

The prototype picks at random from a small placeholder catalogue (also the evaluation
baseline). The real scoring strategy will use MusicBrainz / ListenBrainz data.

## Progress

- `logs/`: weekly progress logs (planning and implementation)

## Using ListenBrainz data (similarity strategy)

The default strategy is a random baseline that works offline. The similarity strategy finds
the input track's artist, asks ListenBrainz for similar artists (co-listening in real listening
sessions), takes their most popular recordings as candidates, then scores them with the
preferences (tags, era, discovery, diversity).

1. `pip install -r requirements.txt`
2. Get a free ListenBrainz user token at https://listenbrainz.org/settings/ and set it as the
   `LB_TOKEN` environment variable. The top-recordings (popularity) endpoint returns 401 without it.
   - bash: `export LB_TOKEN="<token>"`
   - PowerShell: `$env:LB_TOKEN="<token>"`

   Never commit the token: keep it in the environment (or an untracked `.env`), not in the code.
3. Check the live responses for one MusicBrainz recording ID:
   `python manage.py probe_listenbrainz <recording-mbid>`
   If a printed field is empty or an error appears, the field names in `recommender/lb_client.py` need adjusting.
4. Run with real data:
   ```
   export NEXTTRACK_STRATEGY=similarity
   export LB_USER_AGENT="NextTrackFYP/0.1 (you@your-email)"
   python manage.py runserver
   curl -X POST localhost:8000/api/v1/next-track -H 'Content-Type: application/json' \
     -d '{"tracks":["<recording-mbid>"],"preferences":{"tags":["rock"],"diversity":0.7}}'
   ```
Tests use fake responses and need no network: `python manage.py test` (41 tests).

Tuning (environment variables, defaults in `config/settings.py`):

| Variable | Default | Meaning |
|---|---|---|
| `NEXTTRACK_N_ARTISTS` | 5 | similar artists examined per input track |
| `NEXTTRACK_N_RECORDINGS` | 3 | candidates kept per artist (the full list is still fetched, so this does not reduce calls) |
| `NEXTTRACK_ERA_ALLOW_UNKNOWN` | false | keep candidates with no release year when an era is set |
| `NEXTTRACK_W_SIMILARITY` | 1.0 | w_s, weight of the similarity term S |
| `NEXTTRACK_W_TAGS` | 1.0 | w_t, weight of the tag-match term T |
| `NEXTTRACK_W_REPEAT` | 1.0 | w_r, weight of the same-artist penalty R (scaled by the diversity preference) |
| `LB_RETRIES` | 3 | attempts per ListenBrainz call (dropped connections, 429/502/503) |
| `LB_BACKOFF` | 0.5 | first retry wait in seconds, doubled each retry; `Retry-After` wins if sent |
| `LB_RETRY_MAX_WAIT` | 10 | cap on any single wait, in seconds |

The similarity strategy scores each candidate as `score(c) = w_s*S + w_t*T - w_r*R`. The
weights must be numbers >= 0; `python manage.py check` (and `runserver`) reports invalid values
as `recommender.E001`. The defaults (all 1.0) give the same rankings and scores as the earlier
fixed weights. Reasons list the terms that contribute, largest weighted contribution first; a
term that contributes 0 (weight 0, or diversity 0 for the penalty) gives no reason.

Tag reasons say where the match came from: `tag: synth-pop (recording)` counts fully,
`tag: synth-pop (artist)` (the artist is tagged, not necessarily the song) counts half.

## Known limits

- **Cold-cache latency.** The first request for new input tracks makes sequential ListenBrainz
  calls: `2 + n x (N_ARTISTS + 2)` for n input tracks, so 9 for one input track with the defaults
  (2 metadata calls, plus 1 similar-artists call and 6 top-recordings calls per input track).
  Only `NEXTTRACK_N_ARTISTS` changes this count. It can take several seconds: 4.8 s cold, one
  live run. Repeat requests use the in-memory cache and return in well under a second. The cache
  is per process and empties on restart.
- **Needs a ListenBrainz token.** The popularity endpoint returns 401 without `LB_TOKEN`, so the
  similarity strategy depends on a server-side token that must be kept out of the repository.
- **Depends on ListenBrainz uptime and rate limits.** Retries with backoff cover short outages
  and rate limiting. If every attempt fails, the API returns 502; there is no offline fallback
  for the similarity strategy (the random baseline is a separate setting).
- **Ranking depends on data coverage.** Tag matches need tags on MusicBrainz, and many recordings
  have few or none, so artist-level tags often stand in. With an era set, recordings with no known
  release year are skipped by default, so sparse metadata can shrink the candidate pool or return 404.

## Corrections

- Commit `1b96a02` says the old settings made "about 20" ListenBrainz calls per request and lists
  "recordings per artist 5 -> 3" under fewer calls. Both are wrong. With the old settings
  (8 similar artists) one input track made 12 calls (`2 + 1 x (8 + 2)`); the defaults now make 9.
  The reduction comes from `NEXTTRACK_N_ARTISTS` (8 -> 5) only.
