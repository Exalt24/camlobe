import json
import os
import re
import subprocess
import sys

from scrapy.spiderloader import SpiderLoader
from scrapy.utils.project import get_project_settings

from publicsources import runner
from tests.conftest import CRAWL_DIR


def test_the_cron_line_has_five_time_fields_and_calls_the_runner():
    lines = [l for l in open(os.path.join(CRAWL_DIR, "deploy", "crawl.cron"), encoding="utf-8").read().splitlines()
             if l and not l.startswith("#") and "=" not in l.split()[0]]
    assert len(lines) == 1
    fields = lines[0].split(None, 5)
    assert fields[:5] == ["17", "*/6", "*", "*", "*"]
    assert "python -m publicsources.runner" in fields[5]


def test_the_systemd_units_point_at_the_runner_and_a_persistent_timer():
    service = open(os.path.join(CRAWL_DIR, "deploy", "camlobe-crawl.service"), encoding="utf-8").read()
    timer = open(os.path.join(CRAWL_DIR, "deploy", "camlobe-crawl.timer"), encoding="utf-8").read()
    assert "Type=oneshot" in service and re.search(r"^ExecStart=.* -m publicsources\.runner$", service, re.M)
    assert re.search(r"^OnCalendar=\S+", timer, re.M) and "Persistent=true" in timer


def test_every_source_names_a_real_spider_and_has_an_address():
    names = set(SpiderLoader.from_settings(_settings()).list())
    sources = json.load(open(os.path.join(CRAWL_DIR, "sources.json"), encoding="utf-8"))["sources"]
    assert sources and all(s["spider"] in names and s["url"].startswith("http") for s in sources)


def _settings():
    cwd = os.getcwd()
    os.chdir(CRAWL_DIR)
    try:
        return get_project_settings()
    finally:
        os.chdir(cwd)


def test_politeness_defaults_are_on():
    s = _settings()
    assert s.getbool("ROBOTSTXT_OBEY") and s.getbool("AUTOTHROTTLE_ENABLED") and s.getbool("RETRY_ENABLED")
    assert s.getfloat("DOWNLOAD_DELAY") >= 1 and s.getint("CONCURRENT_REQUESTS_PER_DOMAIN") == 1


def test_the_runner_builds_one_scrapy_command_per_source():
    cmd = runner.crawl_command({"spider": "reviews", "url": "http://x/r", "args": {"max_pages": 3}, "settings": {"DOWNLOAD_DELAY": 0}})
    assert cmd[:5] == [sys.executable, "-m", "scrapy", "crawl", "reviews"]
    assert cmd[5:] == ["-a", "url=http://x/r", "-a", "max_pages=3", "-s", "DOWNLOAD_DELAY=0"]


def run_runner(tmp_path, standin, sources):
    path = tmp_path / "sources.json"
    fast = {"DOWNLOAD_DELAY": 0, "AUTOTHROTTLE_ENABLED": "False", "DOWNLOAD_DELAY_JITTER": 0}
    path.write_text(json.dumps({"sources": [{"spider": sp, "url": standin.base + u, "settings": fast} for sp, u in sources]}), encoding="utf-8")
    data = tmp_path / "data"
    env = {**os.environ, "CRAWL_DATABASE_URL": f"sqlite:///{tmp_path / 'm.sqlite3'}"}
    done = subprocess.run([sys.executable, "-m", "publicsources.runner", "--sources", str(path), "--data-dir", str(data)],
                          cwd=CRAWL_DIR, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    return done, data


def test_a_scheduled_pass_over_healthy_sources_exits_zero(standin, tmp_path):
    done, data = run_runner(tmp_path, standin, [("news_rss", "/news/feed.xml"), ("reviews", "/reviews/")])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "HEALTHY" in done.stdout and not os.path.exists(data / "alerts.log")


def test_a_scheduled_pass_exits_one_and_alerts_when_one_source_yields_nothing(standin, tmp_path):
    done, data = run_runner(tmp_path, standin, [("news_rss", "/news/feed.xml"), ("news_rss", "/empty/feed.xml")])
    assert done.returncode == 1
    alerts = open(data / "alerts.log", encoding="utf-8").read().splitlines()
    assert len(alerts) == 1 and "/empty/feed.xml EMPTY" in alerts[0]
