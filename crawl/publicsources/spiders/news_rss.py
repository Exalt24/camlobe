from parsel import Selector

from ..items import Mention
from .base import SourceSpider


class NewsRssSpider(SourceSpider):
    """RSS 2.0 and Atom feeds. A feed that links to its next page (RFC 5005, rel="next") is followed."""

    name = "news_rss"
    kind = "news"

    async def start(self):
        yield self.request(self.source_url, self.parse_feed)

    def parse_feed(self, response):
        self.pages_seen += 1
        sel = Selector(text=response.text, type="xml")
        sel.remove_namespaces()
        root = sel.xpath("name(/*)").get()
        if root not in ("rss", "feed", "RDF"):
            self.crawler.stats.inc_value("crawl/layout_suspect")
            self.logger.error("%s is not a feed (root element %r)", response.url, root)
            return
        for entry in sel.xpath("//item | //entry"):
            link = entry.xpath("./link[not(@rel) or @rel='alternate']/@href").get() or entry.xpath("./link/text()").get()
            body = (
                entry.xpath("./encoded/text()").get()
                or entry.xpath("./content/text()").get()
                or entry.xpath("./description/text()").get()
                or entry.xpath("./summary/text()").get()
            )
            yield Mention(
                source=self.source,
                spider=self.name,
                kind=self.kind,
                url=response.urljoin(link) if link else None,
                guid=entry.xpath("./guid/text()").get() or entry.xpath("./id/text()").get(),
                title=entry.xpath("./title/text()").get(),
                body=body,
                author=entry.xpath("./creator/text()").get() or entry.xpath("./author/name/text()").get() or entry.xpath("./author/text()").get(),
                published=entry.xpath("./pubDate/text()").get() or entry.xpath("./published/text()").get() or entry.xpath("./updated/text()").get(),
            )
        next_page = sel.xpath("/*/channel/link[@rel='next']/@href | /feed/link[@rel='next']/@href").get()
        if next_page and self.may_follow():
            yield self.request(response.urljoin(next_page), self.parse_feed)
