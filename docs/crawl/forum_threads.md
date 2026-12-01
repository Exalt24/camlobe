# forum_threads

Reads a public forum's topic list and each topic's first post: `scrapy crawl forum_threads -a url=<topic list address> [-a max_pages=N]`. Back to [the crawler](../crawl.md).

**How it works.** The list page is matched against two layouts, a phpBB-style `ul.topiclist li.row` and a `div.topic-card` layout. The first that matches is used and a fallback is counted. Each row gives a title, an author, a date and a snippet; the spider then requests the topic page and keeps the text of its first `div.postbody` (replies are not read). It follows `a[rel=next]` (or `a.next-page` in the card layout) to the next list page.

**A topic that cannot be read.** If the topic page is refused by robots.txt or fails after its retries, the mention is kept with the list snippet as its body and `topics_unavailable` is counted in the run summary. The topic page is never fetched when robots.txt disallows it: a test asserts that the stand-in server never saw the request, and a control run with `ROBOTSTXT_OBEY=False` shows the same crawl does fetch it.

**Pagination quirk.** A topic that moves between list pages while the crawl runs appears twice. Scrapy's request filter fetches the topic once, so it is one row.

**Not tested on.** A real forum. Login walls, cookie consent pages, reply threads of many pages and lists sorted by last activity (where a crawl in progress shifts) were not tried.
