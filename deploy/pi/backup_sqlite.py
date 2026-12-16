"""Copy a consistent Forge SQLite snapshot, including committed WAL transactions."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def backup(source: Path, destination: Path) -> int:
    source = source.resolve(strict=True)
    destination = destination.resolve()
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as live:
        # Exclusive creation prevents an import from replacing an active Pi database.
        with destination.open('xb'):
            pass
        try:
            with closing(sqlite3.connect(destination)) as copy:
                live.backup(copy)
                if copy.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise RuntimeError('SQLite integrity check failed for the backup.')
                live_count = copy.execute(
                    "SELECT count(*) FROM readings WHERE mode = 'live'"
                ).fetchone()[0]
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
    return live_count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    count = backup(args.source, args.destination)
    print(f'SQLite backup verified. Live readings: {count}. File: {args.destination}')
