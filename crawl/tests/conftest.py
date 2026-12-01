import glob
import json
import os
import sqlite3
import subprocess
import sys
import types

import pytest

from tests.standin import StandIn

CRAWL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAST = ["-s", "DOWNLOAD_DELAY=0", "-s", "AUTOTHROTTLE_ENABLED=False", "-s", "DOWNLOAD_DELAY_JITTER=0", "-s", "RETRY_AFTER_MAX=5"]


@pytest.fixture
def standin():
    srv = StandIn().start()
    yield srv
    srv.stop()


class Crawl:
    """One `scrapy crawl` in a child process (a Twisted reactor cannot restart in one process), with its own data folder."""

    def __init__(self, tmp_path):
        self.data = str(tmp_path / "data")
        self.db_url = f"sqlite:///{tmp_path / 'mentions.sqlite3'}"
        self.db_path = str(tmp_path / "mentions.sqlite3")

    def run(self, spider, url, args=(), settings=(), fast=True, env=None, db_url=None):
        cmd = [sys.executable, "-m", "scrapy", "crawl", spider, "-a", f"url={url}"]
        for a in args:
            cmd += ["-a", a]
        cmd += (FAST if fast else [])
        for s in settings:
            cmd += ["-s", s]
        cmd += ["-s", f"CRAWL_DATA_DIR={self.data}"]
        full_env = {**os.environ, "CRAWL_DATABASE_URL": db_url or self.db_url, **(env or {})}
        for k in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USER_AGENT"):
            if env is None or k not in env:
                full_env.pop(k, None)
        done = subprocess.run(cmd, cwd=CRAWL_DIR, env=full_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        return types.SimpleNamespace(code=done.returncode, out=done.stdout, err=done.stderr, summary=self.last_summary(spider), log=done.stderr + done.stdout)

    def last_summary(self, spider):
        files = sorted(glob.glob(os.path.join(self.data, "runs", f"{spider}-*.json")))
        if not files:
            return None
        with open(files[-1], encoding="utf-8") as fh:
            return json.load(fh)

    def rows(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute("SELECT * FROM mentions ORDER BY published, url")]
        finally:
            conn.close()

    def jsonl(self):
        path = os.path.join(self.data, "mentions.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]

    def csv_lines(self):
        with open(os.path.join(self.data, "mentions.csv"), encoding="utf-8") as fh:
            return fh.read().splitlines()


@pytest.fixture
def crawl(tmp_path):
    return Crawl(tmp_path)
