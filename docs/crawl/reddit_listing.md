# reddit_listing

Reads one subreddit's newest posts through Reddit's official Data API: `scrapy crawl reddit_listing -a url=<subreddit name>`. Back to [the crawler](../crawl.md).

**This is the API, not a page scrape.** Reddit pages are not read by this crawler. The spider needs an app registered with Reddit and three environment variables: `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET` and `REDDIT_USER_AGENT` in the form `platform:app id:version (by /u/name)`. Without all three, or with an agent that names no owner, it stops before the first request (`finish_reason=missing_credentials`). Reddit's Data API terms, approval and rate limits apply to the use you make of the data, and that decision is the account holder's.

**How it works.** It asks for an application-only token (`client_credentials`, HTTP basic auth with the app id and secret), then reads `/r/<name>/new` with `limit=100` and follows the `after` cursor until it is null or `CRAWL_MAX_PAGES` is reached. Each post becomes a mention: address `https://www.reddit.com` plus the permalink, id `name` (`t3_...`), title, `selftext` as the body, author and `created_utc` as the date. A 429 is held for `Retry-After` by the shared middleware. `robots.txt` is not consulted, since this is an API call and not a page crawl.

**Tested on.** A local stand-in written from the documented token call and listing shape, which checks the basic auth header, the descriptive user agent and the bearer token, and pages two posts at a time so the cursor is exercised.

**Not tested on.** Reddit itself. Nothing in this repository has called reddit.com or oauth.reddit.com. Token expiry mid-run (the token lasts an hour), a deleted or removed post's fields, and the `X-Ratelimit-*` headers beyond reading a 429 were not tried.
