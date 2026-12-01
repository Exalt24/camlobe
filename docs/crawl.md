# Public source crawler (Scrapy)

`crawl/` is a Scrapy project beside the Django app. It reads public news feeds, a public forum, a review listing and, through its official API, a subreddit, and it can hand a page to Apify or Firecrawl instead. It cleans, tags and dedupes what it reads, can add video details and an LLM summary to what is new, writes JSON lines, CSV and Postgres, runs on a schedule and says when a run went wrong. It shares no code with the catalog pipeline; it sits here because it solves the same kind of problem (a source that changes shape, a run that must be safe to repeat).

Public pages only. robots.txt is read first and obeyed, the crawler names itself in its user agent, and a block or a challenge ends the run with nothing done to get past it. A site's terms are the reader's to check. The feed, forum, review and Reddit spiders ran against a local stand-in server written from the real page shapes, never against a live site. The Apify and Firecrawl adapters and the video and LLM stages ran once each for real on free plans, and their tests use stand-ins built from what those runs returned (see [what ran](#what-ran-and-what-did-not)).

## Spiders

| Spider | Reads | Notes |
|---|---|---|
| `news_rss` | RSS 2.0 and Atom, following `rel="next"` paging | [notes](crawl/news_rss.md) |
| `forum_threads` | a phpBB-style topic list, then each topic's first post | [notes](crawl/forum_threads.md) |
| `reviews` | a review listing with schema.org microdata | [notes](crawl/reviews.md) |
| `reddit_listing` | one subreddit's new posts through Reddit's official OAuth API | [notes](crawl/reddit_listing.md) |
| `apify_actor` | the dataset of one public Apify actor, run through the Apify API v2 client on the free plan | [notes](crawl/apify_actor.md) |
| `firecrawl_scrape` | one page as markdown through Firecrawl's v2 scrape endpoint on the free plan | [notes](crawl/firecrawl_scrape.md) |

## Pipeline

```mermaid
flowchart LR
  S[Spider] -->|Mention| C[Clean]
  C --> T[Tag]
  T --> D[Dedupe]
  D --> V[Video details, optional]
  V --> L[LLM tags, optional]
  L --> P[(Postgres or SQLite)]
  P --> E[JSON lines and CSV]
  S --> R[Run summary file]
  R --> H[Health check]
  H -->|exit 1| A[alerts.log]
```

| Stage | What it does |
|---|---|
| Clean | plain text from HTML, one canonical address (lower case host, no fragment, no `utm_*` or click ids, sorted query), dates to UTC ISO 8601, rating to a number. No title or no address and no id: dropped with a counted reason |
| Tag | whole word topic tags from `publicsources/tags.json`, a `kind:` tag, and `rating:low` or `rating:high` |
| Dedupe | key = hash of source and canonical address. A repeat in the run, a row stored by an earlier run, or the same words (author, title, body of 40 characters or more) under another address are each dropped and counted separately |
| Video details | optional (`CRAWL_VIDEO_META=1`). For a new mention that links a public video, title, channel, duration and caption text from yt-dlp, no media downloaded. [notes](crawl/video_details.md) |
| LLM tags | optional (`CRAWL_LLM=1`). For a new mention, a summary, up to five tags and a sentiment as strict JSON, one re-ask, a bad answer dropped. [notes](crawl/llm_tags.md) |
| Store | `INSERT ... ON CONFLICT (key) DO NOTHING` into `mentions`, so two runs racing still store one row. Video and LLM details go to the `enrichments` table (key and kind, `jsonb` in Postgres) |
| Export | appends the new mentions to `data/mentions.jsonl` and `data/mentions.csv`, flushed per item. The video and LLM details are in the JSON lines only, the CSV keeps its columns |

## Run it

```bash
cd crawl
pip install -r requirements.txt
python -m tests.standin --port 8765 &          # the local stand-in for the public sources
export CRAWL_DATABASE_URL=postgresql://camlobe:camlobe@localhost:5434/camlobe   # unset: a SQLite file in data/
python -m publicsources.runner                  # every source in sources.json, then the health check
scrapy crawl news_rss -a url=http://127.0.0.1:8765/news/feed.xml                  # one source
```

Point `sources.json` at sources you are allowed to read. Settings that matter are in `publicsources/settings.py`: `DOWNLOAD_DELAY` 2 s with jitter, `AUTOTHROTTLE_ENABLED`, one request at a time per site, `RETRY_TIMES` 3 on 408, 429 and 5xx, `ROBOTSTXT_OBEY`.

## Layout changes

A listing spider holds a list of known layouts. The first whose row selector matches the page is used. A later one is a fallback and is counted (`layout_fallback_pages`). A page that matches none is counted (`layout_suspect_pages`) and logged, and the health check raises `LAYOUT`. A feed that is not a feed (a "we have moved" page) is counted the same way. Rows that parse but lack a title are rejected, and more than half of a run rejected raises `LAYOUT` too.

## Retries, rate limits and blocks

- 408, 429, 500 and 502 to 504 are retried up to three times by Scrapy's retry middleware.
- A 429 or 503 with `Retry-After` (seconds or an HTTP date) holds the request for that long, up to `RETRY_AFTER_MAX` (120 s), before the retry goes out ([middleware](../crawl/publicsources/middlewares.py)). The middleware sits above the retry middleware so the wait comes first.
- A 401, 403 or 451 ends the run with `finish_reason=blocked`. It is not retried, and the health check raises `BLOCKED`.

## Health check and alerts

Every run writes `data/runs/<spider>-<time>.json` (pages, rows parsed, stored, duplicates by kind, rejected by reason, layout counters, retries, robots refusals, finish reason). `python -m publicsources.healthcheck` reads the newest file for each source in `sources.json` and appends one line per problem to `data/alerts.log`, prints it to stderr and exits 1.

| Code | Raised when |
|---|---|
| `NO-RUN` | a source in `sources.json` has no summary at all |
| `STALE` | its last run finished more than 26 hours ago |
| `BLOCKED` | the site refused the crawler |
| `FAILED` | the run did not finish normally |
| `EMPTY` | nothing was parsed from the source. A quiet day with rows parsed and none new is healthy |
| `LAYOUT` | a page matched no known layout, or over half the rows were rejected |
| `ERRORS` | error lines in the log although rows came in |

## Schedule

[`crawl/deploy/crawl.cron`](../crawl/deploy/crawl.cron) runs `python -m publicsources.runner` every six hours. [`camlobe-crawl.service`](../crawl/deploy/camlobe-crawl.service) and [`camlobe-crawl.timer`](../crawl/deploy/camlobe-crawl.timer) do the same under systemd (`Persistent=true` runs a missed pass when the machine comes back). The runner exits 1 when a crawl exited badly or the health check found a problem, so cron mail or `systemctl --failed` carries the alert. The files are checked by tests for their fields and targets. They were not installed into a cron daemon or systemd here.

## What ran and what did not

| Ran here | Next to try |
|---|---|
| a local stand-in server for RSS 2.0 with `rel="next"`, Atom, a phpBB-style forum, schema.org review microdata, a 429 with `Retry-After`, 503s, a 403 and a redesigned page | a live site, which will differ in markup, headers, encodings and limits |
| a stand-in written from the documented shape of Reddit's OAuth token call and `/r/<name>/new` listing with the `after` cursor | Reddit itself: it needs an app you register and its approval, and was never called |
| Postgres 17 in Docker on Windows 11 and a SQLite file | a larger table, several runs at once |
| the cron line and the systemd units read by tests | a cron daemon or systemd loading them |
| Scrapy 2.20 on Python 3.13 | other Scrapy versions |
| real Apify actor runs, Firecrawl scrapes, yt-dlp reads of a YouTube video and Groq calls, each kind saved ([Apify](test-runs/2026-12-01-apify-real-run.txt), [Firecrawl](test-runs/2026-12-01-firecrawl-real-run.txt), [yt-dlp](test-runs/2026-12-01-ytdlp-real-read.txt), [Groq](test-runs/2026-12-01-groq-real-call.txt), [all three stages in one run](test-runs/2026-12-01-enriched-real-run.txt)) | other actors, a paid plan, a real bot check from YouTube, a real model that needs the re-ask |

## What was hard in the crawler

- **A cleaner that ate text.** The tag stripper removed everything between a `<` and the next `>`, so `1 < 2 and 3 > 2` lost its middle. A unit test found it. A tag must now start with a letter, `/` or `!`.
- **A blank column nobody had read.** Scrapy 2.20 no longer passes the spider to `process_item`, so the `run_id` of every stored row was empty. It showed in the CSV of the first real run, not in a test. It is now read from the crawler, and a test asserts that every row names its run.
- **A wait that came too late.** The `Retry-After` hold has to run before the retry middleware sees the response (560 against 550), or the retry goes out at once. A test reads the stand-in's request log and needs at least 1.9 seconds between the two requests when the header says 2.
- **A tag test that proved less than it said.** Removing the leading word boundary from the tag pattern survived the first mutation run, because the test only covered a word that starts with a tag word. It now covers one that ends with one too.
- **A topic listed twice.** A topic that moves between list pages while the crawl runs appears twice. Scrapy's request filter fetches it once, so the forum test expects 6 rows from 6 topics and not 7.
- **No Postgres, no way to know.** The Postgres tests skip when `CRAWL_TEST_PG` is unset. CI sets `CRAWL_REQUIRE_PG=1`, which fails them instead, so a CI run cannot go green by skipping them.
