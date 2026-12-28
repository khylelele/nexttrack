"""Turn MLHD+ listening files into the artist-level CSV that `python -m evaluation --level artist` reads.

    python -m evaluation.mlhd path/to/mlhdplus-partial-0 data/mlhd_sample.csv --users 400 --seed 1

MLHD+ has one file per user (`<user-uuid>.txt.zst`, or plain `.txt`), one listen per line:
timestamp (Unix seconds), artist MBID, release MBID, recording MBID, separated by tabs. In the
files checked (150 users, 1,404,269 listens) the recording MBID was always empty, which is why the
evaluation runs at artist level. Listens with no artist MBID are left out before sessions are cut.

The users are a random sample (seeded, so the same command gives the same CSV). Reading .zst
files needs the `zstd` command line tool. MLHD+ has a non-commercial licence: keep the data and
the CSV out of the repository (`data/` is ignored) and do not redistribute them.
"""
import argparse
import csv
import os
import random
import shutil
import subprocess
import sys


def parse_lines(lines):
    """(timestamp, artist_mbid) for each listen that has a numeric timestamp and an artist MBID."""
    for line in lines:
        parts = line.rstrip('\r\n').split('\t')
        if len(parts) < 2 or not parts[1].strip():
            continue
        try:
            ts = int(parts[0])
        except ValueError:
            continue
        yield ts, parts[1].strip()


def read_lines(path):
    """Text lines of a user file; .zst files are decompressed with the zstd tool."""
    if path.endswith('.zst'):
        if shutil.which('zstd') is None:
            raise RuntimeError('reading .zst files needs the zstd command line tool (not found on PATH)')
        out = subprocess.run(['zstd', '-dc', path], capture_output=True, check=True)
        return out.stdout.decode('utf-8', errors='replace').splitlines()
    with open(path, encoding='utf-8', errors='replace') as f:
        return f.read().splitlines()


def user_files(root):
    """Sorted paths of all user files (.txt.zst or .txt) under root."""
    found = []
    for folder, _, names in os.walk(root):
        found += [os.path.join(folder, n) for n in names if n.endswith(('.txt.zst', '.txt'))]
    return sorted(found)


def user_id(path):
    """The user UUID: the file name without .txt.zst or .txt."""
    name = os.path.basename(path)
    for suffix in ('.txt.zst', '.txt'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def sample_files(root, users, seed=0):
    """`users` user files chosen at random (seeded) from root, in sorted order."""
    files = user_files(root)
    if users >= len(files):
        return files
    return sorted(random.Random(seed).sample(files, users))


def write_csv(paths, out_file):
    """Write user,timestamp,artist_mbid rows (oldest first per user). Returns (users, listens)."""
    writer = csv.writer(out_file, lineterminator='\n')
    writer.writerow(['user', 'timestamp', 'artist_mbid'])
    users = listens = 0
    for path in paths:
        events = sorted(parse_lines(read_lines(path)))
        if not events:
            continue
        users += 1
        for ts, artist in events:
            writer.writerow([user_id(path), ts, artist])
            listens += 1
    return users, listens


def main(argv=None, err=None):
    err = err or sys.stderr
    p = argparse.ArgumentParser(prog='python -m evaluation.mlhd', description=__doc__.split('\n\n')[0])
    p.add_argument('root', help='folder with the MLHD+ user files (searched recursively)')
    p.add_argument('out', help='CSV file to write (user, timestamp, artist_mbid)')
    p.add_argument('--users', type=int, default=400, help='how many users to sample (default 400)')
    p.add_argument('--seed', type=int, default=0, help='sampling seed (default 0)')
    args = p.parse_args(argv)
    paths = sample_files(args.root, args.users, args.seed)
    if not paths:
        raise SystemExit(f'no .txt.zst or .txt user files under {args.root}')
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, 'w', newline='', encoding='utf-8') as f:
        users, listens = write_csv(paths, f)
    print(f'{args.out}: {users} users, {listens} listens with an artist MBID '
          f'(sampled {len(paths)} files, seed {args.seed})', file=err)
    return users, listens


if __name__ == '__main__':
    main()
