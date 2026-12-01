import random

import pytest
from hypothesis import given, settings, strategies as st

from publicsources import text


def test_clean_text_strips_markup_entities_and_invisible_characters():
    raw = "<p>Price&nbsp;is   <b>up</b> 12%</p><script>track()</script><p>Café&amp;bar​</p>"
    assert text.clean_text(raw) == "Price is up 12% Café&bar"


def test_clean_text_keeps_a_plain_less_than_sign_in_text():
    assert text.clean_text("1 < 2 and 3 > 2") == "1 < 2 and 3 > 2"


def test_clean_text_of_none_is_empty():
    assert text.clean_text(None) == ""


def test_clean_text_folds_compatibility_forms():
    assert text.clean_text("ＡＢＣ ﬁne") == "ABC fine"


@pytest.mark.parametrize("raw, expected", [
    ("HTTP://Example.COM:80/a/b/?utm_source=x&b=2&a=1#frag", "http://example.com/a/b?a=1&b=2"),
    ("https://example.com:443/", "https://example.com/"),
    ("https://example.com:8443/x", "https://example.com:8443/x"),
    ("/relative/path?fbclid=abc", "https://example.com/relative/path"),
    ("ftp://example.com/x", ""),
    ("javascript:alert(1)", ""),
    ("", ""),
    (None, ""),
])
def test_canonical_url(raw, expected):
    assert text.canonical_url(raw, base="https://example.com/") == expected


@pytest.mark.parametrize("raw, expected", [
    ("Fri, 27 Nov 2026 08:00:00 GMT", "2026-11-27T08:00:00Z"),
    ("Sat, 28 Nov 2026 18:30:00 +0800", "2026-11-28T10:30:00Z"),
    ("2026-11-30T09:00:00+08:00", "2026-11-30T01:00:00Z"),
    ("2026-11-29T10:00:00Z", "2026-11-29T10:00:00Z"),
    ("2026-11-25", "2026-11-25T00:00:00Z"),
    (1796000000, "2026-11-30T00:53:20Z"),
    ("1796000000.0", "2026-11-30T00:53:20Z"),
])
def test_parse_date_gives_utc(raw, expected):
    assert text.iso(text.parse_date(raw)) == expected


@pytest.mark.parametrize("raw", [None, "", "yesterday", "32 Foo 2026"])
def test_parse_date_returns_none_for_what_it_cannot_read(raw):
    assert text.parse_date(raw) is None


def test_content_hash_ignores_case_and_punctuation_but_not_words():
    body = "The price goes up twelve percent in January for every plan."
    a = text.content_hash("Rae", "Prices up", body)
    assert a == text.content_hash("rae", "PRICES UP!", body.upper().replace(".", ""))
    assert a != text.content_hash("Rae", "Prices up", body.replace("twelve", "ten"))


def test_content_hash_is_none_for_a_short_body():
    assert text.content_hash("a", "Fine", "Works.") is None


# The same page written in every way a feed or a link block writes it must come out as one address,
# and two different pages must never be merged. Dimensions varied together: host case, default port,
# trailing slash, parameter order, tracking parameters, fragment, and look-alike pages (another
# parameter value, another path, another port).
def variants(host, path, params, rng):
    scheme = rng.choice(["http", "https"])
    port = {"http": ":80", "https": ":443"}[scheme] if rng.random() < 0.5 else ""
    host_v = host.upper() if rng.random() < 0.5 else host
    path_v = path + ("/" if path != "/" and rng.random() < 0.5 else "")
    items = list(params.items()) + [("utm_source", "feed"), ("fbclid", "z")] * rng.randint(0, 1)
    rng.shuffle(items)
    query = "&".join(f"{k}={v}" for k, v in items)
    frag = "#top" if rng.random() < 0.5 else ""
    return f"{scheme}://{host_v}{port}{path_v}{'?' + query if query else ''}{frag}"


@settings(max_examples=150, deadline=None)
@given(
    host=st.from_regex(r"[a-z]{3,8}\.(com|org|ph)", fullmatch=True),
    path=st.sampled_from(["/", "/a", "/a/b", "/news/x-1"]),
    params=st.dictionaries(st.sampled_from(["id", "page", "q", "sort"]), st.from_regex(r"[a-z0-9]{1,4}", fullmatch=True), max_size=3),
    seed=st.integers(0, 10_000),
)
def test_every_spelling_of_one_page_is_one_address_and_lookalikes_stay_apart(host, path, params, seed):
    rng = random.Random(seed)
    spellings = {text.canonical_url(variants(host, path, params, rng)) for _ in range(6)}
    # the scheme is part of an address, so two schemes give two results; within one scheme there is exactly one
    by_scheme = {}
    for u in spellings:
        by_scheme.setdefault(u.split("://")[0], set()).add(u)
    assert all(len(v) == 1 for v in by_scheme.values())
    base = next(iter(spellings))
    assert text.canonical_url(base) == base  # idempotent
    other_path = text.canonical_url(f"https://{host}{path}/zzz")
    other_value = text.canonical_url(f"https://{host}{path}?id=A&id2=B")
    assert other_path != text.canonical_url(f"https://{host}{path}")
    assert other_value != text.canonical_url(f"https://{host}{path}?id=B&id2=A")
    assert text.canonical_url(f"https://{host}:8443{path}") != text.canonical_url(f"https://{host}{path}")
