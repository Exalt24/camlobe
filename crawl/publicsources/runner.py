"""One scheduled pass: every source in sources.json crawled by its own `scrapy crawl`, then the health check.

python -m publicsources.runner [--sources sources.json] [--data-dir data]

Exit code 0 only when every crawl exited cleanly and the health check passed. Cron or the systemd timer calls this.
"""
import argparse
import json
import os
import subprocess
import sys

from . import healthcheck

CRAWL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def crawl_command(source):
    cmd = [sys.executable, "-m", "scrapy", "crawl", source["spider"], "-a", f"url={source['url']}"]
    for key, value in source.get("args", {}).items():
        cmd += ["-a", f"{key}={value}"]
    for key, value in source.get("settings", {}).items():
        cmd += ["-s", f"{key}={value}"]
    return cmd


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default=os.path.join(CRAWL_DIR, "sources.json"))
    ap.add_argument("--data-dir", default=os.environ.get("CRAWL_DATA_DIR", os.path.join(CRAWL_DIR, "data")))
    args = ap.parse_args(argv)
    with open(args.sources, encoding="utf-8") as fh:
        sources = json.load(fh)["sources"]
    env = {**os.environ, "CRAWL_DATA_DIR": args.data_dir}
    failed = 0
    for source in sources:
        done = subprocess.run(crawl_command(source), cwd=CRAWL_DIR, env=env)
        print(f"{source['spider']} {source['url']} exit {done.returncode}", flush=True)
        failed += done.returncode != 0
    health = healthcheck.main(["--data-dir", args.data_dir, "--sources", args.sources])
    return 1 if failed or health else 0


if __name__ == "__main__":
    sys.exit(main())
