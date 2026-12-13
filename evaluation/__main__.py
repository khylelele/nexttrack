"""Command line: evaluate a strategy on a listening-log CSV.

    python -m evaluation log.csv --strategy popularity
    python -m evaluation log.csv --strategy random --k 10 --context 5 --max-sessions 200

The CSV needs a header with user, timestamp, recording_mbid (timestamp in Unix seconds or
ISO 8601). Nothing is downloaded. The 'random' strategy runs fully offline (its placeholder
catalogue will not match real IDs, so it scores 0). 'popularity' and 'similarity' run the real
recommender code on ListenBrainz data: about 2 + 5 x (N_ARTISTS + 2) calls per case on a cold
cache (37 with the defaults).

Every ListenBrainz response is saved in a SQLite cache (--cache, default
data/lb_cache.sqlite3), and live calls are spaced by --throttle seconds. Run once online to
fill the cache, then repeat with --offline: no network, identical data, cache misses counted
as upstream errors. LB_TOKEN must be set for the online run.
"""
import argparse
import os
import sys


def build_parser():
    p = argparse.ArgumentParser(prog='python -m evaluation', description=__doc__.split('\n\n')[0])
    p.add_argument('csv', help='listening log CSV: user, timestamp, recording_mbid')
    p.add_argument('--strategy', default='popularity', choices=['random', 'popularity', 'similarity'])
    p.add_argument('--k', type=int, default=10, help='cut-off for hit rate, MRR and coverage (default 10)')
    p.add_argument('--context', type=int, default=5, help='input tracks per case (default 5)')
    p.add_argument('--gap-minutes', type=float, default=30, help='session gap (default 30)')
    p.add_argument('--min-tracks', type=int, default=6, help='minimum distinct tracks per session (default 6)')
    p.add_argument('--max-sessions', type=int, default=None, help='use only the first N sessions')
    p.add_argument('--cache', default=os.path.join('data', 'lb_cache.sqlite3'),
                   help='SQLite file for ListenBrainz responses (default data/lb_cache.sqlite3)')
    p.add_argument('--offline', action='store_true',
                   help='use only cached ListenBrainz responses; send nothing upstream')
    p.add_argument('--throttle', type=float, default=1.0,
                   help='minimum seconds between live ListenBrainz calls (default 1.0)')
    return p


def main(argv=None, out=None, strategy=None, session=None):
    """Run the evaluation and print the results.

    Tests can pass in a `strategy`, or an HTTP `session` for the ListenBrainz client."""
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()

    from recommender.lb_client import ListenBrainzClient, UpstreamError
    from recommender.strategies import LB_STRATEGIES, get_strategy

    from .runner import evaluate, make_cases
    from .sessions import read_log, sessionize

    with open(args.csv, newline='', encoding='utf-8') as f:
        events = read_log(f)
    sessions = sessionize(events, gap_minutes=args.gap_minutes, min_distinct=args.min_tracks)
    if args.max_sessions is not None:
        sessions = sessions[:args.max_sessions]
    cases = make_cases(sessions, context=args.context)
    catalogue = {mbid for _, _, mbid in events}

    client = None
    if strategy is None:
        if args.strategy in LB_STRATEGIES:
            client = ListenBrainzClient(session=session, cache_path=args.cache, offline=args.offline,
                                        min_interval=args.throttle)
            mode = 'offline, cache only' if args.offline else f'online, {args.throttle:g} s between calls'
            print(f'note: {args.strategy} uses ListenBrainz data ({mode}; cache {args.cache} '
                  f'holds {len(client.disk)} responses; {len(cases)} cases).', file=sys.stderr)
            strategy = LB_STRATEGIES[args.strategy](client)
        else:
            strategy = get_strategy(args.strategy)
    res = evaluate(strategy, cases, catalogue, k=args.k, errors=(UpstreamError,))
    if client is not None:
        res['upstream'] = dict(client.stats)
        client.disk.close()

    users = len({u for u, _, _ in events})
    print(f'strategy: {args.strategy}', file=out)
    print(f'log: {len(events)} listens, {users} users, {len(catalogue)} distinct tracks', file=out)
    print(f'sessions: {len(sessions)} (gap > {args.gap_minutes:g} min splits, '
          f'>= {args.min_tracks} distinct tracks); cases: {res["cases"]}', file=out)
    print(f'hit rate@{args.k}: {res["hit_rate"]:.3f}', file=out)
    print(f'MRR@{args.k}: {res["mrr"]:.3f}', file=out)
    print(f'coverage@{args.k}: {res["coverage"]:.3f} ({res["covered"]} of {res["catalogue"]} '
          f'distinct tracks in the log)', file=out)
    print(f'no recommendation: {res["no_recommendation"]}; upstream errors: {res["errors"]}', file=out)
    if 'upstream' in res:
        s = res['upstream']
        print(f'ListenBrainz: {s.get("live", 0)} live calls, {s.get("disk_hits", 0)} from the disk cache, '
              f'{s.get("memory_hits", 0)} from memory, {s.get("offline_misses", 0)} offline misses', file=out)
    return res


if __name__ == '__main__':
    main()
