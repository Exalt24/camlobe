import os

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalog import month_report, smartsheet


class Command(BaseCommand):
    help = "Write one month's figures per supplier into a Smartsheet sheet (last month unless --month is given). Running it again changes only what differs."

    def add_arguments(self, parser):
        parser.add_argument("--month", help="for example 2026-11")
        parser.add_argument("--sheet-id", default=os.environ.get("SMARTSHEET_SHEET_ID", ""))
        parser.add_argument("--dry-run", action="store_true", help="print the figures and send nothing")

    def handle(self, *args, **opts):
        month = opts["month"] or month_report.previous_month(timezone.now().date())
        try:
            records = month_report.build(month)
        except ValueError as exc:
            raise CommandError(str(exc))
        if not records:
            raise CommandError("no suppliers yet: run a feed first (python manage.py run_demo)")
        if opts["dry_run"]:
            self.stdout.write(" | ".join(records[0]))
            for record in records:
                self.stdout.write(" | ".join(str(v) for v in record.values()))
            return
        if not opts["sheet_id"]:
            raise CommandError("no sheet: pass --sheet-id or set SMARTSHEET_SHEET_ID")
        try:
            client = smartsheet.SmartsheetClient(
                os.environ.get("SMARTSHEET_TOKEN", ""),
                base_url=os.environ.get("SMARTSHEET_BASE_URL", smartsheet.DEFAULT_BASE_URL),
            )
            done = smartsheet.publish(client, opts["sheet_id"], records)
        except smartsheet.SmartsheetError as exc:
            raise CommandError(str(exc))
        self.stdout.write(f"{month}: {done.added} rows added, {done.updated} updated, {done.unchanged} already right")
