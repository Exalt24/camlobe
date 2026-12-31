"""The title score, used only when no barcode settles the match.

1. Each title is split into sizes (`16 oz`, `24 count`), a pack count (`pack of 3`) and words.
2. Words lose the brand, a few filler words and a plural "s".
3. Hard conflicts first. Two different stated brands, two different sizes in one unit, or two different pack counts mean
   different products: the score is 0 and the conflict is reported.
4. Otherwise the score is the Dice coefficient of the two word sets: 2 x shared / (words in one + words in the other).
5. A second, looser score also counts an abbreviation as shared (`grnd` for `ground`: three letters or more, the same first
   letter, the letters in order). It only decides whether a person sees the pair. It can never make a match automatic.

A score of `AUTO_SCORE` and above is accepted only when the brand is on both sides and the sizes are identical. From a loose
score of `REVIEW_SCORE` up the pair goes to a person. Below that it is no match. Nothing here converts units: `473 ml`
against `16 fl oz` is "not comparable", which keeps the pair out of the automatic band.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ..normalize import canonical_brand
from .packs import title_pack

AUTO_SCORE = 0.90
REVIEW_SCORE = 0.40

_UNITS = {
    "fl oz": "oz", "floz": "oz", "fluid ounce": "oz", "fluid ounces": "oz", "ounce": "oz", "ounces": "oz", "oz": "oz",
    "pound": "lb", "pounds": "lb", "lbs": "lb", "lb": "lb", "gram": "g", "grams": "g", "g": "g", "kg": "kg",
    "ml": "ml", "milliliter": "ml", "milliliters": "ml", "liter": "l", "liters": "l", "l": "l",
    "count": "ct", "ct": "ct", "inch": "in", "inches": "in", "in": "in", "ft": "ft",
}
_SIZE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)[ -]?(" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")(?![a-z])", re.IGNORECASE
)
_FILLER = frozenset({"a", "an", "and", "the", "with", "of", "for", "by", "new"})


@dataclass(frozen=True)
class Title:
    brand: str
    words: frozenset[str]
    sizes: frozenset[tuple[str, str]]  # (number, unit)
    pack: int


@dataclass(frozen=True)
class Comparison:
    score: float
    conflict: str = ""          # why these cannot be the same product
    sizes_identical: bool = False
    brands_agree: bool = False  # both stated and the same
    loose: float = 0.0          # the score with abbreviations counted, never lower than `score`


def read_title(title: str, brand: str = "") -> Title:
    pack, rest = title_pack(title or "")
    sizes = frozenset((str(Decimal(n).normalize()), _UNITS[u.lower()]) for n, u in _SIZE.findall(rest))
    rest = _SIZE.sub(" ", rest).lower()
    words = {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in re.findall(r"[a-z0-9]+", rest)}
    brand_words = set(re.findall(r"[a-z0-9]+", (brand or "").lower()))
    return Title(canonical_brand(brand), frozenset(words - brand_words - _FILLER), sizes, pack)


def _size_conflict(a: Title, b: Title) -> str:
    for unit in sorted({u for _, u in a.sizes} & {u for _, u in b.sizes}):
        left = {n for n, u in a.sizes if u == unit}
        right = {n for n, u in b.sizes if u == unit}
        if left != right:
            return f"size differs: {'/'.join(sorted(left))} {unit} against {'/'.join(sorted(right))} {unit}"
    return ""


def compare(ours: Title, theirs: Title) -> Comparison:
    agree = bool(ours.brand) and ours.brand == theirs.brand
    identical = ours.sizes == theirs.sizes
    if ours.brand and theirs.brand and ours.brand != theirs.brand:
        return Comparison(0.0, "brand differs", identical, agree)
    conflict = _size_conflict(ours, theirs)
    if conflict:
        return Comparison(0.0, conflict, False, agree)
    if ours.pack != theirs.pack:
        return Comparison(0.0, f"pack differs: {ours.pack} against {theirs.pack}", identical, agree)
    total = len(ours.words) + len(theirs.words)
    if not total:
        return Comparison(0.0, "", identical, agree)
    shared = ours.words & theirs.words
    abbreviated = _abbreviated(ours.words - shared, theirs.words - shared)
    score = 2 * len(shared) / total
    loose = 2 * (len(shared) + abbreviated) / total
    return Comparison(round(score, 3), "", identical, agree, round(loose, 3))


def abbreviates(short: str, long: str) -> bool:
    if len(short) < 3 or len(short) >= len(long) or short[0] != long[0]:
        return False
    rest = iter(long)
    return all(letter in rest for letter in short)


def _abbreviated(left: frozenset[str], right: frozenset[str]) -> int:
    """How many of the unshared words pair up as an abbreviation of each other, each word used once."""
    free = sorted(right)
    pairs = 0
    for word in sorted(left):
        other = next((o for o in free if abbreviates(word, o) or abbreviates(o, word)), None)
        if other:
            free.remove(other)
            pairs += 1
    return pairs
