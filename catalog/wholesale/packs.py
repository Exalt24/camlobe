"""How many sellable units a supplier's case holds, read from the catalog's pack column.

`case of 6`, `12x`, `pk/24`, `24/cs`, `24 ct`, `6-pack`, `dozen`, `each` and `12/16 oz` (twelve units of 16 oz) are read.
Anything with two counts (`6x4 pk`, `4 packs of 6`) is refused: which of the two is the unit that gets sold is not written
down, and the unit cost depends on it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_UNITS = 10_000

_CONTAINER = r"(?:case|cs|pack|pk|packs|box|bx|carton|ctn|inner|bundle)"
_COUNT_WORD = r"(?:x|ct|count|pk|pack|packs|pc|pcs|piece|pieces|unit|units|ea|each)"
_SIZE_UNIT = r"(?:fl ?oz|oz|lbs?|kg|g|ml|l|ct|count|in|ft)"

_FORMS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern), kind)
    for pattern, kind in (
        (r"(\d+)", "n"),
        (r"(?:each|ea|single|unit)", "one"),
        (r"(\d*) ?(?:dozen|doz|dz)", "dozen"),
        (rf"{_CONTAINER}(?: of)? ?/? ?(\d+)(?: ?{_COUNT_WORD})?", "n"),
        (rf"(\d+) ?/ ?{_CONTAINER}", "n"),
        (rf"(\d+) ?{_COUNT_WORD}(?: ?/ ?{_CONTAINER}| per {_CONTAINER})?", "n"),
        (rf"(\d+) per {_CONTAINER}", "n"),
        (r"x ?(\d+)", "n"),
        (rf"(\d+) ?[x/] ?\d+(?:\.\d+)? ?{_SIZE_UNIT}", "n"),
    )
)


@dataclass(frozen=True)
class Pack:
    units: int = 0
    problem: str = ""


def parse_pack(raw: str | None) -> Pack:
    text = re.sub(r"\s+", " ", (raw or "").strip().lower().replace("-", " ").rstrip("."))
    if not text:
        return Pack(problem="no pack size")
    for pattern, kind in _FORMS:
        found = pattern.fullmatch(text)
        if not found:
            continue
        if kind == "one":
            units = 1
        elif kind == "dozen":
            units = 12 * int(found.group(1) or 1)
        else:
            units = int(found.group(1))
        if units < 1 or units > MAX_UNITS:
            return Pack(problem=f"pack size {units} is not plausible")
        return Pack(units=units)
    if len(re.findall(r"\d+(?:\.\d+)?", text)) > 1:
        return Pack(problem=f"pack size '{raw.strip()}' holds more than one count: which is the sellable unit is not stated")
    return Pack(problem=f"pack size '{raw.strip()}' is not understood")


_TITLE_PACK = re.compile(
    r"(?:pack|case|set|bundle) of (\d+)|(\d+) ?[- ]?(?:pack|pk)\b(?: of)?|\bpack (\d+)\b", re.IGNORECASE
)


def title_pack(title: str) -> tuple[int, str]:
    """(units one listing holds, the title without the words that said so). A title that says nothing is one unit. A count of
    what is inside one unit (`24 count`) is a size, not a pack, and is left for the title score."""
    units = 1
    for found in _TITLE_PACK.finditer(title or ""):
        number = int(next(g for g in found.groups() if g))
        if 1 < number <= MAX_UNITS:
            units = number
    return units, _TITLE_PACK.sub(" ", title or "")
