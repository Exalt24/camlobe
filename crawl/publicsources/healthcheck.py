"""Reads the run summaries and says whether the crawl can be trusted. Exits 1 and appends one line to alerts.log per problem.

python -m publicsources.healthcheck [--data-dir data] [--sources sources.json] [--max-age-hours 26]
"""
import argparse
import glob
import json
import os
import sys
from datetime import datetime, timedelta, timezone

REJECTED_SHARE_LIMIT = 0.5


def latest_runs(runs_dir):
    """The newest summary for each (spider, url)."""
    latest = {}
    for path in sorted(glob.glob(os.path.join(runs_dir, "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                run = json.load(fh)
        except (OSError, ValueError):
            continue
        key = (run.get("spider"), run.get("url"))
        if key not in latest or run["finished"] >= latest[key]["finished"]:
            latest[key] = run
    return latest


def problems_for(run, now, max_age):
    """Every reason one run is not healthy, as (code, detail) pairs."""
    found = []
    finished = datetime.strptime(run["finished"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if now - finished > max_age:
        found.append(("STALE", f"last run finished {run['finished']}"))
    if run["blocked"] or run["finish_reason"] == "blocked":
        found.append(("BLOCKED", "the site refused the crawler; it was not tried again"))
    elif run["finish_reason"] != "finished":
        found.append(("FAILED", f"finish_reason={run['finish_reason']}"))
    if run["parsed"] == 0:
        found.append(("EMPTY", f"nothing parsed from {run['pages']} page(s)"))
    elif run["rejected"] / run["parsed"] > REJECTED_SHARE_LIMIT:
        found.append(("LAYOUT", f"{run['rejected']} of {run['parsed']} rows rejected: {run['rejected_reasons']}"))
    if run["layout_suspect_pages"]:
        found.append(("LAYOUT", f"{run['layout_suspect_pages']} page(s) matched no known layout"))
    if run["log_errors"] and run["parsed"] and not any(c in ("FAILED", "BLOCKED") for c, _ in found):
        found.append(("ERRORS", f"{run['log_errors']} error line(s) in the log"))
    return found


def expected_sources(path):
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [(s["spider"], s["url"]) for s in json.load(fh)["sources"]]


def check(data_dir, sources_path=None, max_age_hours=26, now=None):
    """Returns the alert lines. Empty means healthy."""
    now = now or datetime.now(timezone.utc)
    max_age = timedelta(hours=max_age_hours)
    latest = latest_runs(os.path.join(data_dir, "runs"))
    wanted = expected_sources(sources_path) or sorted(latest)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    alerts = []
    for spider, url in wanted:
        run = latest.get((spider, url))
        if run is None:
            alerts.append(f"{stamp} ALERT {spider} {url} NO-RUN no summary file: it has never run, or died before it could write one")
            continue
        for code, detail in problems_for(run, now, max_age):
            alerts.append(f"{stamp} ALERT {spider} {url} {code} {detail}")
    return alerts


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("CRAWL_DATA_DIR", "data"))
    ap.add_argument("--sources", default="sources.json")
    ap.add_argument("--max-age-hours", type=float, default=26)
    args = ap.parse_args(argv)
    alerts = check(args.data_dir, args.sources, args.max_age_hours)
    if not alerts:
        print("HEALTHY: every source ran, parsed rows and finished.")
        return 0
    os.makedirs(args.data_dir, exist_ok=True)
    with open(os.path.join(args.data_dir, "alerts.log"), "a", encoding="utf-8") as fh:
        fh.write("\n".join(alerts) + "\n")
    print("\n".join(alerts), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
