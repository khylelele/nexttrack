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
Tests use fake responses and need no network: `python manage.py test` (21 tests).
