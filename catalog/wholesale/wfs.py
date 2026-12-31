"""One read of a seller's WFS stock: fetch everything, judge it, merge it into the stored alerts.

Everything is fetched before anything is written, so a read that fails part way changes nothing. What the read looked at
decides what may be marked cleared.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from ..models import StockAlert
from . import alerts
from .lots import read_lots
from .wfs_client import WfsClient
from .wfs_rules import CANCELLED, EXPIRY_DAYS, find, report_day

SINCE_DAYS = 180


@dataclass
class Read:
    counts: alerts.Counts
    problems: list[alerts.Problem]
    shipments: int
    skus: int


def read_wfs(
    client: WfsClient, *, today: date, lots_path: str | Path | None = None, since_days: int = SINCE_DAYS,
    expiry_days: int = EXPIRY_DAYS, account: str | None = None,
) -> Read:
    lots = read_lots(lots_path) if lots_path else None  # a bad sheet stops the read before any request
    shipments = client.shipments(today - timedelta(days=since_days))
    items = [item for s in shipments if s.status != CANCELLED for item in client.shipment_items(s.shipment_id)]
    stock = client.inventory()
    movements = client.reconciliation(report_day(today))
    problems = find(shipments, items, stock, movements, lots or [], today, expiry_days)

    read_shipments = {s.shipment_id for s in shipments}
    reported = {m.sku for m in movements}
    period = report_day(today).strftime("%Y-%m")

    def covers(alert: StockAlert) -> bool:
        if alert.shipment_id:
            return alert.shipment_id in read_shipments
        if alert.kind == StockAlert.Kind.EXPIRING:
            return lots is not None
        if alert.kind == StockAlert.Kind.MISMATCH:
            return alert.sku in reported
        return alert.period == period

    counts = alerts.sync(account or urlsplit(client.base_url).netloc, problems, covers)
    return Read(counts, problems, len(shipments), len({s.sku for s in stock}))
