"""SQLite connection and forward-only migration runner."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from btcbot.core.time import to_epoch_ms, utc_now

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    pass


def connect(path: str | Path) -> sqlite3.Connection:
    """Open the database (``":memory:"`` allowed), apply pragmas and migrations."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)  # explicit transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    migrate(conn)
    return conn


def connect_read_only(path: str | Path) -> sqlite3.Connection:
    """Open an existing database without any possibility to change it. No migrations."""
    uri = f"{Path(path).resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _available() -> list[tuple[int, str, Path]]:
    found = []
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = _NAME.match(f.name)
        if not m:
            raise MigrationError(f"badly named migration {f.name}")
        found.append((int(m.group(1)), f.stem, f))
    versions = [v for v, _, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migrations must be numbered 1..n without gaps: {versions}")
    return found


def latest_version() -> int:
    return _available()[-1][0]


def applied_versions(conn: sqlite3.Connection) -> list[int]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at_ms INTEGER NOT NULL)"
    )
    return [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending migrations, each atomically. Returns versions applied now."""
    done = set(applied_versions(conn))
    newly: list[int] = []
    for version, name, path in _available():
        if version in done:
            continue
        sql = path.read_text(encoding="utf-8")
        try:
            conn.execute("BEGIN")
            for statement in _split(sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at_ms) VALUES (?, ?, ?)",
                (version, name, to_epoch_ms(utc_now())),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            conn.execute("ROLLBACK")
            raise MigrationError(f"migration {name} failed: {exc}") from exc
        newly.append(version)
    unknown = done - {v for v, _, _ in _available()}
    if unknown:
        raise MigrationError(f"database has migrations unknown to this code: {sorted(unknown)}")
    return newly


def _split(sql: str) -> list[str]:
    """Separate statements. SQLite itself says where one ends, so triggers stay whole."""
    lines = [line for line in sql.splitlines() if not line.lstrip().startswith("--")]
    out, current = [], ""
    for line in lines:
        current += line + "\n"
        if sqlite3.complete_statement(current):
            out.append(current.strip())
            current = ""
    if current.strip():
        raise MigrationError(f"unfinished statement: {current.strip()[:60]}")
    return out
