from ..items import Mention
from .base import SourceSpider

# phpBB-style topic list first, then a card layout. A page that matches neither is counted as a suspected layout change.
LAYOUTS = [
    {
        "row": "ul.topiclist li.row",
        "title": "a.topictitle::text",
        "link": "a.topictitle::attr(href)",
        "author": "a.username::text",
        "date": "time::attr(datetime)",
        "snippet": "div.snippet",
        "next": "a[rel=next]::attr(href)",
    },
    {
        "row": "div.topic-card",
        "title": "h3 a::text",
        "link": "h3 a::attr(href)",
        "author": "span.author::text",
        "date": "time::attr(datetime)",
        "snippet": "p.excerpt",
        "next": "a.next-page::attr(href)",
    },
]


class ForumThreadsSpider(SourceSpider):
    """A public forum's topic list, page by page, then each topic's first post. If a topic page cannot be read (robots.txt, an error) the topic is kept with its list snippet."""

    name = "forum_threads"
    kind = "forum"

    async def start(self):
        yield self.request(self.source_url, self.parse_list)

    def parse_list(self, response):
        self.pages_seen += 1
        layout, rows = self.pick_layout(response, LAYOUTS)
        if layout is None:
            return
        for row in rows:
            link = row.css(layout["link"]).get()
            stub = {
                "title": row.css(layout["title"]).get(),
                "author": row.css(layout["author"]).get(),
                "published": row.css(layout["date"]).get(),
                "snippet": row.css(layout["snippet"]).get(),
                "url": response.urljoin(link) if link else None,
            }
            if not stub["url"]:
                yield self.build(stub, stub["snippet"])
                continue
            yield self.request(stub["url"], self.parse_topic, cb_kwargs={"stub": stub}, errback=self.topic_unavailable, meta={"stub": stub})
        next_page = response.css(layout["next"]).get()
        if next_page and self.may_follow():
            yield self.request(response.urljoin(next_page), self.parse_list)

    def build(self, stub, body):
        return Mention(
            source=self.source, spider=self.name, kind=self.kind, url=stub["url"],
            title=stub["title"], body=body, author=stub["author"], published=stub["published"],
        )

    def parse_topic(self, response, stub):
        post = response.css("div.postbody").get()
        yield self.build(stub, post or stub["snippet"])

    def topic_unavailable(self, failure):
        stub = failure.request.meta["stub"]
        self.crawler.stats.inc_value("crawl/topic_unavailable")
        self.on_error(failure)
        yield self.build(stub, stub["snippet"])
