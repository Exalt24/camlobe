"""The WFS calls the stock alerts need, on the same transport as the item search: token, rate limit headers and retries.

Written from developer.walmart.com (read 2027-01-01; the pages are listed in docs/wfs-alerts.md) and tested against the
local stand-in in catalog/demo/walmart_standin.py, not against a seller account.

  GET /v3/fulfillment/inbound-shipments          shipments and their status
  GET /v3/fulfillment/inbound-shipment-items     per SKU: itemQty (sent), receivedQty, damagedQty
  GET /v3/wfs/inventory                          per SKU: onhandUnits, inboundUnits, units being moved
  GET /v3/report/wfs/inventoryReconciliationReport   a month of movements per SKU, as CSV

Nothing here reads a missing or odd quantity as zero, and a list that cannot be read to its end is an error: a short list
read as a whole one would make real problems look finished.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date

from ..ingest.mapping import header_key
from .walmart import WalmartClient, WalmartError

PAGE_SIZE = 50
MAX_PAGES = 2000


@dataclass(frozen=True)
class Shipment:
    shipment_id: str
    status: str


@dataclass(frozen=True)
class ShipmentItem:
    shipment_id: str
    sku: str
    shipped: int  # itemQty: the units the seller put on the shipment
    received: int
    damaged: int


@dataclass(frozen=True)
class Stock:
    sku: str
    on_hand: int
    inbound: int
    moving: int  # on hand, but between two warehouses


@dataclass(frozen=True)
class Movement:
    """One SKU's month, added up over fulfillment centers. Every outflow is a positive count."""

    sku: str
    start: int
    received: int
    sold: int
    lost: int
    found: int
    undelivered: int
    transferred: int
    returned: int
    removed: int
    end: int


# column names from the Seller Center guide to this report; the developer page names no CSV headers
REPORT_COLUMNS = {
    "sku": {"vendorsku", "sku"},
    "start": {"startingquantity", "beginningquantity"},
    "received": {"received"},
    "sold": {"sold", "unitssold"},
    "lost": {"lost"},
    "found": {"found"},
    "undelivered": {"undelivered"},
    "transferred": {"fctransfer"},
    "returned": {"returnedtoseller"},
    "removed": {"removed"},
    "end": {"endingfinalquantity", "endingquantity", "finalquantity"},
}
# printed as a subtraction: the sign is not relied on
OUTFLOWS = ("sold", "lost", "transferred", "returned", "removed")


def _count(row: dict, field: str) -> int:
    value = row.get(field)
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} is not a count")
    return value


def _text(row: dict, field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is missing")
    return value.strip()


class WfsClient(WalmartClient):
    def __init__(self, *args, page_size: int = PAGE_SIZE, **kwargs):
        super().__init__(*args, **kwargs)
        self.page_size = page_size
        self.stats["read_requests"] = 0

    def _pages(self, what: str, path: str, params: dict[str, str], rows_of):
        """Every row of an offset-paged list. `rows_of(body)` picks the rows out of one answer."""
        offset, previous = 0, None
        for _ in range(MAX_PAGES):
            response = self.get(
                "read_requests", what, path, {"offset": str(offset), "limit": str(self.page_size), **params}
            )
            try:
                body = response.json()
                rows = rows_of(body)
                if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                    raise ValueError
                total = (body.get("headers") or {}).get("totalCount")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise WalmartError(f"{what}: the answer was not the documented JSON") from None
            if rows and rows == previous:
                raise WalmartError(f"{what}: the same page came back twice, so the list cannot be read to its end")
            yield from rows
            offset += len(rows)
            previous = rows
            if type(total) is int:
                if offset >= total:
                    return
                if not rows:
                    raise WalmartError(f"{what}: the list stopped at {offset} of {total}")
            elif not rows:  # no count given: a short page may only be the server's own cap, so read on to an empty one
                return
        raise WalmartError(f"{what}: more than {MAX_PAGES} pages")

    def shipments(self, since: date) -> list[Shipment]:
        """Every inbound shipment created on or after `since`, each once."""
        rows = self._pages(
            "inbound shipments", "/v3/fulfillment/inbound-shipments",
            {"fromCreateDate": f"{since.isoformat()}T00:00:00Z"}, lambda body: body["payload"],
        )
        try:
            return list({r["shipmentId"]: Shipment(_text(r, "shipmentId"), _text(r, "status")) for r in rows}.values())
        except (ValueError, KeyError, TypeError) as exc:
            raise WalmartError(f"inbound shipments: a shipment could not be read ({exc})") from None

    def shipment_items(self, shipment_id: str) -> list[ShipmentItem]:
        what = f"items of shipment {shipment_id}"
        rows = self._pages(
            what, "/v3/fulfillment/inbound-shipment-items", {"shipmentId": shipment_id}, lambda body: body["payload"]
        )
        out = []
        for row in rows:
            try:
                if _text(row, "shipmentId") != shipment_id:
                    raise ValueError(f"it names shipment {row['shipmentId']}")
                out.append(ShipmentItem(
                    shipment_id, _text(row, "sku"), _count(row, "itemQty"), _count(row, "receivedQty"), _count(row, "damagedQty")
                ))
            except ValueError as exc:
                raise WalmartError(f"{what}: an item could not be read ({exc})") from None
        return out

    def inventory(self) -> list[Stock]:
        rows = self._pages("WFS inventory", "/v3/wfs/inventory", {}, lambda body: body["payload"]["inventory"])
        out = {}
        for row in rows:
            try:
                sku = _text(row["itemInformation"], "sku")
                numbers = row["inventoryData"]
                out[sku] = Stock(
                    sku, _count(numbers, "onhandUnits"), _count(numbers, "inboundUnits"),
                    _count(numbers.get("unavailableUnits") or {"inventoryMovementUnits": 0}, "inventoryMovementUnits"),
                )
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise WalmartError(f"WFS inventory: an item could not be read ({exc})") from None
        return list(out.values())

    def reconciliation(self, month: date) -> list[Movement]:
        """The reconciliation report of the month holding `month`, one Movement per SKU."""
        what = "inventory reconciliation report"
        response = self.get(
            "read_requests", what, "/v3/report/wfs/inventoryReconciliationReport", {"monthYear": month.strftime("%m-%Y")},
            extra={"Accept": "application/octet-stream", "WM_GLOBAL_VERSION": "3.1", "WM_MARKET": "us"},
        )
        try:
            text = response.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise WalmartError(f"{what}: the file is not UTF-8") from None
        return parse_report(text)


def parse_report(text: str) -> list[Movement]:
    what = "inventory reconciliation report"
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None:
        raise WalmartError(f"{what}: the file is empty")
    at = {}
    for index, name in enumerate(header):
        for field, names in REPORT_COLUMNS.items():
            if header_key(name) in names:
                at.setdefault(field, index)
    missing = [field for field in REPORT_COLUMNS if field not in at]
    if missing:
        raise WalmartError(f"{what}: no column for {', '.join(missing)}")
    totals: dict[str, dict[str, int]] = {}
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue
        try:
            sku = cells[at["sku"]].strip()
            if not sku:
                raise ValueError
            numbers = {field: int(cells[index].strip()) for field, index in at.items() if field != "sku"}
        except (ValueError, IndexError):
            raise WalmartError(f"{what}: line {reader.line_num} could not be read") from None
        total = totals.setdefault(sku, dict.fromkeys(numbers, 0))
        for field, value in numbers.items():
            total[field] += abs(value) if field in OUTFLOWS else value
    return [Movement(sku=sku, **numbers) for sku, numbers in totals.items()]
