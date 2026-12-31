import csv
import time

from django.core.management.base import BaseCommand

from catalog.demo import wholesale
from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.models import MarketLookup, WholesaleLine
from catalog.wholesale.fees import FeeTable
from catalog.wholesale.lookups import Lookups
from catalog.wholesale.pipeline import analyze
from catalog.wholesale.policy import Policy
from catalog.wholesale.walmart import WalmartClient

# kinds whose barcode or pack is broken or unsure: none of them may be shortlisted without a person
NEVER_AUTOMATIC = {"other_barcode", "bad_check_digit", "scientific", "case_code", "multipack_listing", "bad_pack", "hazmat", "hazmat_blank"}


class Command(BaseCommand):
    help = (
        "Generate a made-up supplier catalog and marketplace, run the analyzer against a local stand-in of Walmart's API, and "
        "check every automatic match against the generator's truth file."
    )

    def add_arguments(self, parser):
        parser.add_argument("--rows", type=int, default=2000)
        parser.add_argument("--out", default="demo-data/wholesale")
        parser.add_argument("--per-minute", type=float, default=60000, help="the stand-in's item search limit (Walmart documents 200)")
        parser.add_argument("--keep-cache", action="store_true", help="do not clear stored lookups of earlier runs first")
        parser.add_argument("--repeat", action="store_true", help="analyze a second time to show what the cache saves")

    def handle(self, *args, **opts):
        started = time.monotonic()
        paths = wholesale.generate(opts["rows"], opts["out"])
        self.stdout.write(f"generated {opts['rows']} supplier rows in {time.monotonic() - started:.1f} s (made-up data)")
        standin = Standin.from_file(paths["marketplace.json"], per_minute=opts["per_minute"]).start()
        try:
            if not opts["keep_cache"]:
                MarketLookup.objects.filter(key__startswith=standin.url.split("//")[1] + "|").delete()
            passes = 2 if opts["repeat"] else 1
            for number in range(1, passes + 1):
                client = WalmartClient(CLIENT_ID, CLIENT_SECRET, standin.url)
                run = analyze(paths["supplier.csv"], paths["demand.csv"], Lookups(client), Policy.load(), FeeTable.load())
                self.report(number, run, paths["truth.csv"], opts["per_minute"])
        finally:
            standin.close()

    def report(self, number, run, truth_path, per_minute):
        stats, lines = run.stats, run.stats["lines"]
        with open(truth_path, encoding="utf-8", newline="") as handle:
            truth = {int(r["line_no"]): (r["kind"], r["item_id"]) for r in csv.DictReader(handle)}
        automatic = list(
            WholesaleLine.objects.filter(run=run, match_kind__in=("gtin", "title")).values_list("line_no", "item_id")
        )
        wrong = sum(1 for line_no, item_id in automatic if truth[line_no][1] != item_id)
        shortlisted = WholesaleLine.objects.filter(run=run, status="shortlist").values_list("line_no", flat=True)
        unsafe = sum(1 for line_no in shortlisted if truth[line_no][0] in NEVER_AUTOMATIC)
        self.stdout.write(f"\npass {number}: run {run.pk}, {run.rows_read} rows in {stats['seconds']} s, stand-in limit {per_minute:g}/min")
        self.stdout.write(
            f"  shortlist={lines.get('shortlist', 0)} review={lines.get('review', 0)} excluded={lines.get('excluded', 0)} "
            f"(settled from the supplier row alone: {lines.get('no_request_needed', 0)})"
        )
        self.stdout.write(
            f"  matched by barcode={lines.get('match_gtin', 0)} by title={lines.get('match_title', 0)}; "
            f"automatic matches that are wrong: {wrong} of {len(automatic)}; shortlisted rows with a planted fault: {unsafe}"
        )
        self.stdout.write(
            f"  API calls: token={stats['token_requests']} item search={stats['search_requests']} "
            f"(429={stats['throttled']}, retried={stats['retried']}, waited {stats['seconds_waited']} s), cache hits={stats['cache_hits']}"
        )
        if stats["search_requests"]:
            minutes = max(0.0, stats["search_requests"] - 200) / 200
            self.stdout.write(f"  at the documented 200 item searches a minute these calls take about {minutes:.0f} minutes")
