# LIFESPAN: permanent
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
    video = scrapy.Field()       # yt-dlp details of a linked public video, when the video stage is on
    llm = scrapy.Field()         # summary, tags and sentiment from the LLM stage, when it is on
