# firecrawl_scrape

Reads one page through Firecrawl and stores it as a mention: `scrapy crawl firecrawl_scrape -a url=<page address>`. Back to [the crawler](../crawl.md).

**How it works.** The adapter ([`adapters/firecrawl.py`](../../crawl/publicsources/adapters/firecrawl.py)) posts the address to Firecrawl's v2 scrape endpoint asking for markdown of the main content, with the key from `FIRECRAWL_API_KEY`. It is plain HTTP, not the SDK, and it checks the shape of the answer: `success` true, a `data.markdown` that is not empty and a `metadata.statusCode` under 400, else the run ends `adapter_failed`. Title, address, author and date come from the page's metadata, the body is the markdown. A 401, 402 or 403 ends the run as `adapter_refused` and is asked once. A 429 or 5xx is retried twice, holding for `Retry-After` (at most 30 s).

**Free plan.** The account used here is on the free plan, which gives a number of credits and one is used per scrape (the saved runs show `credits_used: 1`). When they are spent Firecrawl answers 402. A page needing more than the basic scrape (a crawl of many pages, search, JSON extraction, longer waits) costs more credits or a paid plan.

**robots.txt.** The crawler's own robots.txt handling is not involved here, because Firecrawl fetches the page and not this crawler. What Firecrawl does about a site's robots.txt and terms is Firecrawl's policy and the account holder's to check before pointing it at a site.

**Tested on.** Real scrapes on 2026-12-01 of `peps.python.org/pep-0020/` ([output](../test-runs/2026-12-01-firecrawl-real-run.txt)) and of a Wikipedia article, the latter inside the [whole chain](../test-runs/2026-12-01-enriched-real-run.txt). The tests use a stand-in whose answer is the real one recorded from a scrape of python.org, with a 401, a 402, a 429 with `Retry-After`, a 502, a page that itself answered 404 and an answer with no markdown.

**Not tested on.** The crawl, map, search and extract endpoints, pages that need JavaScript or a login, a long page (the stored body is the markdown as it came), the free credits running out on a real account, and a real 429.
