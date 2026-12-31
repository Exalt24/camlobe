"""UPC-A, EAN-13 and GTIN-14 from a supplier's catalog cell, kept as 14 digits.

The check digit rule is the pipeline's own (catalog/normalize.py). This adds what a spreadsheet does to a barcode: a number
turned into scientific notation or short of its leading zero is refused with the reason, never repaired by guessing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..normalize import normalize_gtin

_SCIENTIFIC = re.compile(r"\d+(?:\.\d+)?[eE]\+?\d+")
_DIGITS_AND_SEPARATORS = re.compile(r"[\d\s\-]+")


@dataclass(frozen=True)
class Barcode:
    gtin14: str = ""
    problem: str = ""
    missing: bool = False  # the cell was empty: the title can still be matched; a broken barcode is never matched on its own


def parse_barcode(raw: str | None) -> Barcode:
    text = (raw or "").strip().lstrip("'")  # a leading apostrophe is how a spreadsheet marks "this is text"
    if not text:
        return Barcode(problem="no UPC, EAN or GTIN", missing=True)
    if _SCIENTIFIC.fullmatch(text):
        return Barcode(problem="barcode is in scientific notation, so digits were lost: export the column as text")
    if not _DIGITS_AND_SEPARATORS.fullmatch(text):
        return Barcode(problem="barcode holds characters other than digits")
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11:
        return Barcode(problem="11 digits: a UPC-A that probably lost its leading zero: export the column as text")
    if len(digits) not in (12, 13, 14):
        return Barcode(problem=f"{len(digits)} digits: not a UPC-A, EAN-13 or GTIN-14")
    gtin, flag = normalize_gtin(digits)
    if flag or gtin == "0" * 14:
        return Barcode(problem="barcode check digit does not match")
    return Barcode(gtin14=gtin)


def check_digit(body: str) -> str:
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - total % 10) % 10)


def unit_gtin_of_case(gtin14: str) -> str:
    """A GTIN-14 that starts with 1 to 8 names a case, not the unit a shopper buys. The unit's GTIN is usually the same digits
    with that indicator set to 0 and a new check digit. "Usually": a match found this way is only ever offered for review."""
    if len(gtin14) != 14 or gtin14[0] not in "12345678":
        return ""
    body = "0" + gtin14[1:13]
    return body + check_digit(body)


def search_params(gtin14: str) -> dict[str, str]:
    """The item search parameter for a stored GTIN: `upc` takes 12 digits, `gtin` takes 14."""
    return {"upc": gtin14[2:]} if gtin14.startswith("00") else {"gtin": gtin14}
