"""Item searches, cache first. A barcode or a query already answered within the time limit costs no request, "nothing found"
included. What was fetched is saved even when the run dies, so the next run does not pay for it again."""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlsplit

from django.utils import timezone

from ..models import MarketLookup
from .walmart import WalmartClient

SAVE_EVERY = 200


class Lookups:
    def __init__(self, client: WalmartClient, ttl: timedelta = timedelta(hours=24)):
        self.client = client
        self.ttl = ttl
        self.scope = urlsplit(client.base_url).netloc  # an answer from a stand-in must never serve a live run
        self.cache_hits = 0

    def key(self, params: dict[str, str]) -> str:
        (name, value), = params.items()
        return f"{self.scope}|{name}|{value}"[:400]

    def many(self, wanted: list[dict[str, str]]) -> dict[str, list[dict]]:
        """key -> items for every one of `wanted`; the same barcode asked twice is one request."""
        unique = {self.key(params): params for params in wanted}
        fresh = timezone.now() - self.ttl
        found = dict(MarketLookup.objects.filter(key__in=list(unique), fetched_at__gte=fresh).values_list("key", "items"))
        self.cache_hits += len(found)
        pending: list[MarketLookup] = []
        try:
            for key, params in unique.items():
                if key in found:
                    continue
                items = self.client.search(**params)
                found[key] = items
                pending.append(MarketLookup(key=key, items=items, fetched_at=timezone.now()))
                if len(pending) >= SAVE_EVERY:
                    self._save(pending)
                    pending = []
        finally:
            self._save(pending)
        return found

    @staticmethod
    def _save(entries: list[MarketLookup]) -> None:
        if entries:
            MarketLookup.objects.bulk_create(entries, update_conflicts=True, unique_fields=["key"], update_fields=["items", "fetched_at"])
