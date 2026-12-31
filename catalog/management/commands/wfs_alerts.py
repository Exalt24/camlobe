import os
from datetime import date, datetime, timezone

from django.core.management.base import BaseCommand, CommandError

from catalog.wholesale.lots import LotSheetError
from catalog.wholesale.walmart import DEFAULT_BASE_URL, WalmartError
from catalog.wholesale.wfs import SINCE_DAYS, read_wfs
from catalog.wholesale.wfs_client import WfsClient
from catalog.wholesale.wfs_rules import EXPIRY_DAYS


class Command(BaseCommand):
    help = (
        "Read WFS shipments, stock and this month's reconciliation report and store the alerts. It changes nothing at Walmart. "
        "Credentials come from WALMART_CLIENT_ID and WALMART_CLIENT_SECRET, never the command line."
    )

    def add_arguments(self, parser):
        parser.add_argument("--lots", help="CSV of sku, lot, expires (YYYY-MM-DD), units; without it expiry is not checked")
        parser.add_argument("--expiry-days", type=int, default=EXPIRY_DAYS, help="alert on stock expiring within this many days")
        parser.add_argument("--since-days", type=int, default=SINCE_DAYS, help="read shipments created in this many days")
        parser.add_argument("--base-url", default=os.environ.get("WALMART_BASE_URL", DEFAULT_BASE_URL))
        parser.add_argument("--today", help="judge as of this date (YYYY-MM-DD), default today in UTC")

    def handle(self, *args, **opts):
        try:
            today = date.fromisoformat(opts["today"]) if opts["today"] else datetime.now(timezone.utc).date()
            client = WfsClient(
                os.environ.get("WALMART_CLIENT_ID", ""), os.environ.get("WALMART_CLIENT_SECRET", ""), opts["base_url"]
            )
            read = read_wfs(
                client, today=today, lots_path=opts["lots"], since_days=opts["since_days"], expiry_days=opts["expiry_days"]
            )
        except (WalmartError, LotSheetError, OSError, ValueError) as exc:
            raise CommandError(str(exc))
        c = read.counts
        self.stdout.write(
            f"{read.shipments} shipments, {read.skus} SKUs: {c.new} new, {c.changed} changed, {c.reopened} reopened, "
            f"{c.cleared} cleared"
        )
        if not opts["lots"]:
            self.stdout.write("expiry was not checked: no --lots sheet was given")
