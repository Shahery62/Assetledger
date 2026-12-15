from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_DB_PATH = Path(os.environ.get("ASSETLEDGER_DB", "assetledger.db"))
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "sql" / "schema.sql"


def get_connection(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path_str = str(db_path)
    if path_str != ":memory:" and not path_str.startswith("file:"):
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path_str)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(
    db_path: str | Path = DEFAULT_DB_PATH,
    schema_path: str | Path = SCHEMA_PATH,
) -> None:
    sql = Path(schema_path).read_text(encoding="utf-8")
    with closing(get_connection(db_path)) as conn:
        with conn:
            conn.executescript(sql)
