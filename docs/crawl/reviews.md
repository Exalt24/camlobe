# reviews

Reads a public review listing: `scrapy crawl reviews -a url=<listing address> [-a max_pages=N]`. Back to [the crawler](../crawl.md).

**How it works.** Rows are matched first as schema.org `Review` microdata (`[itemprop=review]` with `name`, `author`, `datePublished`, `ratingValue`, `reviewBody`), then as an `article.review-card` layout. The star rating is kept as a number (`rating`), and the tag stage adds `rating:low` for 2 or less and `rating:high` for 4 or more. The permalink is the address, and a review with no permalink is rejected.

**Dedupe.** The same review shown under two permalinks (a "featured" copy) is dropped by its words: same author, title and body of at least 40 characters. Two different short reviews ("Great") are never merged, because a body under 40 characters is not hashed.

**Not tested on.** A real review site. JSON-LD only pages, reviews loaded by a script after the page loads (which would need a browser), and sites whose terms forbid reading reviews were not covered. This spider does not run a browser.
