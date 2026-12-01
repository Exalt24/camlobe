"""Writes one small JSON file per run. The health check reads these and nothing else."""
import json
import os
from datetime import datetime, timezone

from scrapy import signals


class RunSummary:
    def __init__(self, crawler, runs_dir):
        self.crawler = crawler
        self.runs_dir = runs_dir
        self.started = datetime.now(timezone.utc)

    @classmethod
    def from_crawler(cls, crawler):
        data_dir = crawler.settings.get("CRAWL_DATA_DIR")
        ext = cls(crawler, os.path.join(data_dir, "runs"))
        crawler.signals.connect(ext.spider_closed, signal=signals.spider_closed)
        return ext

    def spider_closed(self, spider, reason):
        stats = self.crawler.stats.get_stats()
        rejected = {k.split("/", 2)[2]: v for k, v in stats.items() if k.startswith("crawl/rejected/")}
        finished = datetime.now(timezone.utc)
        summary = {
            "spider": spider.name,
            "url": getattr(spider, "source_url", ""),
            "run_id": getattr(spider, "run_id", ""),
            "finish_reason": reason,
            "started": self.started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seconds": round((finished - self.started).total_seconds(), 2),
            "pages": stats.get("response_received_count", 0),
            "parsed": stats.get("crawl/parsed", 0),
            "stored": stats.get("crawl/stored", 0),
            "duplicates": {
                "in_run": stats.get("crawl/duplicate_run", 0),
                "already_stored": stats.get("crawl/duplicate_stored", 0),
                "same_text": stats.get("crawl/duplicate_content", 0),
            },
            "rejected": stats.get("crawl/rejected", 0),
            "rejected_reasons": rejected,
            "layout_suspect_pages": stats.get("crawl/layout_suspect", 0),
            "layout_fallback_pages": stats.get("crawl/layout_fallback", 0),
            "retries": stats.get("retry/count", 0),
            "retry_after_waits": stats.get("crawl/retry_after_waits", 0),
            "robots_forbidden": stats.get("robotstxt/forbidden", 0),
            "http_errors": stats.get("httperror/response_ignored_count", 0),
            "topics_unavailable": stats.get("crawl/topic_unavailable", 0),
            "blocked": bool(getattr(spider, "blocked", False)),
            "log_errors": stats.get("log_count/ERROR", 0),
        }
        os.makedirs(self.runs_dir, exist_ok=True)
        name = f"{spider.name}-{finished.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}.json"
        with open(os.path.join(self.runs_dir, name), "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
