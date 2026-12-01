# LIFESPAN: permanent
import csv
import json
import random

import pytest
from scrapy.exceptions import DropItem
from scrapy.statscollectors import MemoryStatsCollector

from publicsources import text
from publicsources.items import Mention
from publicsources.pipelines import (
    CleanPipeline, DedupePipeline, ExportPipeline, StorePipeline, TagPipeline,
)
from publicsources.settings import CRAWL_TAGS_FILE
from publicsources.store import SqliteStore


class Stats(MemoryStatsCollector):
    def __init__(self):
        self._stats = {}


def mention(**kw):
    base = dict(source="example.com", spider="news_rss", kind="news", url="https://example.com/a", title="A title",
                body="A body long enough to be hashed for the content check, well over forty characters.",
                author="Rae", published="Fri, 27 Nov 2026 08:00:00 GMT")
    base.update(kw)
    return Mention(**base)


def chain(tmp_path, stats=None):
    stats = stats or Stats()
    store_path = str(tmp_path / "m.sqlite3")
    return (
        stats,
        CleanPipeline(stats),
        TagPipeline(CRAWL_TAGS_FILE),
        DedupePipeline(stats, SqliteStore(store_path)),
        StorePipeline(stats, SqliteStore(store_path)),
        ExportPipeline(str(tmp_path / "out")),
    )


def push(pipes, item):
    """Run one item through every stage. True when it reached the end, False when a stage dropped it."""
    try:
        for p in pipes:
            item = p.process_item(item, None)
    except DropItem:
        return False
    return True


def test_clean_rejects_a_mention_with_no_title_and_counts_the_reason():
    stats = Stats()
    with pytest.raises(DropItem):
        CleanPipeline(stats).process_item(mention(title="  <b> </b> "))
    assert stats.get_value("crawl/rejected/missing_title") == 1


def test_clean_rejects_a_mention_with_no_address_and_no_guid_but_keeps_one_with_a_guid():
    stats = Stats()
    clean = CleanPipeline(stats)
    with pytest.raises(DropItem):
        clean.process_item(mention(url=None))
    kept = clean.process_item(mention(url=None, guid="t3_abc"))
    assert kept["url"] == "urn:guid:t3_abc"
    assert stats.get_value("crawl/rejected/missing_url") == 1


def test_clean_normalises_text_date_rating_and_counts_an_unreadable_date():
    stats = Stats()
    clean = CleanPipeline(stats)
    out = clean.process_item(mention(title="<h1>Hi&nbsp;there</h1>", published="2026-11-30T09:00:00+08:00", rating="4"))
    assert (out["title"], out["published"], out["rating"]) == ("Hi there", "2026-11-30T01:00:00Z", 4.0)
    out = clean.process_item(mention(published="last tuesday", rating="five"))
    assert out["published"] is None and out["rating"] is None
    assert stats.get_value("crawl/unreadable_date") == 1


def test_tag_uses_whole_words_only(tmp_path):
    tag = TagPipeline(CRAWL_TAGS_FILE)
    a = tag.process_item(mention(title="The site is down", body="downtown office"))
    b = tag.process_item(mention(title="Downtown", body="nothing else"))
    c = tag.process_item(mention(title="A breakdown", body="the countdown"))
    assert "reliability" in a["tags"]
    assert "reliability" not in b["tags"]  # a word that only starts with a tag word
    assert "reliability" not in c["tags"]  # a word that only ends with one


def test_tag_adds_kind_topic_and_rating_tags():
    tag = TagPipeline(CRAWL_TAGS_FILE)
    out = tag.process_item(mention(kind="review", rating=1.0, title="Awful support", body="I want a refund"))
    assert out["tags"] == sorted(["kind:review", "rating:low", "complaint", "support", "pricing"])


def test_a_repeat_inside_a_run_and_across_runs_is_dropped_and_stored_once(tmp_path):
    stats, *pipes = chain(tmp_path)
    assert push(pipes, mention())
    assert not push(pipes, mention(url="https://EXAMPLE.com/a/?utm_medium=x#c"))
    assert stats.get_value("crawl/duplicate_run") == 1
    # a second run: new pipeline objects (a fresh process) over the same database
    stats2, *pipes2 = chain(tmp_path)
    assert not push(pipes2, mention())
    assert stats2.get_value("crawl/duplicate_stored") == 1
    rows = [json.loads(line) for line in open(tmp_path / "out" / "mentions.jsonl", encoding="utf-8")]
    assert len(rows) == 1


def test_the_same_text_under_another_address_is_dropped_but_a_short_body_is_not_hashed(tmp_path):
    stats, *pipes = chain(tmp_path)
    assert push(pipes, mention())
    assert not push(pipes, mention(url="https://example.com/b"))
    assert stats.get_value("crawl/duplicate_content") == 1
    assert push(pipes, mention(url="https://example.com/c", title="Short one", body="ok"))
    assert push(pipes, mention(url="https://example.com/d", title="Short one", body="ok"))
    assert stats.get_value("crawl/stored") == 3


def test_export_writes_json_lines_and_csv_with_one_header_across_runs(tmp_path):
    _, *pipes = chain(tmp_path)
    push(pipes, mention(title="First one", url="https://example.com/1", body="x" * 50 + " one"))
    for p in pipes:
        getattr(p, "close_spider", lambda s=None: None)()
    _, *pipes = chain(tmp_path)
    push(pipes, mention(title="Second", url="https://example.com/2", body="y" * 50 + " two"))
    for p in pipes:
        getattr(p, "close_spider", lambda s=None: None)()
    lines = open(tmp_path / "out" / "mentions.csv", encoding="utf-8", newline="").read().splitlines()
    assert lines[0].startswith("key,source,spider,kind,url,title")
    assert sum(1 for line in lines if line.startswith("key,")) == 1
    rows = list(csv.DictReader(lines))
    assert [r["title"] for r in rows] == ["First one", "Second"]
    assert rows[0]["tags"] == "kind:news"


def test_store_counts_a_row_another_process_stored_between_dedupe_and_insert(tmp_path):
    stats = Stats()
    path = str(tmp_path / "m.sqlite3")
    other = StorePipeline(Stats(), SqliteStore(path))
    mine = StorePipeline(stats, SqliteStore(path))
    clean, dedupe = CleanPipeline(stats), DedupePipeline(stats, SqliteStore(path))
    item = dedupe.process_item(TagPipeline(CRAWL_TAGS_FILE).process_item(clean.process_item(mention())))
    other.process_item(dict(item))  # the other run wins the race
    with pytest.raises(DropItem):
        mine.process_item(item)
    assert stats.get_value("crawl/duplicate_stored") == 1


# A world of posts seen over several runs, each emission written in a different spelling: tracking
# parameters, fragments, trailing slashes, host case; some posts are cross-posts (same words, another
# address), some have a short body (never merged by words), and every run may repeat posts of earlier runs.
# Rules: a post is stored exactly once; a cross-post is never stored beside its original; two different
# short posts are never merged; a rerun of a whole run stores nothing; the exports hold each key once.
def build_world(rng):
    posts = []
    for i in range(rng.randint(5, 14)):
        long = rng.random() < 0.7
        posts.append({
            "id": i,
            "url": f"https://site{rng.randint(1, 2)}.example/p/{i}",
            "title": f"Title {i}",
            "body": (f"Body of post number {i} with enough words to pass the forty character floor." if long else f"short {i}"),
            "author": f"author{i}",
            "cross_of": None,
        })
    for j in range(rng.randint(0, 3)):
        original = rng.choice([p for p in posts if len(p["body"]) > 60] or posts[:1])
        if len(original["body"]) > 60:
            posts.append({**original, "id": 100 + j, "url": original["url"] + f"-copy{j}", "cross_of": original["id"] if original["cross_of"] is None else original["cross_of"]})
    return posts


def spelling(url, rng):
    scheme, rest = url.split("://")
    host, _, path = rest.partition("/")
    host = host.upper() if rng.random() < 0.5 else host
    out = f"{scheme}://{host}/{path}"
    if rng.random() < 0.5:
        out += "?utm_source=feed"
    if rng.random() < 0.5:
        out += "#comments"
    return out


def group_of(post):
    return post["cross_of"] if post["cross_of"] is not None else post["id"]


@pytest.mark.parametrize("seed", range(25))
def test_pipeline_world_stores_one_row_per_text_group_over_many_runs(tmp_path, seed):
    rng = random.Random(seed)
    posts = build_world(rng)
    by_group = {}
    for p in posts:
        by_group.setdefault(group_of(p), []).append(p)
    emitted_groups = set()
    for _run in range(rng.randint(2, 4)):
        stats, *pipes = chain(tmp_path)
        emissions = [p for p in posts if rng.random() < 0.8] + [rng.choice(posts) for _ in range(3)]
        rng.shuffle(emissions)
        for p in emissions:
            emitted_groups.add(group_of(p))
            push(pipes, mention(url=spelling(p["url"], rng), title=p["title"], body=p["body"], author=p["author"],
                                source=text.canonical_url(p["url"]).split("/")[2]))
        for pipe in pipes:
            getattr(pipe, "close_spider", lambda s=None: None)()
    store = SqliteStore(str(tmp_path / "m.sqlite3"))
    rows = store.conn.execute("SELECT key, url FROM mentions").fetchall()
    # exactly one row for every post group that was ever emitted, none for a group never emitted
    assert len(rows) == len(emitted_groups)
    group_urls = {g: {text.canonical_url(p["url"]) for p in members} for g, members in by_group.items()}
    stored_groups = []
    for _key, url in rows:
        owners = [g for g, urls in group_urls.items() if url in urls]
        assert len(owners) == 1, f"{url} belongs to no post group or to two"
        stored_groups.append(owners[0])
    assert sorted(stored_groups) == sorted(emitted_groups)
    exported = [json.loads(line)["key"] for line in open(tmp_path / "out" / "mentions.jsonl", encoding="utf-8")]
    assert sorted(exported) == sorted(k for k, _ in rows)
    # a rerun of every post stores nothing
    stats, *pipes = chain(tmp_path)
    for p in (p for p in posts if group_of(p) in emitted_groups):
        push(pipes, mention(url=spelling(p["url"], rng), title=p["title"], body=p["body"], author=p["author"],
                            source=text.canonical_url(p["url"]).split("/")[2]))
    assert (stats.get_value("crawl/stored") or 0) == 0
    assert SqliteStore(str(tmp_path / "m.sqlite3")).count() == len(rows)


def test_store_keeps_video_and_llm_details_apart_from_the_row_and_the_export_keeps_them_in_the_json_lines(tmp_path):
    stats, clean, tag, dedupe, store, export = chain(tmp_path)
    item = mention(video={"title": "A video", "captions": "words"}, llm={"summary": "s", "tags": ["a"], "sentiment": "neutral"})
    assert push((clean, tag, dedupe, store, export), item)
    check = SqliteStore(str(tmp_path / "m.sqlite3"))
    key = item["key"]
    assert check.enrichments(key) == {"video": {"title": "A video", "captions": "words"}, "llm": {"summary": "s", "tags": ["a"], "sentiment": "neutral"}}
    check.insert_enrichment(key, "llm", {"summary": "a later answer does not replace the first"})
    assert check.enrichments(key)["llm"]["summary"] == "s"
    export.close_spider()
    line = json.loads((tmp_path / "out" / "mentions.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert line["video"]["title"] == "A video" and line["llm"]["sentiment"] == "neutral"
    header = (tmp_path / "out" / "mentions.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "video" not in header and "llm" not in header


def test_a_mention_without_details_writes_no_enrichment_row_and_no_extra_json_keys(tmp_path):
    stats, clean, tag, dedupe, store, export = chain(tmp_path)
    item = mention()
    assert push((clean, tag, dedupe, store, export), item)
    assert SqliteStore(str(tmp_path / "m.sqlite3")).enrichments(item["key"]) == {}
    export.close_spider()
    assert "video" not in (tmp_path / "out" / "mentions.jsonl").read_text(encoding="utf-8")
