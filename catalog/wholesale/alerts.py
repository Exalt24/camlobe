"""Stored stock alerts: what one read found is merged into what is already there, and the two things a person does.

One problem is one row, keyed by account, kind, SKU, shipment, lot, expiry date and report month. A read updates the row it made before.
A handled row opens again only when the number at stake grows past what was handled, or it reaches a more urgent stage. A row that a read covered and no
longer found is marked cleared, never deleted, so the history of what was wrong stays.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from ..models import StockAlert


class NotAllowed(Exception):
    """The alert is not in a state this action applies to (a read or another person may have changed it)."""


@dataclass(frozen=True)
class Problem:
    kind: str
    sku: str
    units: int
    figures: dict
    message: str
    action: str
    shipment_id: str = ""
    lot: str = ""
    expires: str = ""  # part of what makes an expiry problem itself: one lot number can arrive with a later date
    period: str = ""  # the month of the report a figure came from: each month is its own problem
    stage: int = 0  # urgency, where the units alone do not show it

    @property
    def key(self) -> str:
        parts = [self.kind, self.sku, self.shipment_id, self.lot, self.expires, self.period]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


@dataclass
class Counts:
    new: int = 0
    changed: int = 0
    reopened: int = 0
    cleared: int = 0


@transaction.atomic
def sync(account: str, problems: list[Problem], covers: Callable[[StockAlert], bool]) -> Counts:
    """Merge one read's problems into the stored alerts of `account`. `covers(alert)` says whether this read looked at what
    the alert is about: only then does not finding it mean it is over."""
    found = {p.key: p for p in problems}
    if len(found) != len(problems):
        raise ValueError("one read named the same problem twice: its numbers must be added up first")
    stored = {a.key: a for a in StockAlert.objects.select_for_update().filter(account=account)}
    now, counts = timezone.now(), Counts()
    for key, p in found.items():
        alert = stored.get(key)
        if alert is None:
            StockAlert.objects.create(
                account=account, key=key, kind=p.kind, sku=p.sku[:200], shipment_id=p.shipment_id[:60], lot=p.lot[:100],
                period=p.period, stage=p.stage, units=p.units, figures=p.figures, message=p.message, action=p.action,
                first_seen=now, last_seen=now,
            )
            counts.new += 1
            continue
        if (alert.units, alert.figures) != (p.units, p.figures):
            counts.changed += 1
        grew = alert.handled_at is not None and (p.units > alert.handled_units or p.stage > alert.handled_stage)
        if grew:
            alert.handled_at = alert.handled_by = None
        if grew or (alert.cleared_at is not None and alert.handled_at is None):
            counts.reopened += 1
        alert.units, alert.stage, alert.figures, alert.message, alert.action = p.units, p.stage, p.figures, p.message, p.action
        alert.last_seen, alert.cleared_at = now, None
        alert.save()
    for key, alert in stored.items():
        if key not in found and alert.cleared_at is None and covers(alert):
            alert.cleared_at = now
            alert.save(update_fields=["cleared_at"])
            counts.cleared += 1
    return counts


def _locked(alert_id: int) -> StockAlert:
    return StockAlert.objects.select_for_update().get(pk=alert_id)


@transaction.atomic
def handle(alert_id: int, user, units_seen: int) -> StockAlert:
    """Mark an alert handled at the number the person was looking at."""
    alert = _locked(alert_id)
    if alert.cleared_at is not None:
        raise NotAllowed("this alert was cleared by a later read")
    if alert.handled_at is not None:  # handling twice keeps the first name and time
        return alert
    if alert.units != units_seen:
        raise NotAllowed("the number on this alert changed since the page was loaded")
    alert.handled_at, alert.handled_by = timezone.now(), user
    alert.handled_units, alert.handled_stage = alert.units, alert.stage
    alert.save(update_fields=["handled_at", "handled_by", "handled_units", "handled_stage"])
    return alert


@transaction.atomic
def reopen(alert_id: int) -> StockAlert:
    alert = _locked(alert_id)
    if alert.handled_at is None:
        raise NotAllowed("this alert is not marked handled")
    alert.handled_at = alert.handled_by = alert.handled_units = alert.handled_stage = None
    alert.save(update_fields=["handled_at", "handled_by", "handled_units", "handled_stage"])
    return alert
