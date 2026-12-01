# LIFESPAN: permanent
"""Breaks the crawler on purpose, one edit at a time, in a temporary copy, and checks that the tests turn red.

python tests/mutation_controls.py            # all mutations
python tests/mutation_controls.py --list
python tests/mutation_controls.py NAME ...   # only these

A mutation the tests do not notice is a hole in the tests, and the script exits 1 listing it.
The edits are exact text replacements and the script refuses to run one whose text is not found.
"""
import os
import shutil
import subprocess
import sys
import tempfile

CRAWL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# name: (file, old text, new text, pytest selector that must fail)
MUTATIONS = {
    "utm-parameters-kept": ("publicsources/text.py", 'if not k.lower().startswith("utm_")', 'if True', "tests/test_text.py tests/test_pipelines.py"),
    "fragment-kept": ("publicsources/text.py", 'urlunsplit((parts.scheme, host, path, urlencode(query), ""))', 'urlunsplit((parts.scheme, host, path, urlencode(query), parts.fragment))', "tests/test_text.py"),
    "markup-comparison-eats-text": ("publicsources/text.py", 'r"</?[A-Za-z!][^>]*>"', 'r"<[^>]+>"', "tests/test_text.py"),
    "stored-key-not-checked": ("publicsources/pipelines.py", "if self.store.has_key(item[\"key\"]):", "if False:", "tests/test_pipelines.py"),
    "run-repeat-not-checked": ("publicsources/pipelines.py", 'if item["key"] in self.seen_keys:', "if False:", "tests/test_pipelines.py"),
    "same-text-not-checked": ("publicsources/pipelines.py", "if chash and (chash in self.seen_content or self.store.has_content(chash)):", "if False:", "tests/test_pipelines.py"),
    "missing-title-accepted": ("publicsources/pipelines.py", 'self.reject("missing_title")', "pass", "tests/test_pipelines.py"),
    "tag-matches-inside-words": ("publicsources/pipelines.py", 'r"\\b(?:"', 'r"(?:"', "tests/test_pipelines.py"),
    "date-left-unparsed": ("publicsources/pipelines.py", 'item["published"] = text.iso(published)', 'item["published"] = item.get("published")', "tests/test_pipelines.py::test_clean_normalises_text_date_rating_and_counts_an_unreadable_date"),
    "empty-run-called-healthy": ("publicsources/healthcheck.py", 'if run["parsed"] == 0:', "if False:", "tests/test_health.py"),
    "stale-run-called-healthy": ("publicsources/healthcheck.py", "if now - finished > max_age:", "if False:", "tests/test_health.py"),
    "alert-line-not-written": ("publicsources/healthcheck.py", 'fh.write("\\n".join(alerts) + "\\n")', "pass", "tests/test_health.py"),
    "robots-ignored": ("publicsources/settings.py", "ROBOTSTXT_OBEY = True", "ROBOTSTXT_OBEY = False", "tests/test_schedule.py::test_politeness_defaults_are_on tests/test_spiders.py::test_forum_reads_topic_lists_then_first_posts_and_does_not_fetch_what_robots_forbids"),
    "no-request-delay": ("publicsources/settings.py", "DOWNLOAD_DELAY = 2.0", "DOWNLOAD_DELAY = 0", "tests/test_schedule.py"),
    "retry-after-ignored": ("publicsources/middlewares.py", "if response.status not in (429, 503):", "if True:", "tests/test_spiders.py -k retry_after"),
    "block-not-stopping-the-run": ("publicsources/spiders/base.py", 'raise CloseSpider("blocked")', "pass", "tests/test_spiders.py -k block"),
    "layout-change-not-counted": ("publicsources/spiders/base.py", 'self.crawler.stats.inc_value("crawl/layout_suspect")', "pass", "tests/test_spiders.py -k layout"),
    "next-page-not-followed": ("publicsources/spiders/news_rss.py", "if next_page and self.may_follow():", "if False:", "tests/test_spiders.py -k news_feed"),
    "reddit-without-credentials-runs": ("publicsources/spiders/reddit_listing.py", 'if not (client_id and secret and agent and "(by /u/" in agent):', "if False:", "tests/test_spiders.py -k reddit"),
    "apify-spend-cap-not-sent": ("publicsources/adapters/apify.py", "max_total_charge_usd=self.max_total_charge_usd,", "max_total_charge_usd=None,", "tests/test_adapters.py -k apify"),
    "apify-failed-run-read-anyway": ("publicsources/adapters/apify.py", 'if status != "SUCCEEDED":', "if False:", "tests/test_adapters.py -k apify"),
    "apify-refusal-called-a-failure": ("publicsources/adapters/apify.py", "if status in (401, 402, 403, 404):", "if status in (404,):", "tests/test_adapters.py -k apify"),
    "adapter-refusal-does-not-end-the-run": ("publicsources/spiders/adapters.py", 'raise CloseSpider("adapter_refused")', "return", "tests/test_adapters.py -k spider"),
    "firecrawl-spent-plan-retried": ("publicsources/adapters/firecrawl.py", "if resp.status_code in (401, 402, 403):", "if resp.status_code in (401, 403):", "tests/test_adapters.py -k firecrawl"),
    "firecrawl-dead-page-stored": ("publicsources/adapters/firecrawl.py", "if isinstance(page_status, int) and page_status >= 400:", "if False:", "tests/test_adapters.py -k firecrawl"),
    "video-media-downloaded": ("publicsources/enrich.py", '"skip_download": True,', '"skip_download": False,', "tests/test_enrich.py -k read_video"),
    "video-lookalike-host-matched": ("publicsources/enrich.py", 'if any(host == h or host.endswith("." + h) for h in hosts):', "if any(h in host for h in hosts):", "tests/test_enrich.py -k find_video_url"),
    "video-bot-check-keeps-trying": ("publicsources/enrich.py", "self.stopped = True  # a bot check is a refusal", "pass  # a bot check is a refusal", "tests/test_enrich.py -k video_stage"),
    "caption-repeats-kept": ("publicsources/enrich.py", "if lines and line.startswith(lines[-1]):", "if False:", "tests/test_enrich.py -k captions"),
    "llm-extra-key-accepted": ("publicsources/enrich.py", 'if set(data) != {"summary", "tags", "sentiment"}:', "if False:", "tests/test_enrich.py -k llm"),
    "llm-sentiment-not-checked": ("publicsources/enrich.py", 'if data["sentiment"] not in SENTIMENTS:', "if False:", "tests/test_enrich.py -k llm"),
    "llm-budget-ignored": ("publicsources/enrich.py", "if self.stopped or self.calls >= self.max_calls:", "if self.stopped:", "tests/test_enrich.py -k llm"),
    "llm-refused-key-tried-again": ("publicsources/enrich.py", "self.stopped = True  # a refused key stays refused for the whole run", "pass", "tests/test_enrich.py -k llm"),
    "llm-bad-answer-kept": ("publicsources/enrich.py", 'self.stats.inc_value("crawl/llm_bad_answer")', 'self.stats.inc_value("crawl/llm_bad_answer"); item["llm"] = {"summary": str(raw)}', "tests/test_enrich.py -k llm"),
    "llm-stage-before-dedupe": ("publicsources/settings.py", '"publicsources.enrich.LlmPipeline": 360,', '"publicsources.enrich.LlmPipeline": 250,', "tests/test_enrich.py -k whole_run_enriches"),
    "enrichment-not-stored": ("publicsources/pipelines.py", 'self.store.insert_enrichment(item["key"], kind, item[kind])', "pass", "tests/test_pipelines.py -k details"),
}


def run_pytest(workdir, selector, env):
    args = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider"] + selector.split()
    return subprocess.run(args, cwd=workdir, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)


def main(argv):
    if "--list" in argv:
        print("\n".join(MUTATIONS))
        return 0
    names = [a for a in argv if not a.startswith("-")] or list(MUTATIONS)
    env = {**os.environ}
    survivors, killed = [], []
    for name in names:
        path, old, new, selector = MUTATIONS[name]
        with tempfile.TemporaryDirectory() as tmp:
            work = os.path.join(tmp, "crawl")
            shutil.copytree(CRAWL, work, ignore=shutil.ignore_patterns("data", "__pycache__", ".pytest_cache"))
            target = os.path.join(work, path)
            with open(target, encoding="utf-8", newline="") as fh:
                source = fh.read()
            if old not in source:
                print(f"{name}: the text to replace is not in {path}")
                return 2
            with open(target, "w", encoding="utf-8", newline="") as fh:
                fh.write(source.replace(old, new, 1))
            done = run_pytest(work, selector, env)
            if done.returncode == 0:
                survivors.append(name)
                print(f"{name}: SURVIVED (the tests passed with this edit)")
            else:
                killed.append(name)
                last = [l for l in done.stdout.splitlines() if l.startswith(("FAILED", "ERROR"))][:1]
                print(f"{name}: killed by {last[0] if last else 'a failing run'}")
    print(f"\n{len(killed)} killed, {len(survivors)} survived, of {len(killed) + len(survivors)} run")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
