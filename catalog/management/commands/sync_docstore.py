import random

from django.core.management.base import BaseCommand, CommandError

from catalog import docstore
from catalog.models import Part


class Command(BaseCommand):
    help = "Copy the catalog into MongoDB (one document per part), then optionally print the price spread report and time lookups with and without the index."

    def add_arguments(self, parser):
        parser.add_argument("--report", action="store_true", help="print the per brand price spread report and its explain plan")
        parser.add_argument("--bench", type=int, default=0, metavar="N", help="time N prefix lookups with the index and with a collection scan")
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **opts):
        if not Part.objects.exists():
            raise CommandError("no parts yet: run the pipeline first (python manage.py run_demo)")
        try:
            db = docstore.get_db()
            db.command("ping")
        except Exception as exc:
            raise CommandError(f"MongoDB is not reachable at {docstore.MONGO_URI}: docker compose up -d --wait mongo ({exc.__class__.__name__})")
        result = docstore.sync_parts(db)
        self.stdout.write(
            f"synced {result.seen} parts in {result.seconds} s: inserted {result.inserted}, modified {result.modified}, unchanged {result.unchanged}"
        )
        if opts["report"]:
            rows = docstore.spread_report(db)
            self.stdout.write("brand, parts compared, total spread in cents, largest spread in cents")
            for r in rows:
                self.stdout.write(f"  {r['brand']}: {r['parts_compared']}, {r['total_spread_cents']}, {r['max_spread_cents']}")
            plan = docstore.explain_aggregate(db, docstore._spread_report_pipeline())
            self.stdout.write(
                f"report plan: {' > '.join(plan['stages'])}, index {plan['index']}, keys {plan['keys_examined']}, documents examined {plan['docs_examined']}, returned {plan['returned']}"
            )
        if opts["bench"]:
            rng = random.Random(opts["seed"])
            picked = rng.sample(list(Part.objects.values_list("brand", "number_norm")), min(opts["bench"], Part.objects.count()))
            queries = [(brand, number[:6]) for brand, number in picked]
            total = db["parts"].count_documents({})
            with_index = docstore.time_lookups(db, queries, hint=docstore.INDEX_BRAND_NUMBER)
            scan = docstore.time_lookups(db, queries, hint={"$natural": 1})
            sample_filter = {"brand": queries[0][0], "number_norm": {"$regex": f"^{queries[0][1]}"}}
            plan_i = docstore.explain_find(db, sample_filter, hint=docstore.INDEX_BRAND_NUMBER)
            plan_s = docstore.explain_find(db, sample_filter, hint={"$natural": 1})
            self.stdout.write(f"{len(queries)} brand plus number prefix lookups over {total} documents (best of 3 per lookup)")
            self.stdout.write(f"  with {docstore.INDEX_BRAND_NUMBER}: median {with_index['median_ms']} ms, p95 {with_index['p95_ms']} ms; one lookup examined {plan_i['docs_examined']} documents ({' > '.join(plan_i['stages'])})")
            self.stdout.write(f"  collection scan:        median {scan['median_ms']} ms, p95 {scan['p95_ms']} ms; one lookup examined {plan_s['docs_examined']} documents ({' > '.join(plan_s['stages'])})")
