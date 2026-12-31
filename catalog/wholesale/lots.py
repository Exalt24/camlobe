"""The seller's lot sheet: sku, lot, expires (YYYY-MM-DD), units.

The WFS responses this project reads carry no lot number and no expiry date (see docs/wfs-alerts.md), so those come from
what the seller wrote down when the cases were packed. A sheet that cannot be read in full is refused, because a skipped
row would be stock nobody is warned about.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..ingest.mapping import header_key

COLUMNS = {
    "sku": {"sku", "vendorsku", "suppliersku"},
    "lot": {"lot", "lotnumber", "batch"},
    "expires": {"expires", "expiry", "expirydate", "expirationdate"},
    "units": {"units", "qty", "quantity"},
}


class LotSheetError(Exception):
    pass


@dataclass(frozen=True)
class Lot:
    sku: str
    lot: str
    expires: date
    units: int


def read_lots(path: str | Path) -> list[Lot]:
    path = Path(path)
    with open(path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            raise LotSheetError(f"{path.name} is empty")
        at: dict[str, int] = {}
        for index, name in enumerate(header):
            for target, aliases in COLUMNS.items():
                if header_key(name) in aliases:
                    if target in at:
                        raise LotSheetError(f"{path.name} has two columns for {target}")
                    at[target] = index
        missing = [name for name in COLUMNS if name not in at]
        if missing:
            raise LotSheetError(f"{path.name} has no column for: {', '.join(missing)}")
        found: dict[tuple[str, str, date], int] = {}
        dates: dict[tuple[str, str], date] = {}
        for cells in reader:
            if not any(c.strip() for c in cells):
                continue
            where = f"{path.name} line {reader.line_num}"
            row = {name: cells[i].strip() if i < len(cells) else "" for name, i in at.items()}
            if not row["sku"]:
                raise LotSheetError(f"{where}: no SKU")
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["expires"]):
                    raise ValueError
                expires = date.fromisoformat(row["expires"])
            except ValueError:
                raise LotSheetError(f"{where}: the expiry date '{row['expires']}' is not a real date as YYYY-MM-DD") from None
            if not re.fullmatch(r"\d+", row["units"]):
                raise LotSheetError(f"{where}: units '{row['units']}' is not a whole number")
            # a blank lot number names no lot, so two of its dates are two deliveries and not a contradiction
            if row["lot"] and dates.setdefault((row["sku"], row["lot"]), expires) != expires:
                raise LotSheetError(f"{where}: lot {row['lot']} of {row['sku']} has two expiry dates")
            key = (row["sku"], row["lot"], expires)
            found[key] = found.get(key, 0) + int(row["units"])
    return [Lot(sku, lot, expires, units) for (sku, lot, expires), units in found.items()]
