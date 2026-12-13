"""Command line: evaluate a strategy on a listening-log CSV.

    python -m evaluation log.csv --strategy popularity
    python -m evaluation log.csv --strategy random --k 10 --context 5 --max-sessions 200

The CSV needs a header with user, timestamp, recording_mbid (timestamp in Unix seconds or
ISO 8601). Nothing is downloaded. The 'random' strategy runs fully offline (its placeholder
catalogue will not match real IDs, so it scores 0). 'popularity' and 'similarity' run the real
recommender code, which fetches candidate data from ListenBrainz: about 2 + 5 x (N_ARTISTS + 2)
calls per case on a cold cache (37 with the defaults), cached afterwards. Use --max-sessions to
keep runs small and LB_TOKEN set.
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
    return p


def main(argv=None, out=None, strategy=None):
    """Run the evaluation and print the results. `strategy` lets tests pass one in."""
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    import django
    django.setup()

    from recommender.lb_client import UpstreamError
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

    if strategy is None:
        if args.strategy in LB_STRATEGIES:
            print(f'note: {args.strategy} fetches candidate data from ListenBrainz '
                  f'({len(cases)} cases).', file=sys.stderr)
        strategy = get_strategy(args.strategy)
    res = evaluate(strategy, cases, catalogue, k=args.k, errors=(UpstreamError,))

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
    return res


if __name__ == '__main__':
    main()
