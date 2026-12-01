# LIFESPAN: permanent
"""Fetch adapters: a hosted scraping service behind the same interface as a spider.

A spider reads a page itself. An adapter asks a service (Apify, Firecrawl) to read it and maps what comes back into the
same Mention items, so the clean, tag, dedupe and store stages treat both alike. An adapter runs blocking code, so the
spider that owns it calls `fetch` in a thread.
"""


class AdapterRefused(Exception):
    """The service said no and asking again will not help: a bad key, a spent plan, a forbidden actor."""


class AdapterFailed(Exception):
    """The service could not be read this time (a failed run, a timeout, an answer that is not what it documents)."""


def dig(record, path):
    """record['a']['b'] for 'a.b'. None when any step is missing or not a dict."""
    value = record
    for step in path.split("."):
        if not isinstance(value, dict) or step not in value:
            return None
        value = value[step]
    return value


def first_value(record, paths):
    """The first path that holds something other than None or an empty string."""
    for path in paths:
        value = dig(record, path)
        if value not in (None, ""):
            return value
    return None
