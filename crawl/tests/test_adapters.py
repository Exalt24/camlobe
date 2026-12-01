# LIFESPAN: permanent
"""The Apify and Firecrawl adapters, against stand-ins that answer with the shapes recorded from the real services."""
import json

import pytest

from publicsources.adapters import AdapterFailed, AdapterRefused
from publicsources.adapters.apify import ApifyAdapter, map_item
from publicsources.adapters.firecrawl import FirecrawlAdapter
from tests.standin_services import APIFY_TOKEN, FIRECRAWL_KEY

ACTOR = "apify/website-content-crawler"


def apify(standin, **kw):
    return ApifyAdapter(kw.pop("token", APIFY_TOKEN), api_url=standin.base + "/apify", **kw)


def firecrawl(standin, key=FIRECRAWL_KEY, **kw):
    return FirecrawlAdapter(key, api_url=standin.base + "/firecrawl", **kw)


# ------------------------------------------------------------------ Apify

def test_apify_runs_an_actor_with_its_caps_and_maps_the_dataset_items(standin):
    adapter = apify(standin, run_input={"startUrls": [{"url": "https://quotes.toscrape.com/"}]}, max_items=2, timeout_secs=120, max_total_charge_usd="0.25")
    records = list(adapter.fetch(ACTOR))
    assert [r["url"] for r in records] == ["https://quotes.toscrape.com/", "https://quotes.toscrape.com/login"]
    assert records[0]["title"] == "Quotes to Scrape"  # from metadata.title: this actor has no top level title
    assert records[0]["body"].startswith("Quotes to Scrape")
    run = standin.state.apify_runs["run1"]
    assert run["actor"] == "apify~website-content-crawler"
    assert run["input"] == {"startUrls": [{"url": "https://quotes.toscrape.com/"}]}
    assert run["query"]["maxItems"] == "2" and run["query"]["maxTotalChargeUsd"] == "0.25" and run["query"]["timeout"] == "120"
    assert adapter.usage["status"] == "SUCCEEDED" and adapter.usage["items"] == 2 and adapter.usage["usage_total_usd"] > 0


def test_apify_reads_no_more_items_than_max_items(standin):
    assert len(list(apify(standin, max_items=1).fetch(ACTOR))) == 1


def test_apify_a_failed_run_is_a_failure_and_no_item_is_read(standin):
    adapter = apify(standin)
    with pytest.raises(AdapterFailed, match="FAILED"):
        list(adapter.fetch("bad/failing"))
    assert not any("/datasets/" in p for p in standin.paths())


def test_apify_a_wrong_token_is_a_refusal_asked_once(standin):
    with pytest.raises(AdapterRefused, match="401"):
        list(apify(standin, token="nope").fetch(ACTOR))
    assert len(standin.paths()) == 1


def test_apify_a_rented_actor_is_a_refusal_not_a_retry(standin):
    with pytest.raises(AdapterRefused, match="403"):
        list(apify(standin).fetch("paid/rental"))
    assert len(standin.paths()) == 1


def test_apify_without_a_token_is_refused_before_any_request(standin):
    with pytest.raises(AdapterRefused, match="APIFY_TOKEN"):
        apify(standin, token="")
    assert standin.paths() == []


def test_map_item_takes_the_first_key_that_holds_something_and_leaves_nested_values_out():
    item = {"title": "", "headline": "Real headline", "metadata": {"title": "Meta title"}, "author": {"name": "Rae"}, "rating": {"value": 5}, "text": "Body"}
    mapped = map_item(item)
    assert mapped["title"] == "Meta title"  # list order: title (empty, skipped), metadata.title, headline
    assert mapped["author"] == "Rae"
    assert mapped["rating"] is None  # a dict is not a rating, and its repr must not be stored
    assert mapped["body"] == "Body" and mapped["url"] is None


def test_map_item_follows_an_override_mapping():
    assert map_item({"myTitle": "T", "title": "ignored"}, {"title": ["myTitle"]}) == {"title": "T"}


# ------------------------------------------------------------------ Firecrawl

def test_firecrawl_maps_markdown_and_metadata_to_one_record(standin):
    adapter = firecrawl(standin)
    (record,) = list(adapter.fetch("https://example.com/post/1"))
    assert record["url"] == "https://example.com/post/1" and record["title"] == "Our Blogs | Python.org"
    assert record["body"].startswith("**Notice:**") and record["host"] == "example.com"
    sent = standin.state.firecrawl_requests[0]
    assert sent["auth"] == f"Bearer {FIRECRAWL_KEY}"
    assert sent["body"] == {"url": "https://example.com/post/1", "formats": ["markdown"], "onlyMainContent": True}
    assert adapter.usage["page_status"] == 200 and adapter.usage["credits_used"] == 1


def test_firecrawl_402_is_a_refusal_asked_once(standin):
    with pytest.raises(AdapterRefused, match="402"):
        list(firecrawl(standin, key="fc-spent").fetch("https://example.com/a"))
    assert len(standin.state.firecrawl_requests) == 1


def test_firecrawl_401_is_a_refusal_asked_once(standin):
    with pytest.raises(AdapterRefused, match="401"):
        list(firecrawl(standin, key="fc-wrong").fetch("https://example.com/a"))
    assert len(standin.state.firecrawl_requests) == 1


def test_firecrawl_holds_for_retry_after_on_a_429_then_succeeds(standin):
    adapter = firecrawl(standin)
    (record,) = list(adapter.fetch("https://example.com/limited"))
    assert record["title"] and len(standin.state.firecrawl_requests) == 2 and adapter.usage["retries"] == 1


def test_firecrawl_retries_a_502_then_succeeds(standin):
    assert len(list(firecrawl(standin).fetch("https://example.com/flaky"))) == 1
    assert len(standin.state.firecrawl_requests) == 2


def test_firecrawl_a_page_that_itself_answered_404_is_not_a_mention(standin):
    with pytest.raises(AdapterFailed, match="404"):
        list(firecrawl(standin).fetch("https://example.com/missing"))


def test_firecrawl_an_answer_without_markdown_is_a_failure(standin):
    with pytest.raises(AdapterFailed, match="no markdown"):
        list(firecrawl(standin).fetch("https://example.com/empty"))


def test_firecrawl_without_a_key_is_refused_before_any_request(standin):
    with pytest.raises(AdapterRefused, match="FIRECRAWL_API_KEY"):
        firecrawl(standin, key="")
    assert standin.state.firecrawl_requests == []


# ------------------------------------------------------------------ the spiders that own them (a real `scrapy crawl` each)

def apify_args(standin, **extra):
    args = [f"api_base={standin.base}/apify", "run_input=" + json.dumps({"startUrls": [{"url": "https://quotes.toscrape.com/"}]})]
    return args + [f"{k}={v}" for k, v in extra.items()]


def test_apify_spider_stores_the_actor_items_and_a_second_pass_stores_none(standin, crawl):
    env = {"APIFY_TOKEN": APIFY_TOKEN}
    r = crawl.run("apify_actor", ACTOR, args=apify_args(standin), env=env)
    assert r.code == 0, r.log
    assert r.summary["finish_reason"] == "finished" and r.summary["parsed"] == 3 and r.summary["stored"] == 3
    rows = crawl.rows()
    assert {row["url"] for row in rows} == {"https://quotes.toscrape.com/", "https://quotes.toscrape.com/login", "https://quotes.toscrape.com/author/Albert-Einstein"}
    assert {row["spider"] for row in rows} == {"apify_actor"} and {row["source"] for row in rows} == {"quotes.toscrape.com"}
    assert all("kind:page" in json.loads(row["tags"]) and row["run_id"] == r.summary["run_id"] for row in rows)
    again = crawl.run("apify_actor", ACTOR, args=apify_args(standin), env=env)
    assert again.summary["stored"] == 0 and again.summary["duplicates"]["already_stored"] + again.summary["duplicates"]["same_text"] >= 3


def test_apify_spider_honours_max_items(standin, crawl):
    r = crawl.run("apify_actor", ACTOR, args=apify_args(standin, max_items=2), env={"APIFY_TOKEN": APIFY_TOKEN})
    assert r.summary["stored"] == 2 and standin.state.apify_runs["run1"]["query"]["maxItems"] == "2"


def test_apify_spider_without_a_token_stops_before_any_request(standin, crawl):
    r = crawl.run("apify_actor", ACTOR, args=apify_args(standin))
    assert r.summary["finish_reason"] == "adapter_refused" and r.summary["parsed"] == 0
    assert standin.paths() == [] and crawl.rows() == []


def test_apify_spider_a_failed_run_ends_adapter_failed(standin, crawl):
    r = crawl.run("apify_actor", "bad/failing", args=apify_args(standin), env={"APIFY_TOKEN": APIFY_TOKEN})
    assert r.summary["finish_reason"] == "adapter_failed" and crawl.rows() == []


def test_firecrawl_spider_stores_one_mention_for_the_page(standin, crawl):
    r = crawl.run("firecrawl_scrape", "https://example.com/post/1", args=[f"api_base={standin.base}/firecrawl"], env={"FIRECRAWL_API_KEY": FIRECRAWL_KEY})
    assert r.code == 0, r.log
    (row,) = crawl.rows()
    assert row["url"] == "https://example.com/post/1" and row["source"] == "example.com" and row["spider"] == "firecrawl_scrape"
    assert row["title"] == "Our Blogs | Python.org" and r.summary["stored"] == 1


def test_firecrawl_spider_a_spent_plan_ends_adapter_refused(standin, crawl):
    r = crawl.run("firecrawl_scrape", "https://example.com/post/1", args=[f"api_base={standin.base}/firecrawl"], env={"FIRECRAWL_API_KEY": "fc-spent"})
    assert r.summary["finish_reason"] == "adapter_refused" and crawl.rows() == []


def test_firecrawl_spider_refuses_an_address_that_is_not_a_web_address(crawl):
    r = crawl.run("firecrawl_scrape", "ftp://example.com/a", env={"FIRECRAWL_API_KEY": FIRECRAWL_KEY})
    assert r.code != 0 and "not a web address" in r.log
