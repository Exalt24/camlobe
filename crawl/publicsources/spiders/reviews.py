from ..items import Mention
from .base import SourceSpider

# schema.org Review microdata first, then a card layout. A page that matches neither is counted as a suspected layout change.
LAYOUTS = [
    {
        "row": "[itemprop=review]",
        "title": "[itemprop=name]::text",
        "author": "[itemprop=author]::text",
        "date": "meta[itemprop=datePublished]::attr(content)",
        "rating": "meta[itemprop=ratingValue]::attr(content)",
        "body": "[itemprop=reviewBody]",
        "link": "a.permalink::attr(href)",
        "next": "a[rel=next]::attr(href)",
    },
    {
        "row": "article.review-card",
        "title": "h4.title::text",
        "author": "span.who::text",
        "date": "time::attr(datetime)",
        "rating": "div.stars::attr(data-rating)",
        "body": "p.text",
        "link": "a.permalink::attr(href)",
        "next": "a.next-page::attr(href)",
    },
]


class ReviewsSpider(SourceSpider):
    """A public review listing, page by page, with the star rating kept as a number."""

    name = "reviews"
    kind = "review"

    async def start(self):
        yield self.request(self.source_url, self.parse_page)

    def parse_page(self, response):
        self.pages_seen += 1
        layout, rows = self.pick_layout(response, LAYOUTS)
        if layout is None:
            return
        for row in rows:
            link = row.css(layout["link"]).get()
            yield Mention(
                source=self.source, spider=self.name, kind=self.kind,
                url=response.urljoin(link) if link else None,
                title=row.css(layout["title"]).get(),
                body=row.css(layout["body"]).get(),
                author=row.css(layout["author"]).get(),
                published=row.css(layout["date"]).get(),
                rating=row.css(layout["rating"]).get(),
            )
        next_page = response.css(layout["next"]).get()
        if next_page and self.may_follow():
            yield self.request(response.urljoin(next_page), self.parse_page)
