"""Background work. Each task is a command run by a worker: the ingest_feed feed run, and the WFS stock alert read."""
from __future__ import annotations

import logging

from celery import shared_task
from django.core.management import CommandError, call_command
from django.db import InterfaceError, OperationalError

log = logging.getLogger("catalog")
# What is worth running again: the database or the network dropped. A bad file or a bad mapping is not.
LOCKED = "another ingest of this source is running"   # the message ingest_feed gives when it loses the Postgres lock
TRANSIENT = (OperationalError, InterfaceError, ConnectionError, TimeoutError)


@shared_task(
    bind=True,
    name="catalog.ingest_feed",
    autoretry_for=TRANSIENT,
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def ingest_feed_task(self, supplier: str, source: dict) -> str:
    """Run one supplier feed. `source` holds the command's own options, for example {"file": "feeds/acme.csv"}.

    Another run of the same supplier holding the Postgres lock is not an error and not a retry: this one steps aside.
    The run resumes at its checkpoint, so a retry after a dropped connection repeats no finished work."""
    try:
        call_command("ingest_feed", supplier, **source)
    except CommandError as exc:
        if str(exc).startswith(LOCKED):
            log.info("ingest %s skipped: another run holds the lock", supplier)
            return "skipped: already running"
        raise
    return "done"


@shared_task(
    name="catalog.wfs_alerts",
    autoretry_for=TRANSIENT,
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def wfs_alerts_task(options: dict) -> str:
    """One WFS read. `options` holds the command's own options, for example {"lots": "feeds/lots.csv"}. Reading twice is safe:
    a problem is one row however often it is found. The client retries Walmart's own throttling and dropped connections."""
    call_command("wfs_alerts", **options)
    return "done"
