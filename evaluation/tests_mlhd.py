"""MLHD+ converter: tiny synthetic files only."""
import csv
import io
import os
import shutil
import subprocess
import tempfile
import unittest

from django.test import SimpleTestCase

from . import mlhd
from .sessions import read_log, sessionize

LINES = [
    '1368202881\tart-a\trel-1\t',
    '1368201449\tart-b\t\t',
    '1368200652\t\t\t',            # no artist: dropped
    'notanumber\tart-c\t\t',       # bad timestamp: dropped
    '1368200543',                  # too few columns: dropped
    '1368200000\tart-a\t\t',
]


class ParseLinesTests(SimpleTestCase):
    def test_keeps_only_listens_with_a_timestamp_and_an_artist(self):
        self.assertEqual(list(mlhd.parse_lines(LINES)),
                         [(1368202881, 'art-a'), (1368201449, 'art-b'), (1368200000, 'art-a')])

    def test_user_id_strips_the_extension(self):
        self.assertEqual(mlhd.user_id('/x/00/abc.txt.zst'), 'abc')
        self.assertEqual(mlhd.user_id('/x/00/abc.txt'), 'abc')


class FilesTests(SimpleTestCase):
    def make_tree(self, root, n=10):
        for i in range(n):
            folder = os.path.join(root, f'{i % 3:02d}')
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, f'user{i}.txt'), 'w', encoding='utf-8') as f:
                f.write('\n'.join(LINES) + '\n')
            with open(os.path.join(folder, 'ignore.md'), 'w') as f:
                f.write('x')

    def test_finds_user_files_recursively_and_ignores_other_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_tree(d)
            self.assertEqual(len(mlhd.user_files(d)), 10)

    def test_sample_is_seeded_and_the_right_size(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_tree(d)
            one = mlhd.sample_files(d, 4, seed=5)
            self.assertEqual(one, mlhd.sample_files(d, 4, seed=5))
            self.assertEqual(len(one), 4)
            self.assertNotEqual(one, mlhd.sample_files(d, 4, seed=6))
            self.assertEqual(len(mlhd.sample_files(d, 99)), 10)

    def test_write_csv_is_oldest_first_and_readable_by_the_evaluation(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_tree(d, n=1)
            out = io.StringIO()
            users, listens = mlhd.write_csv(mlhd.user_files(d), out)
            self.assertEqual((users, listens), (1, 3))
            rows = list(csv.reader(io.StringIO(out.getvalue())))
            self.assertEqual(rows[0], ['user', 'timestamp', 'artist_mbid'])
            self.assertEqual([int(r[1]) for r in rows[1:]], [1368200000, 1368201449, 1368202881])
            events = read_log(io.StringIO(out.getvalue()), id_column='artist_mbid')
            self.assertEqual([e[2] for e in events], ['art-a', 'art-b', 'art-a'])

    def test_main_writes_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.make_tree(d, n=6)
            target = os.path.join(d, 'out', 'sample.csv')
            err = io.StringIO()
            users, listens = mlhd.main([d, target, '--users', '3', '--seed', '2'], err=err)
            self.assertEqual((users, listens), (3, 9))
            self.assertTrue(os.path.exists(target))
            self.assertIn('3 users', err.getvalue())

    def test_a_long_gap_splits_sessions_after_conversion(self):
        # six distinct artists 1 minute apart, then a two hour gap, then six more
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'u.txt'), 'w') as f:
                for i in range(6):
                    f.write(f'{1000 + 60 * i}\tx{i}\t\t\n')
                for i in range(6):
                    f.write(f'{20000 + 60 * i}\ty{i}\t\t\n')
            out = io.StringIO()
            mlhd.write_csv(mlhd.user_files(d), out)
            events = read_log(io.StringIO(out.getvalue()), id_column='artist_mbid')
            self.assertEqual(len(sessionize(events)), 2)


@unittest.skipUnless(shutil.which('zstd'), 'zstd tool not installed')
class ZstdTests(SimpleTestCase):
    def test_reads_a_zst_file(self):
        with tempfile.TemporaryDirectory() as d:
            plain = os.path.join(d, 'u1.txt')
            with open(plain, 'w') as f:
                f.write('\n'.join(LINES) + '\n')
            subprocess.run(['zstd', '-q', plain, '-o', plain + '.zst'], check=True)
            os.remove(plain)
            paths = mlhd.user_files(d)
            self.assertTrue(paths[0].endswith('.txt.zst'))
            self.assertEqual(list(mlhd.parse_lines(mlhd.read_lines(paths[0])))[0], (1368202881, 'art-a'))
