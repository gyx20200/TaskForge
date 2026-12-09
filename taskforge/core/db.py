"""SQLite connection + schema bootstrap + transaction primitive.

Durability choices (they matter for the kill -9 demo):

* ``journal_mode=WAL``  — a killed process leaves a recoverable WAL, not a
  corrupt database.
* ``synchronous=FULL``  — a COMMIT that returned is on disk before we move on.
  Slower than NORMAL, and exactly what makes "the event I saw is the event
  that survived" true.
* ``BEGIN IMMEDIATE``   — take the write lock up front instead of upgrading
  mid-transaction (avoids SQLITE_BUSY deadlocks once we grow beyond one writer).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(path: str | Path) -> sqlite3.Connection:
    """Open (and if needed create) the ledger database."""
    db_path = Path(path)
    if db_path.parent and str(db_path.parent) not in ("", "."):
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version == SCHEMA_VERSION:
        return
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"ledger schema is v{version}, this TaskForge build understands v{SCHEMA_VERSION}. "
            "Refusing to open a newer database."
        )
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One ledger transaction. Ledger methods never nest these."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def open_ledger(path: str | Path) -> tuple[sqlite3.Connection, "Ledger"]:  # noqa: F821
    """Connect, bootstrap the schema, and wrap the connection in a Ledger.

    Lives here (not in cli.py) because the worker, the CLI and the evaluation
    runner must open the ledger *exactly the same way* — otherwise the eval
    numbers describe a different database than the one users run.
    """
    from .ledger import Ledger  # local import: ledger imports db, avoid a cycle

    conn = connect(path)
    init_schema(conn)
    return conn, Ledger(conn)
