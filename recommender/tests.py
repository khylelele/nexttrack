from django.test import SimpleTestCase
from rest_framework.test import APIClient

URL = "/api/v1/next-track"


class NextTrackApiTests(SimpleTestCase):
    def setUp(self):
        self.client = APIClient()

    def test_returns_track_in_documented_format(self):
        r = self.client.post(URL, {"tracks": ["mbid-1", "mbid-2"],
                                   "preferences": {"discovery": 0.7, "tags": ["chill"], "era": [1990, 2010]}},
                             format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.json()), {"track", "score", "reasons", "alternatives"})
        self.assertEqual(set(r.json()["track"]), {"id", "title", "artist"})

    def test_never_returns_input_or_excluded_tracks(self):
        for _ in range(30):
            r = self.client.post(URL, {"tracks": ["mbid-1"], "exclude": ["mbid-2", "mbid-3"]}, format="json")
            self.assertNotIn(r.json()["track"]["id"], {"mbid-1", "mbid-2", "mbid-3"})

    def test_rejects_empty_tracks(self):
        self.assertEqual(self.client.post(URL, {"tracks": []}, format="json").status_code, 400)

    def test_rejects_bad_preferences(self):
        r = self.client.post(URL, {"tracks": ["a"], "preferences": {"discovery": 2}}, format="json")
        self.assertEqual(r.status_code, 400)
        r = self.client.post(URL, {"tracks": ["a"], "preferences": {"era": [2010, 1990]}}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_404_when_no_candidates(self):
        ids = [f"mbid-{i}" for i in range(1, 9)]
        self.assertEqual(self.client.post(URL, {"tracks": ids}, format="json").status_code, 404)
