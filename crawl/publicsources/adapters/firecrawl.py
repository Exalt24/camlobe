# LIFESPAN: permanent
"""Reads one page through Firecrawl's v2 scrape endpoint and maps the markdown and metadata to one mention.

Plain HTTP with an Authorization header, not the SDK: one endpoint, and the answer shape is checked here instead of trusted.
A plan has a number of credits (one per scrape), so a 402 is a refusal and is never retried.
"""
import time
from urllib.parse import urlsplit

import httpx

from . import AdapterFailed, AdapterRefused, dig, first_value

API_BASE = "https://api.firecrawl.dev"


class FirecrawlAdapter:
    name = "firecrawl"

    def __init__(self, api_key, api_url=API_BASE, timeout=90, retries=2, retry_after_max=30, client=None):
        if not api_key:
            raise AdapterRefused("no Firecrawl key: set FIRECRAWL_API_KEY")
        self.api_url = api_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self.retries = retries
        self.retry_after_max = retry_after_max
        self.usage = {}

    def pause(self, resp):
        """How long a 429 or 5xx asks us to hold: Retry-After in seconds, capped, else one second."""
        header = resp.headers.get("Retry-After", "")
        try:
            seconds = min(float(header), self.retry_after_max)
        except ValueError:
            seconds = 1.0
        time.sleep(max(seconds, 0))

    def post_scrape(self, body):
        resp = None
        for attempt in range(self.retries + 1):
            try:
                resp = self.client.post(f"{self.api_url}/v2/scrape", json=body, headers=self.headers)
            except httpx.HTTPError as exc:
                if attempt == self.retries:
                    raise AdapterFailed(f"Firecrawl not reachable: {exc}") from exc
                time.sleep(1)
                continue
            if resp.status_code in (401, 402, 403):
                raise AdapterRefused(f"Firecrawl answered {resp.status_code}: {resp.text[:200]}")
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self.retries:
                    raise AdapterFailed(f"Firecrawl answered {resp.status_code} after {attempt + 1} tries")
                self.usage["retries"] = self.usage.get("retries", 0) + 1
                self.pause(resp)
                continue
            break
        if resp.status_code != 200:
            raise AdapterFailed(f"Firecrawl answered {resp.status_code}: {resp.text[:200]}")
        return resp

    def fetch(self, url):
        """Yields one mapped dict for the page."""
        resp = self.post_scrape({"url": url, "formats": ["markdown"], "onlyMainContent": True})
        try:
            payload = resp.json()
        except ValueError as exc:
            raise AdapterFailed("Firecrawl answer is not JSON") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        if not payload.get("success") or not isinstance(data, dict) or not data.get("markdown"):
            raise AdapterFailed(f"Firecrawl answer has no markdown: {str(payload)[:200]}")
        page_status = dig(data, "metadata.statusCode")
        self.usage.update({"url": url, "page_status": page_status, "credits_used": dig(data, "metadata.creditsUsed")})
        if isinstance(page_status, int) and page_status >= 400:
            raise AdapterFailed(f"the page itself answered {page_status}")
        source_url = first_value(data, ["metadata.sourceURL", "metadata.url"]) or url
        yield {
            "url": source_url, "guid": None,
            "title": first_value(data, ["metadata.title", "metadata.ogTitle"]),
            "body": data["markdown"],
            "author": first_value(data, ["metadata.author"]),
            "published": first_value(data, ["metadata.publishedTime", "metadata.modifiedTime"]),
            "rating": None, "host": urlsplit(source_url).netloc.lower(),
        }
