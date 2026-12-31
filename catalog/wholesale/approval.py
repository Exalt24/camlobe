"""The only ways a line moves after the analysis, each by a named person: say whether a reviewed listing is the product,
approve a shortlisted line, take an approval back. The purchase list is the approved lines and nothing else."""
from __future__ import annotations

import csv
import io

from django.db import transaction
from django.utils import timezone

from ..models import WholesaleLine, WholesaleRun
from .economics import money


class NotAllowed(Exception):
    """The line is not in a state this action applies to (someone else may have acted on it first)."""


def _locked(line_id: int) -> WholesaleLine:
    return WholesaleLine.objects.select_for_update().get(pk=line_id)


@transaction.atomic
def decide(line_id: int, user, same: bool) -> WholesaleLine:
    """A person's answer on a line held for review. A yes shortlists it only when its numbers pass.

    The question depends on why the line is held: whether the listing is the product, whether the item is safe to ship
    (the supplier left the hazmat flag blank and the match itself is not in doubt), or both at once."""
    line = _locked(line_id)
    if line.status != WholesaleLine.Status.REVIEW:
        raise NotAllowed("this line is not waiting for review")
    line.decided_by, line.decided_at = user, timezone.now()
    if not same:
        if line.match_kind:
            why = "a person said the item is hazmat"
        elif line.hazmat_open:
            why = "a person did not confirm both the product and that it is not hazmat"
        else:
            why = "a person said the listing is a different product"
        line.status, line.reasons = WholesaleLine.Status.EXCLUDED, [why]
    else:
        line.match_kind = line.match_kind or "confirmed"
        line.status = WholesaleLine.Status.EXCLUDED if line.held_reasons else WholesaleLine.Status.SHORTLIST
        line.reasons = list(line.held_reasons)
    line.save()
    return line


@transaction.atomic
def approve(line_id: int, user) -> WholesaleLine:
    line = _locked(line_id)
    if line.status != WholesaleLine.Status.SHORTLIST:
        raise NotAllowed("only a shortlisted line can be approved")
    if line.approved_at is None:  # approving twice keeps the first name and time
        line.approved_by, line.approved_at = user, timezone.now()
        line.save(update_fields=["approved_by", "approved_at"])
    return line


@transaction.atomic
def withdraw(line_id: int) -> WholesaleLine:
    line = _locked(line_id)
    if line.approved_at is None:
        raise NotAllowed("this line is not approved")
    line.approved_by = line.approved_at = None
    line.save(update_fields=["approved_by", "approved_at"])
    return line


def _cell(value) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula, and these texts come from a supplier."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def purchase_list(run: WholesaleRun) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["supplier_sku", "title", "gtin", "units_per_case", "case_cost", "cash_at_risk", "item_id", "approved_by", "approved_at"])
    approved = run.lines.filter(approved_at__isnull=False).select_related("approved_by").order_by("line_no")
    for line in approved:
        writer.writerow(
            [_cell(v) for v in (
                line.supplier_sku, line.title, line.gtin, line.units_per_case, money(line.case_cost_cents),
                money(line.cash_at_risk_cents), line.item_id, line.approved_by.get_username(), line.approved_at.isoformat(timespec="seconds"),
            )]
        )
    return out.getvalue()
