"""Which marketplace listing, if any, a supplier row is. A barcode first; a title only when no barcode answers.

Four outcomes: `gtin` and `title` are matches, `review` needs a person, `none` is an exclusion with its reason.
"""
from __future__ import annotations

from dataclasses import dataclass

from .titles import AUTO_SCORE, REVIEW_SCORE, Title, compare, read_title


@dataclass(frozen=True)
class Match:
    kind: str                      # "gtin", "title", "review" or "none"
    item: dict | None = None
    score: float | None = None
    reason: str = ""               # why it is held for review, or why there is no match
    listing_pack: int = 1
    title_pair: bool = False       # a review a title raised: the only kind a model is asked about


def _listing(item: dict) -> Title:
    return read_title(item.get("title") or "", item.get("brand") or "")


def match_by_gtin(ours: Title, items: list[dict], via_case: bool = False) -> Match:
    """`items` is what the item search answered for the barcode: at least one."""
    scored = sorted(((compare(ours, _listing(i)), i) for i in items), key=lambda pair: pair[0].score, reverse=True)
    comparison, item = scored[0]
    theirs = _listing(item)

    def held(reason: str) -> Match:
        return Match("review", item, comparison.score, reason, listing_pack=theirs.pack)

    if via_case:
        return held("the supplier gave a case GTIN-14: this listing carries the unit GTIN derived from it")
    if len(items) > 1:
        return held(f"{len(items)} listings answer this barcode")
    if ours.brand and theirs.brand and ours.brand != theirs.brand:
        return held(f"barcode matches but the listing's brand is {item.get('brand')}")
    if theirs.pack != ours.pack:
        return held(f"barcode matches but the listing is a pack of {theirs.pack} and the supplier's unit reads as {ours.pack}")
    if comparison.conflict.startswith("size"):
        return held(f"barcode matches but the {comparison.conflict}")
    return Match("gtin", item, 1.0, listing_pack=theirs.pack)


def match_by_title(ours: Title, items: list[dict], barcode_problem: str = "", barcode_missed: bool = False) -> Match:
    """`items` is what a keyword search answered. An automatic title match is possible only for a row that has no barcode at
    all: one whose barcode is broken, or found nothing, is offered to a person however well its title scores."""
    scored = sorted(((compare(ours, _listing(i)), i) for i in items), key=lambda pair: (pair[0].score, pair[0].loose), reverse=True)
    if scored and scored[0][0].score < AUTO_SCORE:  # nothing automatic here, so the best candidate to SHOW is the loosest best
        scored.sort(key=lambda pair: (pair[0].loose, pair[0].score), reverse=True)
    if not scored or scored[0][0].loose < REVIEW_SCORE:
        conflict = next((c.conflict for c, _ in scored if c.conflict), "")
        reason = "no listing found for this barcode or title" if not scored else "no listing title is close enough"
        return Match("none", reason=f"{reason} (nearest rejected: {conflict})" if conflict else reason)
    comparison, item = scored[0]
    theirs = _listing(item)
    holds = []
    if barcode_problem:
        holds.append(barcode_problem)
    if barcode_missed:
        holds.append("no listing answers the supplier's barcode")
    if comparison.score < AUTO_SCORE:
        holds.append(f"title score {comparison.score:.2f} is below {AUTO_SCORE:.2f}")
    if not comparison.brands_agree:
        holds.append("the brand is not stated on both sides")
    if not comparison.sizes_identical:
        holds.append("the two titles do not state the same sizes")
    if len(scored) > 1 and scored[1][0].score >= AUTO_SCORE:
        holds.append("a second listing scores as high")
    if holds:
        return Match("review", item, comparison.score, "; ".join(holds), listing_pack=theirs.pack, title_pair=True)
    return Match("title", item, comparison.score, listing_pack=theirs.pack)
