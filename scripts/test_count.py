#!/usr/bin/env python3
"""Print the number of collected tests, and check a document that quotes it.

Run from the repository with .venv/bin/python scripts/test_count.py.  The count
is what ``pytest --collect-only -q -m "not samples"`` reports, so it includes
tests that skip at run time.  ``--check FILE`` exits 1 when a line of FILE that
contains the marker ``test-count`` quotes a different number, for example
``<!-- test-count --> 1,449 pass``: the first number on a marked line is the
one compared, with or without thousands separators.  A file with no marked line
fails too, because a check that finds nothing has checked nothing.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MARKER = 'test-count'
_COLLECTED = re.compile(r'(\d+)(?:/\d+)? tests? collected')
_NUMBER = re.compile(r'\d[\d,]*')


def parse_collected(output):
    """The count in pytest's collect-only summary, or None when there is none."""
    found = _COLLECTED.findall(output)
    return int(found[-1]) if found else None


def collected_count():
    run = subprocess.run(
        [sys.executable, '-m', 'pytest', '--collect-only', '-q', '-m', 'not samples',
         '-p', 'no:cacheprovider'],
        cwd=ROOT, capture_output=True, text=True, check=False)
    count = parse_collected(run.stdout)
    if count is None:
        raise SystemExit(f'could not read a test count from pytest:\n{run.stdout[-500:]}{run.stderr[-500:]}')
    return count


def quoted_counts(text):
    """``[(line number, quoted count)]`` for every marked line that has a number."""
    quoted = []
    for number, line in enumerate(text.splitlines(), 1):
        if MARKER not in line:
            continue
        match = _NUMBER.search(line.replace(MARKER, ''))
        if match:
            quoted.append((number, int(match.group().replace(',', ''))))
    return quoted


def check(path, count):
    quoted = quoted_counts(Path(path).read_text())
    if not quoted:
        print(f'{path}: no line marked "{MARKER}" with a number', file=sys.stderr)
        return 1
    bad = [(number, value) for number, value in quoted if value != count]
    for number, value in bad:
        print(f'{path}:{number}: quotes {value}, but {count} tests are collected', file=sys.stderr)
    return 1 if bad else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', metavar='FILE', help='fail if a marked line in FILE quotes another number')
    args = parser.parse_args()
    count = collected_count()
    print(count)
    return check(args.check, count) if args.check else 0


if __name__ == '__main__':
    sys.exit(main())
