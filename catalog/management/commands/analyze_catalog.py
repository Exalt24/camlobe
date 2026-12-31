import os
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from catalog.wholesale.fees import DEFAULT_TABLE, FeeTable
from catalog.wholesale.lookups import Lookups
from catalog.wholesale.pipeline import CatalogError, analyze
from catalog.wholesale.policy import SAMPLE, Policy
from catalog.wholesale.walmart import DEFAULT_BASE_URL, WalmartClient, WalmartError


class Command(BaseCommand):
    help = (
        "Analyze one supplier catalog CSV against the marketplace: shortlist, review and excluded lines with reasons. Nothing is "
        "bought or approved here. Credentials come from WALMART_CLIENT_ID and WALMART_CLIENT_SECRET, never the command line."
    )

    def add_arguments(self, parser):
        parser.add_argument("catalog", help="the supplier's CSV")
        parser.add_argument("--demand", required=True, help="CSV of item_id, monthly_sales, sellers")
        parser.add_argument("--policy", default=str(SAMPLE), help="JSON buying rules (default: the sample values)")
        parser.add_argument("--fees", default=DEFAULT_TABLE, help="name of a fee table version")
        parser.add_argument("--base-url", default=os.environ.get("WALMART_BASE_URL", DEFAULT_BASE_URL))
        parser.add_argument("--batch-size", type=int, default=1000)
        parser.add_argument("--cache-hours", type=float, default=24, help="how old a stored lookup may be")

    def handle(self, *args, **opts):
        try:
            client = WalmartClient(
                os.environ.get("WALMART_CLIENT_ID", ""), os.environ.get("WALMART_CLIENT_SECRET", ""), opts["base_url"]
            )
            run = analyze(
                opts["catalog"], opts["demand"], Lookups(client, timedelta(hours=opts["cache_hours"])),
                Policy.load(opts["policy"]), FeeTable.load(opts["fees"]), batch_size=opts["batch_size"],
            )
        except (CatalogError, WalmartError, OSError, ValueError, KeyError) as exc:
            raise CommandError(str(exc))
        lines = run.stats["lines"]
        self.stdout.write(
            f"run {run.pk}: {run.rows_read} rows, shortlist={lines.get('shortlist', 0)} review={lines.get('review', 0)} "
            f"excluded={lines.get('excluded', 0)}"
        )
        self.stdout.write(
            f"requests: token={run.stats['token_requests']} search={run.stats['search_requests']} cache_hits={run.stats['cache_hits']} "
            f"throttled={run.stats['throttled']} seconds={run.stats['seconds']}"
        )
