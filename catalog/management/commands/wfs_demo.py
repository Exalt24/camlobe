import json
from datetime import datetime, timezone

from django.core.management.base import BaseCommand

from catalog.demo import wfs as sample
from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.wholesale.wfs import read_wfs
from catalog.wholesale.wfs_client import WfsClient

ACCOUNT = "sample data"  # a fixed name: the stand-in's port changes every run, and a rerun must find its own rows


class Command(BaseCommand):
    help = (
        "Generate sample WFS shipments, stock, a reconciliation report and a lot sheet, serve them from the local stand-in, "
        "and read them twice. The alerts are at /wholesale/alerts/."
    )

    def add_arguments(self, parser):
        parser.add_argument("--out", default="demo-data/wfs")

    def handle(self, *args, **opts):
        today = datetime.now(timezone.utc).date()
        paths, _ = sample.generate(opts["out"], today)
        data = json.loads(paths["wfs.json"].read_text(encoding="utf-8"))
        standin = Standin([], wfs=data, per_minute=60000).start()
        try:
            for number in (1, 2):
                client = WfsClient(CLIENT_ID, CLIENT_SECRET, standin.url)
                read = read_wfs(client, today=today, lots_path=paths["lots.csv"], account=ACCOUNT)
                c = read.counts
                self.stdout.write(
                    f"read {number}: {c.new} new, {c.changed} changed, {c.reopened} reopened, {c.cleared} cleared "
                    f"({read.shipments} shipments, {read.skus} SKUs, {client.stats['read_requests']} reads)"
                )
                if number == 1:
                    for p in read.problems:
                        self.stdout.write(f"  {p.kind:9} {p.sku:13} {p.units:>3}  {p.message}")
        finally:
            standin.close()
