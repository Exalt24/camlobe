import csv
import os
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from catalog.wholesale.llm import DEFAULT_BASE_URL, DEFAULT_MODEL, AdjudicatorError, GeminiAdjudicator, Pair

EVALSET = Path(__file__).resolve().parents[2] / "wholesale" / "evalset.csv"


def load_pairs(path: Path = EVALSET) -> list[tuple[str, Pair]]:
    with open(path, encoding="utf-8", newline="") as handle:
        return [
            (r["label"], Pair(r["supplier_brand"], r["supplier_title"], r["listing_brand"], r["listing_title"]))
            for r in csv.DictReader(handle)
        ]


class Command(BaseCommand):
    help = "Score the model on the labelled title pairs and print every miss. The key comes from GEMINI_API_KEY."

    def add_arguments(self, parser):
        parser.add_argument("--model", default=DEFAULT_MODEL)
        parser.add_argument("--base-url", default=os.environ.get("GEMINI_BASE_URL", DEFAULT_BASE_URL))
        parser.add_argument("--min-interval", type=float, default=0.0, help="seconds between calls, for a per-minute limit")

    def handle(self, *args, **opts):
        pairs = load_pairs()
        started = time.monotonic()
        try:
            model = GeminiAdjudicator(
                os.environ.get("GEMINI_API_KEY", ""), opts["model"], opts["base_url"], min_interval=opts["min_interval"]
            )
            results = [(label, pair, model.judge(pair)) for label, pair in pairs]
        except AdjudicatorError as exc:
            raise CommandError(str(exc))
        table = {(label, v): 0 for label in ("same", "different") for v in ("same", "different", "unsure")}
        for label, _, answer in results:
            table[label, answer.verdict] += 1
        correct = table["same", "same"] + table["different", "different"]
        unsure = table["same", "unsure"] + table["different", "unsure"]
        said_same = table["same", "same"] + table["different", "same"]
        labelled_same = sum(table["same", v] for v in ("same", "different", "unsure"))
        self.stdout.write(
            f"model {opts['model']}: {len(results)} pairs, {model.calls} calls, {time.monotonic() - started:.0f} s, "
            f"{sum(not a.valid for _, _, a in results)} answers broke the schema"
        )
        for label in ("same", "different"):
            self.stdout.write(
                f"  labelled {label:9}: said same={table[label, 'same']} different={table[label, 'different']} unsure={table[label, 'unsure']}"
            )
        self.stdout.write(f"  correct {correct} of {len(results)}, unsure {unsure}, wrong {len(results) - correct - unsure}")
        if said_same:
            self.stdout.write(f"  precision of 'same' {table['same', 'same']}/{said_same}, recall {table['same', 'same']}/{labelled_same}")
        for label, pair, answer in results:
            if answer.verdict != label:
                self.stdout.write(f"  miss: labelled {label}, said {answer.verdict}: {pair.supplier_title} | {pair.listing_title} ({answer.reason})")
