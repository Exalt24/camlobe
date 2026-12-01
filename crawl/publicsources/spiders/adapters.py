# LIFESPAN: permanent
"""Spiders that ask a hosted service to read the page: `apify_actor` and `firecrawl_scrape`.

Neither sends a request through Scrapy's downloader. The adapter runs in a thread, its records become Mention items, and from
there the clean, tag, dedupe, store and export stages are the ones every other spider uses.
"""
import json
import os
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import scrapy
from scrapy.exceptions import CloseSpider
from scrapy.utils.defer import maybe_deferred_to_future
from twisted.internet.threads import deferToThread

from ..adapters import AdapterFailed, AdapterRefused
from ..adapters.apify import ApifyAdapter
from ..adapters.firecrawl import API_BASE as FIRECRAWL_BASE, FirecrawlAdapter
from ..items import Mention


class AdapterSpider(scrapy.Spider):
    """Shared start: build the adapter, run it in a thread, turn each record into a Mention, count the outcome."""

    kind = "page"
    custom_settings = {"ROBOTSTXT_OBEY": False}  # the service reads the page, not this crawler (see the notes page for what each service does about robots.txt)

    def __init__(self, url=None, max_items=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not url:
            raise ValueError(f"{self.name} needs -a url=<address or actor id>")
        self.source_url = url
        self.max_items = int(max_items) if max_items else None
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6]
        self.blocked = False

    def make_adapter(self):
        raise NotImplementedError

    async def start(self):
        try:
            adapter = self.make_adapter()
            records = await maybe_deferred_to_future(deferToThread(lambda: list(adapter.fetch(self.source_url))))
        except AdapterRefused as exc:
            self.logger.error("%s refused: %s", self.name, exc)
            self.crawler.stats.inc_value("crawl/adapter_refused")
            raise CloseSpider("adapter_refused")
        except AdapterFailed as exc:
            self.logger.error("%s failed: %s", self.name, exc)
            self.crawler.stats.inc_value("crawl/adapter_failed")
            raise CloseSpider("adapter_failed")
        for key, value in adapter.usage.items():
            self.crawler.stats.set_value(f"crawl/adapter/{key}", value)
        for record in records:
            url = record.get("url")
            host = urlsplit(url).netloc.lower() if url else ""
            yield Mention(
                source=host or f"{self.name}:{self.source_url}", spider=self.name, kind=self.kind, url=url,
                guid=record.get("guid") and str(record["guid"]), title=record.get("title"), body=record.get("body"),
                author=record.get("author"), rating=record.get("rating"), published=record.get("published"),
            )


class ApifyActorSpider(AdapterSpider):
    """One public Apify actor, `-a url=<owner/actor>` (for example apify/website-content-crawler).

    -a run_input='{"startUrls": [...]}' is the actor's own input as JSON, -a max_items= caps the dataset items read,
    -a mapping='{"title": ["myTitleKey"]}' overrides which item keys fill a mention field. The token is APIFY_TOKEN.
    Tests point it at a local stand-in with -a api_base=.
    """

    name = "apify_actor"

    def __init__(self, url=None, run_input=None, mapping=None, api_base=None, max_charge_usd="0.50", timeout_secs=300, *args, **kwargs):
        super().__init__(url=url, *args, **kwargs)
        self.run_input = json.loads(run_input) if run_input else {}
        self.mapping = json.loads(mapping) if mapping else None
        self.api_base = api_base
        self.max_charge_usd = max_charge_usd
        self.timeout_secs = int(timeout_secs)

    def make_adapter(self):
        return ApifyAdapter(
            os.environ.get("APIFY_TOKEN"), api_url=self.api_base, run_input=self.run_input, mapping=self.mapping,
            max_items=self.max_items or 20, max_total_charge_usd=self.max_charge_usd, timeout_secs=self.timeout_secs,
        )


class FirecrawlScrapeSpider(AdapterSpider):
    """One page through Firecrawl, `-a url=<page address>`. The key is FIRECRAWL_API_KEY. Tests use -a api_base=."""

    name = "firecrawl_scrape"

    def __init__(self, url=None, api_base=FIRECRAWL_BASE, *args, **kwargs):
        super().__init__(url=url, *args, **kwargs)
        if urlsplit(url or "").scheme not in ("http", "https"):
            raise ValueError(f"{url!r} is not a web address")
        self.api_base = api_base

    def make_adapter(self):
        return FirecrawlAdapter(os.environ.get("FIRECRAWL_API_KEY"), api_url=self.api_base)
