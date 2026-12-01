"""Each test runs a real `scrapy crawl` in a child process against the local stand-in server."""
import time
from datetime import datetime, timezone

from publicsources import healthcheck

NEWS = "/news/feed.xml"


def titles(crawl):
    return sorted(r["title"] for r in crawl.rows())


def test_news_feed_follows_the_next_link_cleans_dedupes_and_tags(standin, crawl):
    r = crawl.run("news_rss", standin.base + NEWS)
    assert r.code == 0, r.log
    s = r.summary
    assert (s["finish_reason"], s["pages"], s["parsed"], s["stored"]) == ("finished", 3, 5, 4), s  # robots.txt and two feed pages
    assert s["duplicates"]["in_run"] == 1  # the same article under a utm address
    rows = {r["title"]: r for r in crawl.rows()}
    assert sorted(rows) == ["Acme raises prices again", "Competitor lures Acme customers", "Outage hits Acme checkout", "Reviewers love the new Acme app"]
    prices = rows["Acme raises prices again"]
    assert prices["body"] == "Acme says its subscription price goes up 12% in January."
    assert prices["url"] == standin.base + "/news/acme-prices"
    assert prices["published"] == "2026-11-27T08:00:00Z"
    assert prices["author"] == "Rae"
    assert '"pricing"' in prices["tags"] and '"kind:news"' in prices["tags"]
    assert '"reliability"' in rows["Outage hits Acme checkout"]["tags"] and '"support"' in rows["Outage hits Acme checkout"]["tags"]
    assert len(crawl.jsonl()) == 4
    assert len(crawl.csv_lines()) == 5  # header + 4
    assert {r["run_id"] for r in crawl.rows()} == {s["run_id"]} and s["run_id"]  # every row names the run that stored it


def test_a_second_run_stores_nothing_and_still_counts_as_healthy(standin, crawl):
    crawl.run("news_rss", standin.base + NEWS)
    second = crawl.run("news_rss", standin.base + NEWS)
    s = second.summary
    assert (s["parsed"], s["stored"]) == (5, 0)
    assert s["duplicates"]["already_stored"] == 5  # all five items, the utm copy included, are already there
    assert len(crawl.rows()) == 4 and len(crawl.jsonl()) == 4
    assert healthcheck.check(crawl.data, None, now=datetime.now(timezone.utc)) == []


def test_atom_feed_is_read_and_offsets_become_utc(standin, crawl):
    r = crawl.run("news_rss", standin.base + "/news/atom.xml")
    assert r.summary["stored"] == 2, r.log
    rows = {r["title"]: r for r in crawl.rows()}
    assert rows["Atom entry one"]["body"] == "The cost of the plan is a problem for small teams and they say so."
    assert rows["Atom entry two"]["published"] == "2026-11-30T01:00:00Z"
    assert rows["Atom entry one"]["author"] == "Kit"


def test_forum_reads_topic_lists_then_first_posts_and_does_not_fetch_what_robots_forbids(standin, crawl):
    r = crawl.run("forum_threads", standin.base + "/forum/")
    assert r.code == 0, r.log
    s = r.summary
    assert s["parsed"] == 6 and s["stored"] == 6, s  # topic 102 is listed on two pages and fetched once: Scrapy filters the repeat request
    rows = {r["url"].rsplit("/", 1)[1]: r for r in crawl.rows()}
    assert sorted(rows) == ["101", "102", "103", "104", "105", "9"]
    assert "Full first post of topic 101" in rows["101"]["body"]
    assert "must not be the stored body" not in rows["101"]["body"]
    assert rows["9"]["body"].startswith("Private staff thread: opening lines")  # the list snippet, the topic itself was never fetched
    assert "/forum/t/9" not in standin.paths()
    assert s["robots_forbidden"] == 1
    assert "/robots.txt" in standin.paths()


def test_turning_robots_off_does_fetch_the_forbidden_topic(standin, crawl):
    """The control for the test above: the same crawl with robots.txt ignored does request /forum/t/9."""
    crawl.run("forum_threads", standin.base + "/forum/", settings=["ROBOTSTXT_OBEY=False"])
    assert "/forum/t/9" in standin.paths()


def test_a_topic_that_errors_keeps_its_list_snippet(standin, crawl):
    standin.state.broken_topics = {"103"}
    r = crawl.run("forum_threads", standin.base + "/forum/", settings=["RETRY_TIMES=0"])
    assert r.summary["stored"] == 6 and r.summary["topics_unavailable"] == 2, r.log  # topic 103 (500) and topic 9 (robots.txt)
    rows = {r["url"].rsplit("/", 1)[1]: r for r in crawl.rows()}
    assert rows["103"]["body"] == "Switching to an alternative: opening lines of the topic."


def test_forum_falls_back_to_the_card_layout_and_counts_it(standin, crawl):
    r = crawl.run("forum_threads", standin.base + "/forum/?layout=cards")
    s = r.summary
    assert s["layout_fallback_pages"] == 3 and s["layout_suspect_pages"] == 0
    assert s["stored"] == 6


def test_forum_redesign_matches_no_layout_and_is_reported(standin, crawl):
    r = crawl.run("forum_threads", standin.base + "/forum/?layout=redesign")
    assert r.code == 0
    s = r.summary
    assert (s["parsed"], s["layout_suspect_pages"]) == (0, 1)
    codes = {c for c, _ in healthcheck.problems_for(s, datetime.now(timezone.utc), healthcheck.timedelta(hours=1))}
    assert {"EMPTY", "LAYOUT"} <= codes


def test_reviews_keep_the_rating_and_drop_the_same_review_under_two_addresses(standin, crawl):
    r = crawl.run("reviews", standin.base + "/reviews/")
    s = r.summary
    assert (s["parsed"], s["stored"], s["duplicates"]["same_text"]) == (4, 3, 1), s
    rows = {r["title"]: r for r in crawl.rows()}
    assert rows["Great value"]["rating"] == 5.0 and rows["Terrible support"]["rating"] == 1.0
    assert '"rating:high"' in rows["Great value"]["tags"] and '"rating:low"' in rows["Terrible support"]["tags"]
    assert '"support"' in rows["Terrible support"]["tags"] and '"complaint"' in rows["Terrible support"]["tags"]


def test_reviews_card_layout_is_a_counted_fallback(standin, crawl):
    r = crawl.run("reviews", standin.base + "/reviews/?variant=v2")
    assert r.summary["layout_fallback_pages"] == 2 and r.summary["stored"] == 3


def test_reviews_unknown_layout_is_reported_not_silent(standin, crawl):
    r = crawl.run("reviews", standin.base + "/reviews/?variant=v3")
    assert r.summary["parsed"] == 0 and r.summary["layout_suspect_pages"] == 1


def test_a_503_is_retried_and_the_feed_is_still_read(standin, crawl):
    r = crawl.run("news_rss", standin.base + "/flaky/feed.xml")
    s = r.summary
    assert (s["retries"], s["stored"], s["finish_reason"]) == (2, 1, "finished"), r.log


def test_a_429_with_retry_after_waits_that_long_before_the_retry(standin, crawl):
    r = crawl.run("news_rss", standin.base + "/limited/feed.xml")
    assert r.summary["stored"] == 1 and r.summary["retry_after_waits"] == 1, r.log
    hits = [h["t"] for h in standin.state.log if h["path"] == "/limited/feed.xml"]
    assert len(hits) == 2 and hits[1] - hits[0] >= 1.9


def test_a_block_ends_the_run_and_is_not_tried_again(standin, crawl):
    r = crawl.run("news_rss", standin.base + "/blocked/feed.xml")
    s = r.summary
    assert s["finish_reason"] == "blocked" and s["blocked"] is True
    assert [h["path"] for h in standin.state.log].count("/blocked/feed.xml") == 1
    problems = healthcheck.check(crawl.data, None)
    assert any("BLOCKED" in line for line in problems)


def test_a_page_that_is_not_a_feed_is_reported_as_a_layout_change(standin, crawl):
    r = crawl.run("news_rss", standin.base + "/notafeed/feed.xml")
    assert r.summary["layout_suspect_pages"] == 1 and r.summary["parsed"] == 0


def test_requests_are_spaced_by_the_download_delay(standin, crawl):
    crawl.run("news_rss", standin.base + NEWS, fast=False,
              settings=["DOWNLOAD_DELAY=0.5", "DOWNLOAD_DELAY_JITTER=0", "AUTOTHROTTLE_ENABLED=False"])
    times = [h["t"] for h in standin.state.log]
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 3 and min(gaps) >= 0.45, gaps


def test_the_crawler_says_who_it_is(standin, crawl):
    crawl.run("news_rss", standin.base + "/news/atom.xml")
    assert all("camlobe-publicsources" in h["ua"] and "robots.txt obeyed" in h["ua"] for h in standin.state.log)


def test_reddit_listing_uses_oauth_follows_the_after_cursor_and_sends_a_descriptive_agent(standin, crawl):
    env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "csecret", "REDDIT_USER_AGENT": "windows:camlobe-lab:0.1 (by /u/example)"}
    r = crawl.run("reddit_listing", "acme", args=[f"api_base={standin.base}", f"token_url={standin.base}/api/v1/access_token"], env=env)
    assert r.code == 0, r.log
    s = r.summary
    assert (s["pages"], s["parsed"], s["stored"]) == (4, 5, 5), s  # the token call and three listing pages
    assert standin.state.token_requests[0]["ua"] == env["REDDIT_USER_AGENT"]
    rows = crawl.rows()
    assert rows[0]["url"] == "https://www.reddit.com/r/acme/comments/a1/post_1"
    assert rows[0]["published"] == "2026-11-30T00:54:20Z" and rows[0]["source"] == "reddit.com"
    assert '"pricing"' in rows[0]["tags"]


def test_reddit_listing_without_credentials_stops_before_any_request(standin, crawl):
    r = crawl.run("reddit_listing", "acme", args=[f"api_base={standin.base}", f"token_url={standin.base}/api/v1/access_token"])
    assert r.summary["finish_reason"] == "missing_credentials"
    assert standin.state.log == []


def test_reddit_listing_refuses_an_agent_that_does_not_name_an_owner(standin, crawl):
    env = {"REDDIT_CLIENT_ID": "cid", "REDDIT_CLIENT_SECRET": "csecret", "REDDIT_USER_AGENT": "python-requests/2"}
    r = crawl.run("reddit_listing", "acme", args=[f"api_base={standin.base}", f"token_url={standin.base}/api/v1/access_token"], env=env)
    assert r.summary["finish_reason"] == "missing_credentials" and standin.state.log == []
