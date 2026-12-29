"""Month-end figures per supplier, one record per supplier, ready to write to a sheet."""
from __future__ import annotations

import datetime as dt
import re

from django.db.models import Count, Q, Sum

from catalog.models import PartSource, PipelineRun, ReviewItem, Supplier


def month_bounds(month: str) -> tuple[dt.datetime, dt.datetime]:
    """"2026-11" to the UTC instants [first of that month, first of the next)."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", month or "")
    if not match or not 1 <= int(match[2]) <= 12:
        raise ValueError(f"month must look like 2026-11, got {month!r}")
    year, number = int(match[1]), int(match[2])
    start = dt.datetime(year, number, 1, tzinfo=dt.timezone.utc)
    end = dt.datetime(year + number // 12, number % 12 + 1, 1, tzinfo=dt.timezone.utc)
    return start, end


def previous_month(today: dt.date) -> str:
    return (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")


def build(month: str) -> list[dict]:
    start, end = month_bounds(month)
    records = []
    for supplier in Supplier.objects.order_by("code"):
        runs = PipelineRun.objects.filter(
            supplier=supplier, kind=PipelineRun.Kind.INGEST, started_at__gte=start, started_at__lt=end
        ).aggregate(
            total=Count("id"),
            failed=Count("id", filter=Q(status=PipelineRun.Status.FAILED)),
            partial=Count("id", filter=Q(status=PipelineRun.Status.PARTIAL)),
            read=Sum("rows_read", default=0),
            written=Sum("rows_written", default=0),
            rejected=Sum("rows_rejected", default=0),
        )
        listings = PartSource.objects.filter(supplier=supplier)
        opened = ReviewItem.objects.filter(supplier=supplier, created_at__gte=start, created_at__lt=end)
        records.append(
            {
                "Key": f"{month}|{supplier.code}",
                "Month": month,
                "Supplier": supplier.name,
                "Feed runs": runs["total"],
                "Failed runs": runs["failed"],
                "Partial runs": runs["partial"],
                "Rows read": runs["read"],
                "Rows written": runs["written"],
                "Rows rejected": runs["rejected"],
                "New listings": listings.filter(first_seen__gte=start, first_seen__lt=end).count(),
                "Delisted": listings.filter(delisted_at__gte=start, delisted_at__lt=end).count(),
                "Reviews opened": opened.count(),
                "Reviews still open": opened.filter(status=ReviewItem.Status.PENDING).count(),
            }
        )
    return records
