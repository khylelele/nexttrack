"""Offline evaluation of NextTrack strategies on a listening log (no dataset download).

sessions.py - read a (user, timestamp, recording_mbid) CSV and cut it into sessions
metrics.py  - hit rate at k, reciprocal rank / MRR, catalogue coverage
runner.py   - build next-track cases from sessions and score a strategy on them
__main__.py - command line: python -m evaluation <log.csv> --strategy popularity
"""
