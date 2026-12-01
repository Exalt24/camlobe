# LIFESPAN: permanent
"""Runs one public Apify actor through the Apify API v2 client and maps its dataset items to mentions.

Free plan first: the plan's monthly credit is the budget, `max_items`, `timeout_secs` and `max_total_charge_usd` cap one run,
and an actor that is not free to run (a rented one) or a spent credit is reported as a refusal, never retried.
"""
from datetime import timedelta
from decimal import Decimal

from . import AdapterFailed, AdapterRefused, first_value

# Dataset items differ per actor. Each mention field lists the item keys to try, first hit wins (a dotted path reaches into a nested dict).
DEFAULT_MAPPING = {
    "url": ["url", "loadedUrl", "link", "postUrl", "metadata.canonicalUrl"],
    "guid": ["id", "postId", "guid"],
    "title": ["title", "metadata.title", "headline", "name"],
    "body": ["text", "markdown", "description", "body", "content", "selftext"],
    "author": ["author", "username", "authorName", "user"],
    "published": ["publishedAt", "datePublished", "date", "createdAt", "metadata.datePublished", "timestamp"],
    "rating": ["rating", "stars"],
}


def map_item(item, mapping=None):
    """One dataset item to the fields of a Mention. Missing fields stay None; the clean stage rejects an item with no title and counts it."""
    mapping = mapping or DEFAULT_MAPPING
    mapped = {field: first_value(item, paths) for field, paths in mapping.items()}
    if isinstance(mapped.get("author"), dict):  # an author object such as {"name": "x"}
        mapped["author"] = first_value(mapped["author"], ["name", "username"])
    for field, value in list(mapped.items()):
        if isinstance(value, (dict, list)):  # a nested value is not text: leave it out instead of storing its repr
            mapped[field] = None
    return mapped


class ApifyAdapter:
    name = "apify"

    def __init__(self, token, api_url=None, run_input=None, mapping=None, max_items=20, timeout_secs=300,
                 max_total_charge_usd="0.50", memory_mbytes=None, client=None):
        if not token:
            raise AdapterRefused("no Apify token: set APIFY_TOKEN")
        if client is None:
            from apify_client import ApifyClient

            urls = {"api_url": api_url, "api_public_url": api_url} if api_url else {}
            client = ApifyClient(token, max_retries=2, **urls)
        self.client = client
        self.run_input = run_input or {}
        self.mapping = mapping
        self.max_items = max_items
        self.timeout_secs = timeout_secs
        self.max_total_charge_usd = Decimal(str(max_total_charge_usd)) if max_total_charge_usd is not None else None
        self.memory_mbytes = memory_mbytes
        self.usage = {}

    def fetch(self, actor):
        """Run the actor, wait for it, read its dataset. Yields mapped dicts, at most max_items of them."""
        from apify_client.errors import ApifyApiError

        try:
            run = self.client.actor(actor).call(
                run_input=self.run_input, max_items=self.max_items, max_total_charge_usd=self.max_total_charge_usd,
                memory_mbytes=self.memory_mbytes, run_timeout=timedelta(seconds=self.timeout_secs),
                wait_duration=timedelta(seconds=self.timeout_secs + 30), logger=None,
            )
        except ApifyApiError as exc:
            status = getattr(exc, "status_code", None)
            if status in (401, 402, 403, 404):
                raise AdapterRefused(f"Apify answered {status}: {exc}") from exc
            raise AdapterFailed(f"Apify API error {status}: {exc}") from exc
        if run is None:
            raise AdapterFailed("Apify returned no run")
        status = str(getattr(run.status, "value", run.status))
        self.usage = {
            "run_id": run.id, "status": status, "dataset_id": run.default_dataset_id,
            "usage_total_usd": float(run.usage_total_usd) if run.usage_total_usd is not None else None,
        }
        if status != "SUCCEEDED":
            raise AdapterFailed(f"actor run {run.id} ended {status}")
        count = 0
        for item in self.client.dataset(run.default_dataset_id).iterate_items(limit=self.max_items):
            yield map_item(item, self.mapping)
            count += 1
        self.usage["items"] = count
