import time
from email.utils import parsedate_to_datetime


def retry_after_seconds(value, now=None):
    """Seconds named by a Retry-After header: a whole number, or an HTTP date. None when it says nothing usable."""
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    now = time.time() if now is None else now
    return max(0.0, when.timestamp() - now)


class RetryAfterMiddleware:
    """When a site answers 429 or 503 with a Retry-After, wait that long (up to RETRY_AFTER_MAX) before the retry middleware sees the response."""

    def __init__(self, maximum, stats):
        self.maximum = maximum
        self.stats = stats

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.getfloat("RETRY_AFTER_MAX", 120), crawler.stats)

    def process_response(self, request, response, spider=None):
        if response.status not in (429, 503):
            return response
        seconds = retry_after_seconds(response.headers.get("Retry-After"))
        if seconds is None or seconds <= 0:
            return response
        seconds = min(seconds, self.maximum)
        self.stats.inc_value("crawl/retry_after_waits")
        self.stats.inc_value("crawl/retry_after_seconds", seconds)
        from twisted.internet import reactor, task  # imported late: the reactor is chosen at startup

        return task.deferLater(reactor, seconds, lambda: response)
