import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from publicsources import healthcheck

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
HOURS = timedelta(hours=26)


def run(**kw):
    base = {
        "spider": "news_rss", "url": "http://x.test/feed", "run_id": "r", "finish_reason": "finished",
        "started": "2026-12-01T11:00:00Z", "finished": "2026-12-01T11:01:00Z", "seconds": 60, "pages": 3,
        "parsed": 20, "stored": 5, "duplicates": {"in_run": 0, "already_stored": 15, "same_text": 0},
        "rejected": 0, "rejected_reasons": {}, "layout_suspect_pages": 0, "layout_fallback_pages": 0,
        "retries": 0, "retry_after_waits": 0, "robots_forbidden": 0, "http_errors": 0,
        "topics_unavailable": 0, "blocked": False, "log_errors": 0,
    }
    base.update(kw)
    return base


def codes(r):
    return [c for c, _ in healthcheck.problems_for(r, NOW, HOURS)]


def test_a_quiet_day_with_nothing_new_is_healthy():
    assert codes(run(parsed=20, stored=0)) == []


def test_a_run_that_parsed_nothing_is_empty():
    assert codes(run(parsed=0, stored=0)) == ["EMPTY"]


def test_most_rows_rejected_means_the_layout_changed():
    assert codes(run(parsed=10, rejected=6, rejected_reasons={"missing_title": 6})) == ["LAYOUT"]


def test_exactly_half_rejected_is_not_yet_a_layout_alert():
    assert codes(run(parsed=10, rejected=5)) == []


def test_a_page_that_matched_no_layout_is_an_alert_even_when_other_pages_parsed():
    assert codes(run(layout_suspect_pages=1)) == ["LAYOUT"]


def test_blocked_and_failed_are_told_apart():
    assert codes(run(finish_reason="blocked", blocked=True, parsed=0)) == ["BLOCKED", "EMPTY"]
    assert codes(run(finish_reason="shutdown")) == ["FAILED"]


def test_a_summary_older_than_the_window_is_stale():
    assert codes(run(finished="2026-11-30T09:00:00Z")) == ["STALE"]
    assert codes(run(finished="2026-11-30T10:30:00Z")) == []  # 25.5 hours, inside the 26 hour window


def test_error_lines_alone_are_reported_when_rows_still_came_in():
    assert codes(run(log_errors=2)) == ["ERRORS"]


def write(tmp_path, name, **kw):
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    (runs / name).write_text(json.dumps(run(**kw)), encoding="utf-8")


def sources(tmp_path, *pairs):
    path = tmp_path / "sources.json"
    path.write_text(json.dumps({"sources": [{"spider": s, "url": u} for s, u in pairs]}), encoding="utf-8")
    return str(path)


def test_the_newest_summary_for_a_source_is_the_one_judged(tmp_path):
    write(tmp_path, "a-1.json", finished="2026-12-01T06:00:00Z", parsed=0)
    write(tmp_path, "a-2.json", finished="2026-12-01T11:00:00Z", parsed=20)
    assert healthcheck.check(str(tmp_path), sources(tmp_path, ("news_rss", "http://x.test/feed")), now=NOW) == []


def test_a_source_that_never_ran_is_an_alert(tmp_path):
    write(tmp_path, "a.json")
    lines = healthcheck.check(str(tmp_path), sources(tmp_path, ("news_rss", "http://x.test/feed"), ("reviews", "http://x.test/r")), now=NOW)
    assert len(lines) == 1 and " reviews http://x.test/r NO-RUN " in lines[0]


def test_main_exits_one_and_appends_an_alert_line_when_a_run_yielded_nothing(tmp_path, capsys):
    write(tmp_path, "a.json", parsed=0, stored=0, finished=NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
    code = healthcheck.main(["--data-dir", str(tmp_path), "--sources", sources(tmp_path, ("news_rss", "http://x.test/feed")),
                             "--max-age-hours", "100000"])
    assert code == 1
    log = (tmp_path / "alerts.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1 and " ALERT news_rss http://x.test/feed EMPTY nothing parsed from 3 page(s)" in log[0]
    assert "EMPTY" in capsys.readouterr().err


def test_main_exits_zero_and_writes_no_alert_when_healthy(tmp_path, capsys):
    write(tmp_path, "a.json", finished=NOW.strftime("%Y-%m-%dT%H:%M:%SZ"))
    code = healthcheck.main(["--data-dir", str(tmp_path), "--sources", sources(tmp_path, ("news_rss", "http://x.test/feed")),
                             "--max-age-hours", "100000"])
    assert code == 0 and not os.path.exists(tmp_path / "alerts.log")
    assert capsys.readouterr().out.startswith("HEALTHY")


def test_an_unreadable_summary_file_is_skipped_not_a_crash(tmp_path):
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs" / "bad.json").write_text("{not json", encoding="utf-8")
    assert healthcheck.latest_runs(str(tmp_path / "runs")) == {}
