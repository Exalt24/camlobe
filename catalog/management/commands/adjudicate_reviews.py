import os

from django.core.management.base import BaseCommand, CommandError

from catalog.models import WholesaleRun
from catalog.wholesale.llm import DEFAULT_BASE_URL, DEFAULT_MODEL, AdjudicatorError, GeminiAdjudicator, adjudicate, pending


class Command(BaseCommand):
    help = (
        "Ask a model about one run's needs review title pairs and store its advice beside them. It changes no line's status. "
        "The key comes from GEMINI_API_KEY."
    )

    def add_arguments(self, parser):
        parser.add_argument("--run", type=int, help="run number (default: the latest)")
        parser.add_argument("--limit", type=int, default=20, help="how many pairs to ask about")
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--base-url", default=os.environ.get("GEMINI_BASE_URL", DEFAULT_BASE_URL))
        parser.add_argument("--min-interval", type=float, default=0.0, help="seconds between calls, for a per-minute limit")

    def handle(self, *args, **opts):
        run = WholesaleRun.objects.filter(pk=opts["run"]).first() if opts["run"] else WholesaleRun.objects.first()
        if not run:
            raise CommandError("no such run")
        try:
            model = GeminiAdjudicator(
                os.environ.get("GEMINI_API_KEY", ""), opts["model"], opts["base_url"], min_interval=opts["min_interval"]
            )
            counts = adjudicate(run, model, opts["limit"])
        except AdjudicatorError as exc:
            raise CommandError(f"{exc}. Verdicts already stored are kept: run it again for the rest.")
        self.stdout.write(
            f"run {run.pk}: asked {model.calls} times, same={counts['same']} different={counts['different']} unsure={counts['unsure']}, "
            f"{pending(run).count()} pairs still to ask"
        )
