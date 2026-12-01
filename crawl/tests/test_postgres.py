"""The Postgres sink, against a real Postgres. Set CRAWL_TEST_PG to an admin address (the compose one is
postgresql://camlobe:camlobe@localhost:5434/camlobe). Without it these tests skip, unless CRAWL_REQUIRE_PG=1, which fails them instead (CI sets it)."""
import os
import uuid

import pytest

from publicsources.store import PostgresStore

ADMIN = os.environ.get("CRAWL_TEST_PG")
if not ADMIN and os.environ.get("CRAWL_REQUIRE_PG") == "1":
    pytest.fail("CRAWL_REQUIRE_PG=1 but CRAWL_TEST_PG is not set", pytrace=False)
pytestmark = pytest.mark.skipif(not ADMIN, reason="CRAWL_TEST_PG not set")


@pytest.fixture
def pg_dsn():
    import psycopg

    name = "crawl_test_" + uuid.uuid4().hex[:8]
    admin = psycopg.connect(ADMIN, autocommit=True)
    admin.execute(f'CREATE DATABASE "{name}"')
    head, _, _ = ADMIN.rpartition("/")
    yield f"{head}/{name}"
    admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    admin.close()


def test_spider_run_writes_typed_rows_and_a_second_run_adds_none(standin, crawl, pg_dsn):
    import psycopg

    first = crawl.run("news_rss", standin.base + "/news/feed.xml", db_url=pg_dsn)
    assert first.code == 0, first.log
    assert (first.summary["parsed"], first.summary["stored"]) == (5, 4)
    second = crawl.run("news_rss", standin.base + "/news/feed.xml", db_url=pg_dsn)
    assert (second.summary["parsed"], second.summary["stored"]) == (5, 0)
    with psycopg.connect(pg_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM mentions").fetchone()[0] == 4
        row = conn.execute("SELECT tags, published, pg_typeof(tags)::text, pg_typeof(published)::text FROM mentions "
                           "WHERE title = 'Acme raises prices again'").fetchone()
        assert row[0] == ["kind:news", "pricing"] and row[2] == "text[]" and row[3] == "timestamp with time zone"
        assert row[1].isoformat() == "2026-11-27T08:00:00+00:00"
        # the tag column is indexed for "every mention tagged pricing"
        assert conn.execute("SELECT count(*) FROM mentions WHERE tags @> ARRAY['pricing']").fetchone()[0] == 2


def test_the_primary_key_refuses_a_second_row_for_one_key(pg_dsn):
    store = PostgresStore(pg_dsn)
    row = dict(key="k1", content_hash=None, source="s", spider="x", kind="news", url="https://s/a", title="t", body="b",
               author="a", rating=None, published="2026-11-27T08:00:00Z", fetched_at="2026-11-27T09:00:00Z", tags=["a"], run_id="r")
    assert store.insert(row) is True
    assert store.insert(row) is False
    assert store.count() == 1
