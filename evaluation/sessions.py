"""Listening log -> sessions.

A session is one user's listens with no gap longer than GAP_MINUTES between consecutive
listens. Only sessions with at least MIN_DISTINCT different recordings are kept.
"""
import csv
from collections import defaultdict
from datetime import datetime, timezone

GAP_MINUTES = 30
MIN_DISTINCT = 6
COLUMNS = ('user', 'timestamp', 'recording_mbid')


def parse_timestamp(value):
    """Seconds since the epoch from Unix seconds ('1700000000', '1700000000.5') or ISO 8601
    ('2026-12-13T10:00:00Z', '2026-12-13 10:00:00+01:00'). ISO without a zone is read as UTC."""
    value = str(value).strip()
    try:
        return float(value)
    except ValueError:
        pass
    if value.endswith(('Z', 'z')):
        value = value[:-1] + '+00:00'
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def read_log(fileobj, id_column='recording_mbid'):
    """[(user, epoch_seconds, id)] from a CSV with a header row naming the columns user,
    timestamp and `id_column` (any order; extra columns ignored). Blank rows are skipped.

    id_column is 'recording_mbid' for a recording-level log and 'artist_mbid' for an
    artist-level log (MLHD+ has artist MBIDs but no recording MBIDs)."""
    columns = ('user', 'timestamp', id_column)
    reader = csv.DictReader(fileobj)
    missing = [c for c in columns if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f'CSV header must contain {", ".join(columns)}; missing: {", ".join(missing)}')
    events = []
    for line_no, row in enumerate(reader, start=2):
        if not any((row.get(c) or '').strip() for c in columns):
            continue
        try:
            ts = parse_timestamp(row['timestamp'])
        except ValueError as exc:
            raise ValueError(f'line {line_no}: bad timestamp {row["timestamp"]!r}') from exc
        events.append((row['user'].strip(), ts, row[id_column].strip()))
    return events


def sessionize(events, gap_minutes=GAP_MINUTES, min_distinct=MIN_DISTINCT):
    """Cut events into sessions: [[recording_mbid, ...], ...] in time order.

    Events are grouped by user and sorted by time (equal times keep input order). A gap of
    more than gap_minutes between consecutive listens starts a new session; a gap of exactly
    gap_minutes does not. Sessions with fewer than min_distinct different recordings are dropped.
    Sessions are returned grouped by user (users in first-seen order), each user's in time order.
    """
    by_user = defaultdict(list)
    for i, (user, ts, mbid) in enumerate(events):
        by_user[user].append((ts, i, mbid))
    gap = gap_minutes * 60
    sessions = []
    for user in by_user:
        listens = sorted(by_user[user])
        current, last_ts = [], None
        for ts, _, mbid in listens:
            if last_ts is not None and ts - last_ts > gap:
                sessions.append(current)
                current = []
            current.append(mbid)
            last_ts = ts
        if current:
            sessions.append(current)
    return [s for s in sessions if len(set(s)) >= min_distinct]
