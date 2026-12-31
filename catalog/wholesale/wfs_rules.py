"""What counts as a problem. Pure functions over what was read: no network, no database, no clock of their own.

The expiry cut-offs are Walmart's ("WFS shipping plans: Prepare and pack items", read 2027-01-01): a perishable is not
received within 60 days of its date and is removed from inventory within 30, without reimbursement.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta

from .alerts import Problem
from .lots import Lot
from .wfs_client import Movement, Shipment, ShipmentItem, Stock

NOT_RECEIVED_DAYS = 60
REMOVED_DAYS = 30
EXPIRY_DAYS = 90  # a month of notice before the first cut-off
SALES_DAYS_ALLOWED = 2  # orders shipped since the report's midnight move the count on hand
MIN_GAP_ALLOWED = 2
CLOSED, CANCELLED = "CLOSED", "CANCELLED"


def _units(n: int) -> str:
    return f"{n} unit" if n == 1 else f"{n} units"


def report_day(today: date) -> date:
    """The last day the report can cover: it includes transactions up to midnight before."""
    return today - timedelta(days=1)


def _shipment_problems(shipments: list[Shipment], items: list[ShipmentItem]) -> tuple[list[Problem], dict]:
    status = {s.shipment_id: s.status for s in shipments}
    totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    for item in items:
        line = totals[(item.shipment_id, item.sku)]
        for index, value in enumerate((item.shipped, item.received, item.damaged)):
            line[index] += value
    out, closed = [], defaultdict(lambda: [0, 0])
    for (shipment_id, sku), (shipped, received, damaged) in totals.items():
        state = status.get(shipment_id)
        if state is None or state == CANCELLED:
            continue
        figures = {"shipped": shipped, "received": received, "damaged": damaged}
        said = f"{sku} on shipment {shipment_id}: {shipped} sent, {received} received, {damaged} damaged"

        def add(kind: str, units: int, end: str, action: str):
            out.append(Problem(
                kind=kind, sku=sku, shipment_id=shipment_id, units=units, figures=figures, message=f"{said}. {end}",
                action=action,
            ))

        if damaged:
            add("damaged", damaged, f"{_units(damaged)} arrived damaged.",
                f"Ask WFS for photos of the damage ({_units(damaged)} on shipment {shipment_id}) and file a claim if the stock "
                "left you in good condition. Check how it was packed before the next send.")
        if state != CLOSED:
            continue
        closed[sku][0] += shipped
        closed[sku][1] += received
        gap = shipped - received - damaged
        if gap > 0:
            add("short", gap, f"The shipment is closed with {_units(gap)} not accounted for.",
                f"Open a WFS case for shipment {shipment_id} with the packing list and proof of delivery, and ask for the "
                f"missing {_units(gap)} to be found or reimbursed.")
        elif gap < 0:
            add("over", -gap, f"The shipment is closed with {_units(-gap)} more than were sent.",
                f"Check the packing list for shipment {shipment_id}. If you did send {_units(-gap)} extra, correct your own "
                "count. If not, ask WFS which item the extra stock is.")
    return out, closed


def _expiry_problems(lots: list[Lot], stock: dict[str, Stock], today: date, window: int) -> list[Problem]:
    out = []
    for lot in lots:
        held = stock.get(lot.sku)
        days = (lot.expires - today).days
        if held is None or days > window:
            continue
        units = min(lot.units, held.on_hand + held.inbound)
        if units <= 0:
            continue
        on = lot.expires.isoformat()
        if days < 0:
            stage, action = 4, ("This stock has expired. Walmart removes it without reimbursement: create a removal order "
                                "now, or choose disposal.")
        elif days <= REMOVED_DAYS:
            stage, action = 3, (f"Walmart removes stock within {REMOVED_DAYS} days of expiry and does not reimburse it. Create a "
                                "removal order now if you want the units back.")
        elif days <= NOT_RECEIVED_DAYS:
            stage, action = 2, (f"Walmart will no longer receive units this close to expiry. Sell what is in stock before the "
                                f"{REMOVED_DAYS} day cut-off (a lower price helps) and hold back anything not yet sent.")
        else:
            stage, action = 1, (f"Sell it through before {(lot.expires - timedelta(days=REMOVED_DAYS)).isoformat()}, when Walmart "
                                "starts removing it, and send no more of this lot.")
        name = f"lot {lot.lot}" if lot.lot else "a lot without a number"
        out.append(Problem(
            kind="expiring", sku=lot.sku, lot=lot.lot, expires=on, units=units, stage=stage,
            figures={"expires": on, "lot_units": lot.units, "on_hand": held.on_hand, "inbound": held.inbound},
            message=(f"{lot.sku}, {name}, expires {on}. The lot sheet has {lot.units} units; {held.on_hand} are on hand and "
                     f"{held.inbound} inbound, so up to {units} are at risk."),
            action=action,
        ))
    return out


def _movement_problems(movements: list[Movement], stock: dict[str, Stock], closed: dict, today: date) -> list[Problem]:
    day = report_day(today)
    period = day.strftime("%Y-%m")
    out = []
    for m in movements:
        sku = m.sku

        def monthly(kind: str, units: int, message: str, action: str):
            out.append(Problem(
                kind=kind, sku=sku, period=period, units=units, figures={"units": units}, message=message, action=action
            ))

        lost = m.lost - m.found
        if lost > 0:
            monthly("lost", lost, f"{sku}: the {period} report shows {m.lost} lost and {m.found} found, {lost} still missing.",
                    f"Check the inventory log for {sku}, then file a lost inventory claim for {_units(lost)}.")
        if m.removed:
            monthly("damaged", m.removed,
                    f"{sku}: the {period} report shows {_units(m.removed)} removed as damaged, liquidated or expired.",
                    f"Open the inventory log for {sku} to see the reason for each removal, and claim any that were damaged "
                    "in the warehouse.")

        held = stock.get(sku)
        on_hand, moving = (held.on_hand, held.moving) if held else (0, 0)
        by_columns = m.start + m.received + m.found + m.undelivered - m.sold - m.lost - m.transferred - m.returned - m.removed
        unexplained = abs(by_columns - m.end)
        allowed = max(MIN_GAP_ALLOWED, math.ceil(SALES_DAYS_ALLOWED * m.sold / day.day))
        gap = abs((on_hand - moving) - m.end)
        units = max(gap if gap > allowed else 0, unexplained)
        if not units:
            continue
        sent, got = closed.get(sku, (0, 0))
        parts = []
        if sent:
            parts.append(f"Closed shipments read: {sent} sent, {got} received.")
        parts.append(f"The {period} report ends at {m.end} and the count on hand is {on_hand}.")
        if moving:
            parts.append(f"{moving} of those are moving between warehouses and were left out of the comparison.")
        if unexplained:
            parts.append(f"The report's own columns add to {by_columns}, not {m.end}.")
        out.append(Problem(
            kind="mismatch", sku=sku, units=units,
            figures={"shipped": sent, "received": got, "report_end": m.end, "on_hand": on_hand, "unexplained_in_report": unexplained},
            message=f"{sku}. " + " ".join(parts),
            action=(f"The report stops at midnight, so allow for today's orders and receipts first. If the gap of "
                    f"{_units(units)} is still unexplained, open a case with the inventory log attached."),
        ))
    return out


def find(
    shipments: list[Shipment], items: list[ShipmentItem], stock: list[Stock], movements: list[Movement], lots: list[Lot],
    today: date, expiry_days: int = EXPIRY_DAYS,
) -> list[Problem]:
    held = {s.sku: s for s in stock}
    out, closed = _shipment_problems(shipments, items)
    out += _expiry_problems(lots, held, today, expiry_days)
    out += _movement_problems(movements, held, closed, today)
    return out
