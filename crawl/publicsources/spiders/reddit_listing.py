import base64
import json
import os
import re
from urllib.parse import urlencode

from scrapy.exceptions import CloseSpider

from ..items import Mention
from .base import SourceSpider

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_BASE = "https://oauth.reddit.com"


class RedditListingSpider(SourceSpider):
    """New posts of one subreddit through Reddit's official Data API (OAuth, an app you register), never by scraping pages.

    It needs REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET and a REDDIT_USER_AGENT in Reddit's format
    (`platform:app id:version (by /u/name)`), and without them it stops before the first request.
    Reddit's Data API terms and approval apply to the use you make of it. Pagination follows the `after` cursor.
    -a url=<subreddit name or the listing address>. Tests and demos point it at a local stand-in with -a api_base= and -a token_url=.
    """

    name = "reddit_listing"
    kind = "reddit"
    # This is an API, not a crawl: what applies is Reddit's API terms and the rate limit headers, not robots.txt for pages.
    custom_settings = {"ROBOTSTXT_OBEY": False}

    def __init__(self, url=None, api_base=API_BASE, token_url=TOKEN_URL, *args, **kwargs):
        if url and "/" in url:  # a listing address was given: take the subreddit out of it
            url = url.rstrip("/").split("/r/")[-1].split("/")[0]
        super().__init__(url=url, *args, **kwargs)
        if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", url):
            raise ValueError(f"{url!r} is not a subreddit name")
        self.subreddit = url
        self.source = "reddit.com"
        self.api_base = api_base.rstrip("/")
        self.token_url = token_url
        self.token = None

    async def start(self):
        client_id = os.environ.get("REDDIT_CLIENT_ID")
        secret = os.environ.get("REDDIT_CLIENT_SECRET")
        agent = os.environ.get("REDDIT_USER_AGENT")
        if not (client_id and secret and agent and "(by /u/" in agent):
            self.logger.error("REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET and a REDDIT_USER_AGENT like 'linux:my-app:1.0 (by /u/name)' are required")
            self.crawler.stats.inc_value("crawl/missing_credentials")
            raise CloseSpider("missing_credentials")
        self.agent = agent
        basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
        import scrapy

        yield scrapy.Request(
            self.token_url, method="POST", body=urlencode({"grant_type": "client_credentials"}),
            headers={"Authorization": f"Basic {basic}", "User-Agent": agent, "Content-Type": "application/x-www-form-urlencoded"},
            callback=self.after_token, errback=self.on_error, dont_filter=True,
        )

    def listing(self, after=None):
        query = {"limit": 100, "raw_json": 1}
        if after:
            query["after"] = after
        return self.request(
            f"{self.api_base}/r/{self.subreddit}/new?{urlencode(query)}", self.parse_listing,
            headers={"Authorization": f"bearer {self.token}", "User-Agent": self.agent},
        )

    def after_token(self, response):
        self.token = json.loads(response.text).get("access_token")
        if not self.token:
            self.crawler.stats.inc_value("crawl/token_refused")
            raise CloseSpider("token_refused")
        yield self.listing()

    def parse_listing(self, response):
        self.pages_seen += 1
        try:
            data = json.loads(response.text)["data"]
            children = data["children"]
        except (ValueError, KeyError, TypeError):
            self.crawler.stats.inc_value("crawl/layout_suspect")
            self.logger.error("%s is not a Reddit listing", response.url)
            return
        for child in children:
            post = child.get("data", {})
            permalink = post.get("permalink")
            yield Mention(
                source=self.source, spider=self.name, kind=self.kind,
                url=f"https://www.reddit.com{permalink}" if permalink else None,
                guid=post.get("name"),
                title=post.get("title"), body=post.get("selftext"), author=post.get("author"),
                published=post.get("created_utc"),
            )
        after = data.get("after")
        if after and self.may_follow():
            yield self.listing(after)
