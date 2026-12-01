import scrapy


class Mention(scrapy.Item):
    source = scrapy.Field()      # host the mention came from
    spider = scrapy.Field()
    kind = scrapy.Field()        # news, forum, review or reddit
    url = scrapy.Field()
    guid = scrapy.Field()        # the source's own id, used when it has no usable address
    title = scrapy.Field()
    body = scrapy.Field()
    author = scrapy.Field()
    rating = scrapy.Field()
    published = scrapy.Field()
    fetched_at = scrapy.Field()
    tags = scrapy.Field()
    key = scrapy.Field()
    content_hash = scrapy.Field()
    run_id = scrapy.Field()
