import os

BOT_NAME = "publicsources"
SPIDER_MODULES = ["publicsources.spiders"]
NEWSPIDER_MODULE = "publicsources.spiders"

# A descriptive agent that says who is reading and where to ask.
USER_AGENT = "camlobe-publicsources/1.0 (+https://github.com/Exalt24/camlobe; public pages only, robots.txt obeyed)"

# Polite by default: robots.txt is read before anything else, one request at a time
# per site, a fixed delay with jitter, and AutoThrottle slows down when a site answers slowly.
ROBOTSTXT_OBEY = True
DOWNLOAD_DELAY = 2.0
DOWNLOAD_DELAY_JITTER = 0.5  # plus or minus 50 percent
CONCURRENT_REQUESTS = 4
CONCURRENT_REQUESTS_PER_DOMAIN = 1
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.0
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0

DOWNLOAD_TIMEOUT = 30
RETRY_ENABLED = True
RETRY_TIMES = 3
RETRY_HTTP_CODES = [408, 429, 500, 502, 503, 504, 522, 524]
RETRY_AFTER_MAX = 120  # most seconds a Retry-After may hold a site's requests

DOWNLOADER_MIDDLEWARES = {
    # sees a response before the retry middleware (550) does, so the wait comes first
    "publicsources.middlewares.RetryAfterMiddleware": 560,
}
ITEM_PIPELINES = {
    "publicsources.pipelines.CleanPipeline": 100,
    "publicsources.pipelines.TagPipeline": 200,
    "publicsources.pipelines.DedupePipeline": 300,
    "publicsources.pipelines.StorePipeline": 400,
    "publicsources.pipelines.ExportPipeline": 500,
}
EXTENSIONS = {
    "publicsources.extensions.RunSummary": 500,
    "scrapy.extensions.telnet.TelnetConsole": None,
}

CRAWL_DATA_DIR = os.environ.get("CRAWL_DATA_DIR", "data")
# sqlite:///path for a file, or postgresql://user:password@host:port/db
CRAWL_DATABASE_URL = os.environ.get("CRAWL_DATABASE_URL", "")
CRAWL_MAX_PAGES = 50
CRAWL_TAGS_FILE = os.path.join(os.path.dirname(__file__), "tags.json")

FEED_EXPORT_ENCODING = "utf-8"
LOG_LEVEL = "INFO"
