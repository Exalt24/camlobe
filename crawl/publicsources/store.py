# LIFESPAN: permanent
"""One table of mentions, in Postgres when CRAWL_DATABASE_URL is a postgresql:// address and in a SQLite file otherwise."""
import json
import os
import sqlite3
from datetime import datetime, timezone

COLUMNS = (
    "key", "content_hash", "source", "spider", "kind", "url", "title", "body",
    "author", "rating", "published", "fetched_at", "tags", "run_id",
)

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS mentions (
    key TEXT PRIMARY KEY,
    content_hash TEXT,
    source TEXT NOT NULL,
    spider TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL,
    rating REAL,
    published TEXT,
    fetched_at TEXT NOT NULL,
    tags TEXT NOT NULL,
    run_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mentions_content_hash ON mentions (content_hash);
CREATE TABLE IF NOT EXISTS enrichments (
    key TEXT NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (key, kind)
);
"""

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS mentions (
    key text PRIMARY KEY,
    content_hash text,
    source text NOT NULL,
    spider text NOT NULL,
    kind text NOT NULL,
    url text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    author text NOT NULL,
    rating double precision,
    published timestamptz,
    fetched_at timestamptz NOT NULL,
    tags text[] NOT NULL,
    run_id text NOT NULL
);
CREATE INDEX IF NOT EXISTS mentions_content_hash ON mentions (content_hash);
CREATE INDEX IF NOT EXISTS mentions_tags ON mentions USING gin (tags);
CREATE TABLE IF NOT EXISTS enrichments (
    key text NOT NULL,
    kind text NOT NULL,
    data jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (key, kind)
);
"""


def open_store(url, data_dir="data"):
    if url.startswith(("postgresql://", "postgres://")):
        return PostgresStore(url)
    if url.startswith("sqlite:///"):
        path = url[len("sqlite:///"):]
    elif url:
        raise ValueError(f"CRAWL_DATABASE_URL must start with postgresql:// or sqlite:///, got {url.split(':')[0]}://")
    else:
        path = os.path.join(data_dir, "mentions.sqlite3")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    return SqliteStore(path)


class SqliteStore:
    placeholder = "?"

    def __init__(self, path):
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.conn.executescript(SQLITE_SCHEMA)

    def has_key(self, key):
        return self.conn.execute("SELECT 1 FROM mentions WHERE key = ?", (key,)).fetchone() is not None

    def has_content(self, content_hash):
        return self.conn.execute("SELECT 1 FROM mentions WHERE content_hash = ?", (content_hash,)).fetchone() is not None

    def insert(self, row):
        """True when the row is new. A key that is already stored is left alone."""
        values = [json.dumps(row["tags"]) if c == "tags" else row.get(c) for c in COLUMNS]
        cur = self.conn.execute(
            f"INSERT INTO mentions ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))}) ON CONFLICT (key) DO NOTHING",
            values,
        )
        return cur.rowcount == 1

    def insert_enrichment(self, key, kind, data):
        """The video or LLM details of one mention, kept apart from the mention row so an older table needs no migration."""
        self.conn.execute(
            "INSERT INTO enrichments (key, kind, data, created_at) VALUES (?, ?, ?, ?) ON CONFLICT (key, kind) DO NOTHING",
            (key, kind, json.dumps(data, ensure_ascii=False), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        )

    def enrichments(self, key):
        return {k: json.loads(d) for k, d in self.conn.execute("SELECT kind, data FROM enrichments WHERE key = ?", (key,))}

    def count(self):
        return self.conn.execute("SELECT count(*) FROM mentions").fetchone()[0]

    def close(self):
        self.conn.close()


class PostgresStore:
    def __init__(self, dsn):
        import psycopg  # imported here so a SQLite-only install does not need the driver

        self.conn = psycopg.connect(dsn, autocommit=True)
        self.conn.execute(POSTGRES_SCHEMA)

    def has_key(self, key):
        return self.conn.execute("SELECT 1 FROM mentions WHERE key = %s", (key,)).fetchone() is not None

    def has_content(self, content_hash):
        return self.conn.execute("SELECT 1 FROM mentions WHERE content_hash = %s", (content_hash,)).fetchone() is not None

    def insert(self, row):
        values = [row.get(c) for c in COLUMNS]
        cur = self.conn.execute(
            f"INSERT INTO mentions ({', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * len(COLUMNS))}) ON CONFLICT (key) DO NOTHING",
            values,
        )
        return cur.rowcount == 1

    def insert_enrichment(self, key, kind, data):
        from psycopg.types.json import Jsonb

        self.conn.execute(
            "INSERT INTO enrichments (key, kind, data) VALUES (%s, %s, %s) ON CONFLICT (key, kind) DO NOTHING",
            (key, kind, Jsonb(data)),
        )

    def enrichments(self, key):
        return {k: d for k, d in self.conn.execute("SELECT kind, data FROM enrichments WHERE key = %s", (key,))}

    def count(self):
        return self.conn.execute("SELECT count(*) FROM mentions").fetchone()[0]

    def close(self):
        self.conn.close()
