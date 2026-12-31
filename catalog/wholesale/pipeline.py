"""A supplier catalog CSV in, one stored line per row out: shortlist, review or excluded, and why.

The order matters for cost. Everything the supplier's own row can settle (pack, cost, weight, restrictions, duplicates) is
settled before a single request, then barcodes are searched in batches through the cache, and a keyword search is spent only
on the rows a barcode did not answer.
"""
from __future__ import annotations

import csv
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from itertools import islice
from pathlib import Path

from django.utils import timezone

from ..ingest.mapping import RowRejected, header_key, parse_cost_cents
from ..models import WholesaleLine, WholesaleRun
from .economics import Demand, Supply, evaluate
from .fees import FeeTable
from .gtin import parse_barcode, search_params, unit_gtin_of_case
from .lookups import Lookups
from .match import Match, match_by_gtin, match_by_title
from .packs import parse_pack
from .policy import HAZMAT_YES, Policy
from .titles import read_title

COLUMNS = {
    "supplier_sku": {"sku", "suppliersku", "itemno", "itemnumber", "partno"},
    "brand": {"brand", "mfr", "manufacturer"},
    "title": {"title", "description", "productname", "name"},
    "barcode": {"upc", "ean", "gtin", "barcode"},
    "pack": {"pack", "packsize", "casepack", "caseqty"},
    "case_cost": {"casecost", "caseprice"},  # never a bare "cost" or "price": per unit or per case would be a guess
    "category": {"category"},
    "hazmat": {"hazmat"},
    "weight_lb": {"weightlb", "unitweightlb", "weight"},
    "dims_in": {"dimsin", "dimensionsin"},
}
REQUIRED = ("brand", "title", "barcode", "pack", "case_cost", "weight_lb")


class CatalogError(Exception):
    """The file as a whole cannot be read: nothing of it is analyzed."""


def _rows(path: Path, required, columns):
    """(line number, {field: cell}) for every non blank row. Columns are found by name, one header per field."""
    with open(path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            raise CatalogError(f"{path.name} is empty")
        at: dict[str, int] = {}
        for index, name in enumerate(header):
            for target, aliases in columns.items():
                if header_key(name) in aliases:
                    if target in at:
                        raise CatalogError(f"{path.name} has two columns for {target}: which one is meant is not a guess to make")
                    at[target] = index
        missing = [f for f in required if f not in at]
        if missing:
            raise CatalogError(f"{path.name} has no column for: {', '.join(missing)}")
        try:
            for cells in reader:
                if any(c.strip() for c in cells):
                    yield reader.line_num, {f: cells[i].strip() if i < len(cells) else "" for f, i in at.items()}
        except UnicodeDecodeError:
            raise CatalogError(f"{path.name} is not UTF-8") from None


def load_demand(path: Path) -> dict[str, Demand]:
    """item_id -> demand. A row that cannot be read gives that listing no figure, and its lines say so."""
    columns = {"item_id": {"itemid"}, "monthly_sales": {"monthlysales"}, "sellers": {"sellers"}}
    out: dict[str, Demand] = {}
    for _, row in _rows(path, tuple(columns), columns):
        if row["monthly_sales"].isdigit() and row["sellers"].isdigit():
            out[row["item_id"]] = Demand(int(row["monthly_sales"]), int(row["sellers"]))
    return out


def _weight(text: str) -> Decimal | None:
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() and 0 < value <= 2000 else None


def _dims(text: str) -> tuple[Decimal, Decimal, Decimal] | None:
    parts = [_weight(p) for p in re.split(r"\s*[xX]\s*", text.strip())]
    return tuple(parts) if len(parts) == 3 and all(parts) else None


@dataclass
class Candidate:
    line: WholesaleLine
    supply: Supply | None = None
    barcode_problem: str = ""      # a broken barcode: the row may still be offered for review from its title
    lookup_gtin: str = ""          # the GTIN searched for, the unit's when the supplier gave a case code
    via_case: bool = False
    hazmat: str = ""
    reasons: list[str] = field(default_factory=list)


def prepare(run: WholesaleRun, line_no: int, row: dict[str, str], policy: Policy, seen: dict) -> Candidate:
    """Everything the row itself settles. A candidate with reasons never reaches the marketplace."""
    title, brand = row["title"], row["brand"]
    line = WholesaleLine(
        run=run, line_no=line_no, supplier_sku=row.get("supplier_sku", "")[:200], brand=brand[:200], title=title,
        barcode_raw=row["barcode"][:100], pack_raw=row["pack"][:100], category=row.get("category", "")[:80],
    )
    out = Candidate(line, hazmat=row.get("hazmat", ""))
    if not title:
        out.reasons.append("no title")

    barcode = parse_barcode(row["barcode"])
    line.gtin = barcode.gtin14
    if barcode.gtin14:
        unit = unit_gtin_of_case(barcode.gtin14)
        out.lookup_gtin, out.via_case = unit or barcode.gtin14, bool(unit)
    elif not barcode.missing:
        out.barcode_problem = barcode.problem

    pack = parse_pack(row["pack"])
    if pack.problem:
        out.reasons.append(pack.problem)
    else:
        line.units_per_case = pack.units
    try:
        line.case_cost_cents = parse_cost_cents(row["case_cost"])
    except RowRejected:
        line.case_cost_cents = None
    if not line.case_cost_cents:
        out.reasons.append(f"case cost '{row['case_cost']}' is not a positive amount")
    weight = _weight(row["weight_lb"])
    if weight is None:
        out.reasons.append("no usable unit weight, so the fulfillment fee cannot be computed")

    out.reasons.extend(policy.restrictions(brand, line.category, out.hazmat, title))

    if barcode.gtin14 and pack.units:
        first = seen.setdefault((barcode.gtin14, pack.units), line_no)
        if first != line_no:
            out.reasons.append(f"same barcode and pack size as line {first}")
    if not out.reasons:
        out.supply = Supply(line.case_cost_cents, line.units_per_case, weight, _dims(row.get("dims_in", "")))
    return out


def _listing_categories(item: dict) -> list[str]:
    categories = (item.get("properties") or {}).get("categories") or []
    return [c for c in (*categories, item.get("productType")) if isinstance(c, str) and c]


def _price_cents(item: dict) -> int | None:
    price = item.get("price") or {}
    if price.get("currency") != "USD":
        return None
    try:
        cents = parse_cost_cents(str(price.get("amount") or ""))
    except RowRejected:
        return None
    return cents or None


def judge(found: Candidate, match: Match, demand: dict[str, Demand], policy: Policy, fees: FeeTable) -> WholesaleLine:
    """Turn one matched (or unmatched) candidate into its stored line."""
    line, problem = found.line, [found.barcode_problem] if found.barcode_problem else []
    if match.kind == "none":
        line.status, line.reasons = WholesaleLine.Status.EXCLUDED, [*problem, match.reason]
        return line
    item = match.item
    line.match_score, line.title_pair = match.score, match.title_pair
    line.match_kind = "" if match.kind == "review" else match.kind
    line.item_id, line.item_title = str(item.get("itemId", ""))[:40], str(item.get("title", ""))
    line.item_brand, line.listing_pack = str(item.get("brand", ""))[:200], match.listing_pack

    reasons: list[str] = []
    listed = _listing_categories(item)
    blocked = next((b for b in (policy.category_blocked(c) for c in listed) if b), "")
    if blocked:
        reasons.append(f"the listing is in a {blocked}")
    category, known = fees.category(*listed, line.category)
    if not known:
        line.warnings = [f"no listed category is in the fee table: the '{category}' referral rate is used"]
    line.category = category
    price = _price_cents(item)
    ours = read_title(line.title, line.brand).pack  # a supplier's unit may itself be a multipack
    per_listing, left = divmod(match.listing_pack, ours)
    if price is None:
        reasons.append("the listing shows no USD price")
    elif left or not per_listing:
        reasons.append(f"a listing of {match.listing_pack} cannot be made up from units of {ours}")
    else:
        result = evaluate(
            found.supply, price, category, per_listing, demand.get(line.item_id), policy, fees,
            hazmat=found.hazmat.strip().lower() in HAZMAT_YES,
        )
        for name in (
            "price_cents", "landed_cents", "referral_cents", "fulfillment_cents", "profit_cents", "roi", "cash_at_risk_cents",
            "units_to_sell", "months_of_cover", "months_to_recover",
        ):
            setattr(line, name, getattr(result, name))
        reasons.extend(result.reasons)

    held = []
    if match.kind == "review":
        held.append(match.reason)
    if policy.hazmat_unstated(found.hazmat):
        held.append(WholesaleLine.HAZMAT_UNSTATED)
    if match.kind == "review":
        line.status, line.review_reason, line.held_reasons = WholesaleLine.Status.REVIEW, "; ".join(held), reasons
    elif reasons:
        line.status, line.reasons = WholesaleLine.Status.EXCLUDED, [*problem, *reasons]
    elif held:
        line.status, line.review_reason = WholesaleLine.Status.REVIEW, "; ".join(held)
    else:
        line.status = WholesaleLine.Status.SHORTLIST
    return line


def _process(candidates: list[Candidate], lookups: Lookups, demand, policy, fees) -> list[WholesaleLine]:
    live = [c for c in candidates if not c.reasons]
    by_barcode = lookups.many([search_params(c.lookup_gtin) for c in live if c.lookup_gtin])

    def barcode_items(c: Candidate) -> list[dict]:
        return by_barcode[lookups.key(search_params(c.lookup_gtin))] if c.lookup_gtin else []

    def query(c: Candidate) -> dict[str, str]:
        words = c.line.title if c.line.brand.lower() in c.line.title.lower() else f"{c.line.brand} {c.line.title}"
        return {"query": " ".join(words.split()).lower()[:200]}

    by_title = lookups.many([query(c) for c in live if not barcode_items(c)])
    lines = []
    for c in candidates:
        if c.reasons:
            c.line.status = WholesaleLine.Status.EXCLUDED
            c.line.reasons = [*([c.barcode_problem] if c.barcode_problem else []), *c.reasons]
            lines.append(c.line)
            continue
        ours = read_title(c.line.title, c.line.brand)
        items = barcode_items(c)
        if items:
            match = match_by_gtin(ours, items, c.via_case)
        else:
            match = match_by_title(ours, by_title[lookups.key(query(c))], c.barcode_problem, barcode_missed=bool(c.lookup_gtin))
        lines.append(judge(c, match, demand, policy, fees))
    return lines


def analyze(
    catalog: str | Path, demand_file: str | Path, lookups: Lookups, policy: Policy, fees: FeeTable,
    batch_size: int = 1000, progress=None,
) -> WholesaleRun:
    catalog = Path(catalog)
    started = time.monotonic()
    run = WholesaleRun.objects.create(source_ref=catalog.name, fee_version=fees.version, policy=policy.raw)
    client = lookups.client
    try:
        demand = load_demand(Path(demand_file))
        rows = _rows(catalog, REQUIRED, COLUMNS)
        seen: dict = {}
        counts: Counter = Counter()
        while chunk := list(islice(rows, batch_size)):
            candidates = [prepare(run, line_no, row, policy, seen) for line_no, row in chunk]
            lines = _process(candidates, lookups, demand, policy, fees)
            WholesaleLine.objects.bulk_create(lines, batch_size=batch_size)
            run.rows_read += len(lines)
            run.save(update_fields=["rows_read"])  # a long run shows how far it is
            counts.update(line.status for line in lines)
            counts.update(f"match_{line.match_kind}" for line in lines if line.match_kind)
            counts["no_request_needed"] += sum(1 for c in candidates if c.reasons)
            if progress:
                progress(run.rows_read)
        run.status = WholesaleRun.Status.SUCCEEDED
    except Exception as exc:
        run.status, run.error = WholesaleRun.Status.FAILED, f"{type(exc).__name__}: {exc}"[:2000]
        raise
    finally:
        run.finished_at = timezone.now()
        run.stats = {
            **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in client.stats.items()},
            "cache_hits": lookups.cache_hits,
            "seconds": round(time.monotonic() - started, 1),
        }
        if run.status == WholesaleRun.Status.SUCCEEDED:
            run.stats["lines"] = dict(counts)
        run.save()
    return run
