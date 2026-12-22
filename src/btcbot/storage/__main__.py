"""Backup of the database: ``python -m btcbot.storage backup FILE [--db PATH]``.

Safe while the other programs run. The copy is checked before it gets its name, and an
existing file is never overwritten.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from btcbot.config import load_config
from btcbot.storage.db import connect_read_only


def backup(db: Path, to: Path) -> None:
    if to.exists():
        raise FileExistsError(f"{to} exists already")
    to.parent.mkdir(parents=True, exist_ok=True)
    part = to.with_name(to.name + ".part")
    part.unlink(missing_ok=True)
    with closing(connect_read_only(db)) as source, closing(sqlite3.connect(part)) as copy:
        source.backup(copy)
        found = copy.execute("PRAGMA integrity_check").fetchone()[0]
        if found != "ok":
            raise sqlite3.DatabaseError(f"the copy is damaged: {found}")
        copy.execute("PRAGMA journal_mode=DELETE")  # one file, nothing next to it
    part.rename(to)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m btcbot.storage", description=__doc__)
    p.add_argument("command", choices=["backup"])
    p.add_argument("file", type=Path)
    p.add_argument("--db", type=Path)
    a = p.parse_args(argv)
    db = a.db or Path(load_config().config.data.db_path)
    try:
        if not db.is_file():
            raise FileNotFoundError(f"no database at {db}")
        backup(db, a.file)
    except (OSError, sqlite3.Error) as e:
        print(e, file=sys.stderr)
        return 1
    print(f"{a.file}: {a.file.stat().st_size / 1_000_000:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
