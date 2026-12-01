import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import scrapy
from scrapy.exceptions import CloseSpider, IgnoreRequest
from scrapy.spidermiddlewares.httperror import HttpError

BLOCK_STATUSES = (401, 403, 451)


class SourceSpider(scrapy.Spider):
    """Shared start, paging and failure handling. A block ends the run: nothing is done to get past it."""

    kind = "source"
    allowed_hosts_only = True

    def __init__(self, url=None, max_pages=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not url:
            raise ValueError(f"{self.name} needs -a url=<address>")
        self.source_url = url
        self.source = urlsplit(url).netloc.lower()
        self.max_pages = int(max_pages) if max_pages else None
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:6]
        self.pages_seen = 0
        self.blocked = False

    def page_limit(self):
        return self.max_pages or self.settings.getint("CRAWL_MAX_PAGES", 50)

    def may_follow(self):
        return self.pages_seen < self.page_limit()

    def request(self, url, callback, **kwargs):
        kwargs.setdefault("errback", self.on_error)
        return scrapy.Request(url, callback=callback, **kwargs)

    def on_error(self, failure):
        """A failed request (after its retries) is counted and the run goes on. A block closes the run."""
        if failure.check(HttpError):
            status = failure.value.response.status
            if status in BLOCK_STATUSES:
                self.blocked = True
                self.logger.error("blocked with HTTP %s on %s, stopping the run", status, failure.value.response.url)
                raise CloseSpider("blocked")
        if failure.check(IgnoreRequest):
            self.logger.info("not fetched (robots.txt or a filter): %s", failure.request.url)
            return
        self.crawler.stats.inc_value("crawl/request_failed")
        self.logger.warning("request failed: %s", failure.getErrorMessage())

    def pick_layout(self, response, layouts, row_key="row"):
        """The first layout whose row selector matches the page. A later layout is a fallback and counted. None is a suspected layout change."""
        for index, layout in enumerate(layouts):
            rows = response.css(layout[row_key])
            if rows:
                if index:
                    self.crawler.stats.inc_value("crawl/layout_fallback")
                    self.logger.warning("%s matched layout %s, not the first one", response.url, index)
                return layout, rows
        self.crawler.stats.inc_value("crawl/layout_suspect")
        self.logger.error("no known layout matched %s (HTTP %s, %s bytes): the site may have changed", response.url, response.status, len(response.body))
        return None, []
