import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin


class Command(BaseCommand):
    help = "Serve a local stand-in for Walmart's token and item search endpoints, and with --wfs the WFS reads too."

    def add_arguments(self, parser):
        parser.add_argument("marketplace", nargs="?", help="marketplace.json written by wholesale_demo")
        parser.add_argument("--wfs", help="wfs.json written by wfs_demo")
        parser.add_argument("--port", type=int, default=8765)
        parser.add_argument("--per-minute", type=float, default=200, help="item search limit (the documented default is 200)")
        parser.add_argument("--fail-every", type=int, default=0, help="answer every Nth search with a 503")

    def handle(self, *args, **opts):
        try:
            items = json.loads(Path(opts["marketplace"]).read_text(encoding="utf-8")) if opts["marketplace"] else []
            wfs = json.loads(Path(opts["wfs"]).read_text(encoding="utf-8")) if opts["wfs"] else None
            standin = Standin(
                items, per_minute=opts["per_minute"], port=opts["port"], fail_every=opts["fail_every"], wfs=wfs
            )
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc))
        self.stdout.write(f"stand-in at {standin.url}  WALMART_CLIENT_ID={CLIENT_ID}  WALMART_CLIENT_SECRET={CLIENT_SECRET}")
        self.stdout.flush()
        try:
            standin.server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            standin.server.server_close()
