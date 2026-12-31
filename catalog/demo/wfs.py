"""Sample WFS data for the stand-in, with known problems planted among lines that have none.

Every SKU, shipment and number is sample data. Dates are set from `today`, so the expiry cases stay expiry cases whenever it
runs. `generate` also returns what it planted as (kind, sku, units), which the tests compare with what was found.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta
from pathlib import Path

from ..wholesale.gtin import check_digit
from ..wholesale.wfs_rules import report_day

REPORT_HEADER = [
    "Start Date", "End Date", "GTIN", "Walmart Item ID", "Product Name", "Vendor SKU", "Fulfillment Center",
    "Starting Quantity", "Received", "Sold", "Lost", "Found", "Undelivered", "FC Transfer", "Returned to Seller", "Removed",
    "Ending (Final) Quantity",
]
# sku, product, units at the start of the month, sold, lost, found, removed, on hand minus the report's ending
SKUS = (
    ("BM-TRAIL-8", "Brightmill Harvest Cranberry Almond Trail Mix 8 oz", 60, 31, 0, 0, 0, 0),
    ("BM-GRAN-11", "Brightmill Summit Maple Pecan Granola 11 oz", 40, 25, 0, 0, 0, 0),
    ("CV-SOAP-12", "Corvale Meadow Lavender Hand Soap 12 fl oz", 80, 42, 0, 0, 0, 0),
    ("CV-LOTN-8", "Corvale Harbor Aloe Body Lotion 8 fl oz", 30, 12, 0, 0, 0, 0),
    ("DL-TREAT-6", "Dunlet Orchard Chicken Dog Treats 6 oz", 50, 20, 0, 0, 0, 0),
    ("FN-WIPE-64", "Fennick Willow Unscented Baby Wipes 64 count", 90, 44, 0, 0, 0, -9),
    ("GW-COFF-12", "Glasswing Ember Dark Roast Ground Coffee 12 oz", 48, 18, 0, 0, 0, 0),
    ("HG-SOAP-32", "Harrowgate Coastal Lemon Hand Soap 32 fl oz", 36, 9, 0, 0, 0, 0),
    ("KW-WIPE-192", "Kindlewood Prairie Aloe Baby Wipes 192 count", 120, 30, 0, 0, 0, 0),
    ("MB-PENS-12", "Marrowby Studio Black Gel Pens 12 count", 75, 15, 4, 1, 0, 0),
    ("OR-TOWL-8", "Orrinsby Classic Striped Dish Towels 8 count", 44, 10, 0, 0, 5, 0),
    ("PL-BINS-12", "Pellow Cedar Gray Storage Bins 12 in", 66, 22, 0, 0, 0, 0),
    ("SM-TAPE-25", "Saltmarsh Dune Magnetic Measuring Tape 25 ft", 58, 27, 0, 0, 0, -1),  # one order since midnight
    ("TM-BLOC-80", "Tamsin Juniper Farm Building Blocks 80 count", 34, 6, 0, 0, 0, 0),
)
# shipment, status, days ago it was created, then (sku, sent, received, damaged)
SHIPMENTS = (
    ("7401SMP", "CLOSED", 40, (("BM-TRAIL-8", 48, 40, 0), ("BM-GRAN-11", 24, 26, 0), ("CV-SOAP-12", 36, 36, 0))),
    ("7402SMP", "CLOSED", 26, (("CV-LOTN-8", 36, 33, 3), ("DL-TREAT-6", 60, 52, 2), ("FN-WIPE-64", 72, 72, 0))),
    ("7403SMP", "RECEIVING_IN_PROGRESS", 8, (("GW-COFF-12", 48, 20, 1), ("KW-WIPE-192", 24, 0, 0))),
    ("7404SMP", "AWAITING_DELIVERY", 3, (("MB-PENS-12", 60, 0, 0), ("TM-BLOC-80", 24, 0, 0))),
    ("7405SMP", "CANCELLED", 15, (("HG-SOAP-32", 36, 0, 0),)),
)
# sku, lot, days until it expires, units
LOTS = (
    ("BM-GRAN-11", "G2604", 21, 18),
    ("CV-SOAP-12", "S0912", 48, 24),
    ("GW-COFF-12", "C1187", 79, 30),
    ("BM-TRAIL-8", "T3320", 210, 48),
    ("FN-WIPE-64", "W0051", 400, 72),
)
PLANTED = {
    ("short", "BM-TRAIL-8", 8), ("over", "BM-GRAN-11", 2), ("damaged", "CV-LOTN-8", 3), ("damaged", "DL-TREAT-6", 2),
    ("short", "DL-TREAT-6", 6), ("damaged", "GW-COFF-12", 1), ("expiring", "BM-GRAN-11", 18), ("expiring", "CV-SOAP-12", 24),
    ("expiring", "GW-COFF-12", 30), ("lost", "MB-PENS-12", 3), ("damaged", "OR-TOWL-8", 5), ("mismatch", "FN-WIPE-64", 9),
}


def _gtin(number: int) -> str:
    body = f"07{number:09d}"
    return ("00" + body + check_digit(body)).zfill(14)


def generate(out_dir: str | Path, today: date) -> tuple[dict[str, Path], set[tuple[str, str, int]]]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    gtin = {row[0]: _gtin(number) for number, row in enumerate(SKUS, start=1)}
    name = {row[0]: row[1] for row in SKUS}
    day = report_day(today)

    shipments, shipment_items, received, inbound = [], {}, {}, {}
    for shipment_id, status, age, lines in SHIPMENTS:
        created = (today - timedelta(days=age)).isoformat() + "T09:00:00.000Z"
        shipments.append({
            "inboundOrderId": f"IO-{shipment_id}", "shipmentId": shipment_id, "status": status, "createdDate": created,
            "shipmentUnits": sum(line[1] for line in lines), "receivedUnits": sum(line[2] for line in lines),
        })
        shipment_items[shipment_id] = [
            {"inboundOrderId": f"IO-{shipment_id}", "shipmentId": shipment_id, "gtin": gtin[sku], "sku": sku,
             "itemDesc": name[sku], "itemQty": sent, "receivedQty": got, "damagedQty": damaged}
            for sku, sent, got, damaged in lines
        ]
        for sku, sent, got, damaged in lines:
            if status != "CANCELLED":
                received[sku] = received.get(sku, 0) + got
            if status in ("AWAITING_DELIVERY", "RECEIVING_IN_PROGRESS"):
                inbound[sku] = inbound.get(sku, 0) + sent - got - damaged

    report = io.StringIO()
    writer = csv.writer(report, lineterminator="\n")
    writer.writerow(REPORT_HEADER)
    inventory = []
    for number, (sku, title, start, sold, lost, found, removed, drift) in enumerate(SKUS, start=1):
        got = received.get(sku, 0)
        sold = sold * day.day // 31  # month to date: early in a month little has sold yet
        end = start + got + found - sold - lost - removed
        writer.writerow([
            day.replace(day=1).isoformat(), day.isoformat(), gtin[sku], 500000000 + number, title, sku, "SAMPLE-FC",
            start, got, -sold, -lost, found, 0, 0, 0, -removed, end,
        ])
        on_hand = end + drift
        inventory.append({
            "itemInformation": {"sku": sku, "gtin": gtin[sku], "itemName": title},
            "inventoryData": {
                "availableUnits": on_hand, "reservedUnits": 0, "inboundUnits": inbound.get(sku, 0), "onhandUnits": on_hand,
                "unavailableUnits": {"inventoryReviewUnits": 0, "inventoryMovementUnits": 0},
            },
        })

    paths = {"wfs.json": out / "wfs.json", "lots.csv": out / "lots.csv"}
    paths["wfs.json"].write_text(json.dumps({
        "shipments": shipments, "shipment_items": shipment_items, "inventory": inventory,
        "reconciliation": {day.strftime("%m-%Y"): report.getvalue()},
    }, indent=1), encoding="utf-8")
    with open(paths["lots.csv"], "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["sku", "lot", "expires", "units"])
        writer.writerows([sku, lot, (today + timedelta(days=days)).isoformat(), units] for sku, lot, days, units in LOTS)
    return paths, set(PLANTED)
