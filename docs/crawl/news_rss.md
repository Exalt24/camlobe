# news_rss

Reads one RSS 2.0 or Atom feed: `scrapy crawl news_rss -a url=<feed address> [-a max_pages=N]`. Back to [the crawler](../crawl.md).

**How it works.** The body is parsed as XML with the namespaces removed, so `dc:creator`, `content:encoded` and `atom:link` are read by their bare names. The root element must be `rss`, `feed` or `RDF`; anything else is counted as a layout change and yields nothing. Per entry it takes the address from the `link` (for Atom the `alternate` one), the id from `guid` or `id`, the body from `content:encoded`, `content`, `description` or `summary` (first that exists), the author from `dc:creator` or `author/name`, and the date from `pubDate`, `published` or `updated`. A feed that links to its next page with `rel="next"` (RFC 5005) is followed until the link ends or `CRAWL_MAX_PAGES` (50) is reached.

**Dedupe.** The same article often comes back with a different `guid` or a tracking parameter. The key is the canonical address, so `?utm_source=feed` and `#top` do not make a second row.

**Not tested on.** A live feed. Feeds that gzip their body, serve a feed in a non-UTF-8 encoding without declaring it, or page by an offset parameter instead of `rel="next"` were not tried. There is no conditional GET (`ETag`), so every run downloads each page again.
