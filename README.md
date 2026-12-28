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

## Strategies

Chosen with `NEXTTRACK_STRATEGY`. All three return the same response shape. Any other value
is an error: `python manage.py check` (and `runserver`) reports it as `recommender.E002`.

| Name | What it does | Data |
|---|---|---|
| `random` (default) | random pick from a small placeholder catalogue; prototype and baseline | offline |
| `popularity` | baseline: the similarity strategy's candidate pool and filters, ranked only by p(c) = listen count / that artist's highest retrieved count | ListenBrainz |
| `similarity` | main strategy: similar artists by co-listening, scored by `w_s*S + w_t*T - w_r*R` | ListenBrainz |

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
Tests use fake responses and need no network: `python manage.py test` (147 tests).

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
| `LB_CACHE_FILE` | (empty) | SQLite file that keeps every ListenBrainz response (no expiry; headers and the token are never stored); empty = memory cache only |
| `LB_OFFLINE` | false | answer only from `LB_CACHE_FILE`; a miss is an upstream error (502) and nothing is sent |
| `LB_MIN_INTERVAL` | 0 | minimum seconds between live ListenBrainz calls |

The similarity strategy scores each candidate as `score(c) = w_s*S + w_t*T - w_r*R`. The
weights must be numbers >= 0; `python manage.py check` (and `runserver`) reports invalid values
as `recommender.E001`. The defaults (all 1.0) give the same rankings and scores as the earlier
fixed weights. Reasons list the terms that contribute, largest weighted contribution first; a
term that contributes 0 (weight 0, or diversity 0 for the penalty) gives no reason.

Tag reasons say where the match came from: `tag: synth-pop (recording)` counts fully,
`tag: synth-pop (artist)` (the artist is tagged, not necessarily the song) counts half.

## Offline evaluation

`evaluation/` scores a strategy on a listening log. Nothing is downloaded: you supply the CSV.

```bash
python -m evaluation log.csv --strategy popularity   # or random, similarity
```

- **Input:** a CSV with a header containing `user`, `timestamp` (Unix seconds or ISO 8601) and
  `recording_mbid`.
- **Sessions:** each user's listens are split at gaps over 30 minutes; sessions with fewer than
  6 distinct recordings are dropped (`--gap-minutes`, `--min-tracks`).
- **Cases:** one per session. The target is the last track; the input is the up to 5 most recent
  distinct earlier tracks, not counting the target (`--context`).
- **Output:** hit rate@10, MRR@10 and coverage@10 (share of the log's distinct tracks that appear
  in any top-10 list). `--k` changes the cut-off; `--max-sessions` limits the run.
- `random` runs offline. `popularity` and `similarity` use the real recommender code on
  ListenBrainz data: about 37 calls per case on a cold cache with the defaults.
- **Cache and offline replay:** every ListenBrainz response is saved in `data/lb_cache.sqlite3`
  (`--cache`), and live calls are spaced by `--throttle` seconds (default 1.0). Run once online
  to fill the cache, then repeat with `--offline`: no network, the same data, and any cache miss
  is counted as an upstream error. Both strategies share the cache, so filling it with one
  usually covers the other.

```bash
python -m evaluation data/sample.csv --strategy similarity --max-sessions 50   # online, fills the cache
python -m evaluation data/sample.csv --strategy similarity --offline           # replay, no network
python -m evaluation data/sample.csv --strategy popularity --offline
```

### Artist level (MLHD+)

MLHD+ has artist MBIDs but **no recording MBIDs** (checked on 150 users and 1,404,269 listens: the
recording column was empty on every line; artist MBIDs were on 70.5% of lines). So the offline test
on MLHD+ runs at artist level:

- `--level artist` reads an `artist_mbid` column. Cases are artist sequences: the target is the last
  artist of a session, the inputs are the up to 5 most recent different artists before it.
- The strategies rank from artist seeds. A **hit** means the true next artist is among the first k
  *different* artists of the recommended recordings. Hit rate, MRR and coverage are computed on
  artists. `random` picks random artists from the log, never an input artist.
- Convert MLHD+ files to the CSV (needs the `zstd` tool; users are sampled at random with a seed;
  listens without an artist MBID are left out):

```bash
python -m evaluation.mlhd path/to/mlhdplus-partial-0 data/mlhd_sample.csv --users 100 --seed 1
python -m evaluation data/mlhd_sample.csv --level artist --strategy random --seed 1 --offset 0 --max-sessions 200      # tuning
python -m evaluation data/mlhd_sample.csv --level artist --strategy random --seed 1 --offset 200 --max-sessions 500    # test
```

`--seed` shuffles the sessions with that seed and `--offset`/`--max-sessions` cut the tuning and test
sets (200 then 500). Use the same seed and the same CSV for every strategy.

MLHD+ has a non-commercial licence: `data/` is ignored by git, so the files and the CSV are never
committed. Do not redistribute them.

**Status.** The code is unit-tested on small synthetic sessions. The whole pipeline has been run on a
real MLHD+ sample (100 users, 847,065 listens, 26,665 artists) with the `random` baseline only: hit
rate@10 0.000 on both 200 tuning and 500 test sessions, as expected for random picks among that many
artists. `popularity` and `similarity` have not been run on it yet: they need live ListenBrainz data
(`LB_TOKEN`), about `n x (N_ARTISTS + 2) + 1` calls per case on a cold cache (36 with 5 inputs).

## Testing

`python manage.py test` runs 147 tests in about 0.1 s. All are offline: ListenBrainz is replaced
by fake responses, so the results do not depend on the network or on live data.

| Test file | Tests | What it checks |
|---|---|---|
| `recommender/tests.py` | 5 | API format, input and excluded tracks never returned, bad requests rejected, 404 when there are no candidates |
| `recommender/tests_similarity.py` | 36 | scoring terms (similarity, tags, era, discovery, diversity), tag source reasons, client calls, retries and backoff, 502 when every attempt fails |
| `recommender/tests_popularity.py` | 19 | popularity ranking, exclusions, era filter, same response shape for every strategy, strategy selection and unknown names |
| `recommender/tests_weights.py` | 16 | default weights reproduce the earlier results, each weight changes the ranking, score equals the weighted sum, reasons follow the terms, invalid weights rejected |
| `recommender/tests_cache.py` | 13 | disk cache record and offline replay, token never stored, call throttling |
| `evaluation/tests.py` | 25 | timestamps, session splitting at 30 minutes, at least 6 distinct tracks, hit rate, MRR, coverage, command line |
| `recommender/tests_artist_seeds.py` | 7 | ranking from artist seeds gives the same result as the same artist's recording, artist MBIDs in the rows |
| `evaluation/tests_artist.py` | 18 | artist-level hit rate, MRR and coverage, artist random baseline, `--level`, `--seed`, `--offset` |
| `evaluation/tests_mlhd.py` | 8 | MLHD+ line parsing, seeded user sampling, CSV output, reading `.zst` files |

Test criteria: the scoring must equal the equations in the report (checked on exact values), the
defaults must not change any result, every strategy must return the same response shape, and an
upstream failure must give a clear error and never a wrong answer.

Coverage (`coverage run manage.py test`): 95% of the application statements (711, 37 not run);
98% leaving out `probe_listenbrainz`, a manual command for checking live responses.

Not covered by these tests: how ListenBrainz behaves live, and how good the recommendations are.
Quality is measured by the offline evaluation and the user study, not by unit tests.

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
