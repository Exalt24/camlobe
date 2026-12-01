# LIFESPAN: permanent
"""Clean, tag, dedupe, then store and export. Each stage is its own class so a test can run it alone."""
import csv
import json
import os
import re
from datetime import datetime, timezone

from scrapy.exceptions import DropItem

from . import text
from .store import open_store

EXPORT_FIELDS = (
    "key", "source", "spider", "kind", "url", "title", "body", "author",
    "rating", "published", "fetched_at", "tags", "run_id",
)


class CleanPipeline:
    """Plain text, one canonical address, an ISO date in UTC. An item with no title or no address is rejected with a counted reason."""

    def __init__(self, stats, crawler=None):
        self.stats = stats
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.stats, crawler)

    def reject(self, reason):
        self.stats.inc_value(f"crawl/rejected/{reason}")
        self.stats.inc_value("crawl/rejected")
        raise DropItem(reason)

    def process_item(self, item, spider=None):
        self.stats.inc_value("crawl/parsed")
        item["title"] = text.clean_text(item.get("title"))
        item["body"] = text.clean_text(item.get("body"))
        item["author"] = text.clean_text(item.get("author"))
        if not item["title"]:
            self.reject("missing_title")
        url = text.canonical_url(item.get("url"))
        guid = text.clean_text(item.get("guid"))
        if not url and not guid:
            self.reject("missing_url")
        item["url"] = url or f"urn:guid:{guid}"
        published = text.parse_date(item.get("published"))
        if item.get("published") not in (None, "") and published is None:
            self.stats.inc_value("crawl/unreadable_date")
        elif published is None:
            self.stats.inc_value("crawl/no_date")
        item["published"] = text.iso(published)
        rating = item.get("rating")
        try:
            item["rating"] = float(rating) if rating not in (None, "") else None
        except (TypeError, ValueError):
            item["rating"] = None
        spider = spider or getattr(self.crawler, "spider", None)  # Scrapy 2.20 no longer passes the spider to process_item
        item["run_id"] = getattr(spider, "run_id", "") or ""
        item["fetched_at"] = item.get("fetched_at") or text.iso(datetime.now(timezone.utc))
        return item


class TagPipeline:
    """Topic tags from a word list (whole words, any case), a kind tag and a rating tag."""

    def __init__(self, tags_file):
        with open(tags_file, encoding="utf-8") as fh:
            words = json.load(fh)
        self.patterns = {
            tag: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in sorted(ws, key=len, reverse=True)) + r")\b", re.I)
            for tag, ws in words.items()
        }

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get("CRAWL_TAGS_FILE"))

    def process_item(self, item, spider=None):
        haystack = f"{item.get('title', '')}\n{item.get('body', '')}"
        tags = {tag for tag, pattern in self.patterns.items() if pattern.search(haystack)}
        if item.get("kind"):
            tags.add(f"kind:{item['kind']}")
        rating = item.get("rating")
        if rating is not None:
            if rating <= 2:
                tags.add("rating:low")
            elif rating >= 4:
                tags.add("rating:high")
        item["tags"] = sorted(tags)
        return item


class DedupePipeline:
    """The same mention is dropped whether it repeats inside a run, comes back on a later run, or is the same text under another address."""

    def __init__(self, stats, store):
        self.stats = stats
        self.store = store
        self.seen_keys = set()
        self.seen_content = set()

    @classmethod
    def from_crawler(cls, crawler):
        s = crawler.settings
        return cls(crawler.stats, open_store(s.get("CRAWL_DATABASE_URL"), s.get("CRAWL_DATA_DIR")))

    def close_spider(self, spider=None):
        self.store.close()

    def process_item(self, item, spider=None):
        item["key"] = text.stable_key(item["source"], item["url"])
        item["content_hash"] = text.content_hash(item.get("author"), item.get("title"), item.get("body"))
        if item["key"] in self.seen_keys:
            self.stats.inc_value("crawl/duplicate_run")
            raise DropItem("duplicate in this run")
        if self.store.has_key(item["key"]):
            self.stats.inc_value("crawl/duplicate_stored")
            raise DropItem("already stored")
        chash = item["content_hash"]
        if chash and (chash in self.seen_content or self.store.has_content(chash)):
            self.stats.inc_value("crawl/duplicate_content")
            raise DropItem("same text under another address")
        self.seen_keys.add(item["key"])
        if chash:
            self.seen_content.add(chash)
        return item


class StorePipeline:
    """Writes to Postgres (or SQLite). The key is the primary key, so a race between two runs still stores one row."""

    def __init__(self, stats, store):
        self.stats = stats
        self.store = store

    @classmethod
    def from_crawler(cls, crawler):
        s = crawler.settings
        return cls(crawler.stats, open_store(s.get("CRAWL_DATABASE_URL"), s.get("CRAWL_DATA_DIR")))

    def close_spider(self, spider=None):
        self.store.close()

    def process_item(self, item, spider=None):
        if not self.store.insert(dict(item)):
            self.stats.inc_value("crawl/duplicate_stored")
            raise DropItem("already stored")
        self.stats.inc_value("crawl/stored")
        for kind in ("video", "llm"):
            if item.get(kind):
                self.store.insert_enrichment(item["key"], kind, item[kind])
        return item


class ExportPipeline:
    """Appends each new mention to mentions.jsonl and mentions.csv, flushed per item so a killed run loses nothing."""

    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.json_path = os.path.join(data_dir, "mentions.jsonl")
        self.csv_path = os.path.join(data_dir, "mentions.csv")
        self.json_file = open(self.json_path, "a", encoding="utf-8")
        new_csv = not os.path.exists(self.csv_path) or os.path.getsize(self.csv_path) == 0
        self.csv_file = open(self.csv_path, "a", encoding="utf-8", newline="")
        self.writer = csv.DictWriter(self.csv_file, fieldnames=EXPORT_FIELDS)
        if new_csv:
            self.writer.writeheader()

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get("CRAWL_DATA_DIR"))

    def close_spider(self, spider=None):
        self.json_file.close()
        self.csv_file.close()

    def process_item(self, item, spider=None):
        row = {f: item.get(f) for f in EXPORT_FIELDS}
        extra = {k: item[k] for k in ("video", "llm") if item.get(k)}  # only in the JSON lines: the CSV keeps its columns
        self.json_file.write(json.dumps({**row, **extra}, ensure_ascii=False) + "\n")
        self.json_file.flush()
        self.writer.writerow({**row, "tags": "|".join(row["tags"] or [])})
        self.csv_file.flush()
        return item
