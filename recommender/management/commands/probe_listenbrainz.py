"""Print raw ListenBrainz responses for one recording MBID, to check field names.

    python manage.py probe_listenbrainz <recording-mbid>
"""
import json

from django.core.management.base import BaseCommand

from recommender.lb_client import ListenBrainzClient, UpstreamError


class Command(BaseCommand):
    help = 'Show ListenBrainz metadata, similar artists and top recordings for a recording MBID.'

    def add_arguments(self, parser):
        parser.add_argument('mbid')

    def show(self, title, data):
        self.stdout.write(f'--- {title} ---')
        self.stdout.write(json.dumps(data, indent=2)[:1500])

    def handle(self, *args, **opts):
        client = ListenBrainzClient()
        try:
            meta = client.recording_metadata([opts['mbid']])[opts['mbid']]
            self.show('parsed recording metadata', meta)
            if not meta['artist_mbids']:
                self.stderr.write('No artist MBID found: check the recording MBID and the metadata response.')
                return
            artist = meta['artist_mbids'][0]
            self.show('similar artists (first 3)', client.similar_artists(artist, limit=3))
            self.show('top recordings (first 3)', client.top_recordings(artist, limit=3))
        except UpstreamError as exc:
            self.stderr.write(str(exc))
