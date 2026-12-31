"""The Walmart client against the local stand-in (a real HTTP server on a free port), then against scripted answers.

The stand-in is written from Walmart's developer documentation; nothing here talks to Walmart.
"""
import requests
from hypothesis import given, settings
from hypothesis import strategies as st

import pytest

from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.wholesale.walmart import MAX_WAIT, WalmartClient, WalmartError, replenish_at

ITEM = {"gtin14": "00036000291452", "itemId": "77", "title": "Brightmill Trail Mix 8 oz", "brand": "Brightmill",
        "price": {"amount": "9.99", "currency": "USD"}, "properties": {"categories": ["Grocery"]}}
EAN_ITEM = {"gtin14": "04006381333931", "itemId": "78", "title": "Corvale Gel Pens 12 count", "brand": "Corvale"}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0
        self.slept: list[float] = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def served(clock):
    made = []

    def start(**kwargs):
        standin = Standin([ITEM, EAN_ITEM], clock=clock.time, **kwargs).start()
        made.append(standin)
        return standin

    yield start
    for standin in made:
        standin.close()


def client(standin, clock, secret=CLIENT_SECRET, **kwargs):
    return WalmartClient(CLIENT_ID, secret, standin.url, sleep=clock.sleep, clock=clock.time, rng=lambda: 1.0, **kwargs)


def test_search_by_upc_gtin_and_words_and_an_empty_answer_is_an_empty_list(served, clock):
    api = client(served(), clock)
    assert [i["itemId"] for i in api.search(upc="036000291452")] == ["77"]
    assert [i["itemId"] for i in api.search(gtin="04006381333931")] == ["78"]
    assert [i["itemId"] for i in api.search(query="brightmill trail mix")] == ["77"]
    assert api.search(upc="012345678905") == []
    assert "gtin14" not in api.search(upc="036000291452")[0]
    assert api.stats["token_requests"] == 1 and api.stats["search_requests"] == 5


def test_a_wrong_secret_is_refused_without_a_retry_and_without_repeating_it(served, clock):
    standin = served()
    with pytest.raises(WalmartError) as err:
        client(standin, clock, secret="wrong-secret-51c2").search(upc="036000291452")
    assert err.value.status == 401 and "wrong-secret-51c2" not in str(err.value) and standin.stats["token_requests"] == 1


def test_a_token_is_renewed_before_it_expires(served, clock):
    api = client(served(token_lifetime=900), clock)
    api.search(upc="036000291452")
    clock.now += 839
    api.search(upc="036000291452")
    assert api.stats["token_requests"] == 1
    clock.now += 2  # inside the last minute
    api.search(upc="036000291452")
    assert api.stats["token_requests"] == 2


def test_a_token_the_server_no_longer_knows_is_replaced_once(served, clock):
    standin = served()
    api = client(standin, clock)
    api.search(upc="036000291452")
    standin.issued.clear()
    assert api.search(upc="036000291452") and api.stats["token_requests"] == 2 and standin.stats["status_401"] == 1


def test_an_empty_bucket_is_waited_out_before_the_next_request_so_nothing_is_throttled(served, clock):
    standin = served(per_minute=200, capacity=3)
    api = client(standin, clock)
    for _ in range(12):
        api.search(upc="036000291452")
    assert standin.stats["status_429"] == 0 and api.stats["throttled"] == 0
    assert api.stats["seconds_waited"] == pytest.approx(9 * 0.3, abs=0.2)  # 200 a minute is one every 0.3 s


def test_a_429_is_retried_no_sooner_than_the_replenish_time(served, clock):
    standin = served(per_minute=2, capacity=1)
    standin.take()  # someone else spent the only token
    api = client(standin, clock, backoff=0.001)
    assert api.search(upc="036000291452")
    assert api.stats["throttled"] == 1 and api.stats["retried"] == 1 and clock.slept[0] >= 29.9


def test_a_503_is_retried_with_a_growing_delay_and_then_succeeds(served, clock):
    standin = served(fail_every=2)
    api = client(standin, clock, backoff=0.5)
    api.search(upc="036000291452")
    assert api.search(upc="036000291452") and api.stats["retried"] == 1 and clock.slept == [0.5]


def test_it_gives_up_after_the_last_attempt(served, clock):
    standin = served(fail_every=1)
    api = client(standin, clock, attempts=4, backoff=1.0)
    with pytest.raises(WalmartError) as err:
        api.search(upc="036000291452")
    assert err.value.status == 503 and api.stats["search_requests"] == 4 and clock.slept == [1.0, 2.0, 4.0]


def test_a_400_is_not_retried(served, clock):
    api = client(served(), clock)
    with pytest.raises(WalmartError) as err:
        api.search(nonsense="1")
    assert err.value.status == 400 and api.stats["search_requests"] == 1 and clock.slept == []


def test_a_server_that_is_not_there_is_retried_and_reported(clock):
    api = WalmartClient(CLIENT_ID, CLIENT_SECRET, "http://127.0.0.1:9", sleep=clock.sleep, clock=clock.time, attempts=3, timeout=(0.3, 0.3))
    with pytest.raises(WalmartError, match="every one of 3 attempts"):
        api.search(upc="036000291452")


def test_the_secret_is_only_sent_over_https_except_to_this_machine():
    with pytest.raises(WalmartError, match="https"):
        WalmartClient("id", "secret", "http://example.com")
    WalmartClient("id", "secret", "https://example.com")
    WalmartClient("id", "secret", "http://localhost:8765")


def test_no_credentials_is_refused_before_any_request():
    with pytest.raises(WalmartError, match="WALMART_CLIENT_ID"):
        WalmartClient("", "")


@pytest.mark.parametrize(
    "headers, at",
    [
        ({"x-next-replenishment-time": "1800000000500"}, 1800000000.5),
        ({"x-next-replenish-time": "1800000000"}, 1800000000.0),
        ({"x-next-replenish-time": "soon"}, None),
        ({}, None),
    ],
)
def test_the_replenish_time_is_read_from_either_spelling_and_either_unit(headers, at):
    assert replenish_at(headers) == at


# ---- scripted answers: many orders of success, throttling, failure and empty buckets ---------------------------------


class Answer:
    def __init__(self, status, headers=None, body=None):
        self.status_code, self.headers, self._body = status, requests.structures.CaseInsensitiveDict(headers or {}), body

    def json(self):
        return self._body


class Scripted:
    """Answers token requests itself and search requests from a list; records when each search was sent."""

    def __init__(self, clock, script):
        self.clock, self.script = clock, list(script)
        self.hold_until = 0.0
        self.sent_early = 0
        self.searches = 0

    def request(self, method, url, **kwargs):
        if url.endswith("/v3/token"):
            return Answer(200, body={"access_token": "t", "expires_in": 900})
        if self.clock.now < self.hold_until - 0.002:  # the header carries whole milliseconds
            self.sent_early += 1
        self.searches += 1
        kind = self.script.pop(0) if self.script else "ok"
        if kind == "drop":
            raise requests.ConnectionError("cut")
        if kind in ("ok", "last_token"):
            headers = {}
            if kind == "last_token":
                self.hold_until = self.clock.now + 5
                headers = {"x-current-token-count": "0", "x-next-replenishment-time": str(int(self.hold_until * 1000))}
            return Answer(200, headers, {"items": [{"itemId": "1"}]})
        if kind == 429:
            self.hold_until = self.clock.now + 7
            return Answer(429, {"Retry-After": "7", "x-current-token-count": "0"})
        return Answer(kind, body={})


OUTCOMES = st.sampled_from(["ok", "last_token", "drop", 429, 500, 503, 401, 400])


@given(st.lists(OUTCOMES, max_size=30), st.integers(min_value=1, max_value=8))
@settings(max_examples=300, deadline=None)
def test_whatever_the_server_answers_the_client_stays_within_its_rules(script, calls):
    clock = Clock()
    server = Scripted(clock, script)
    api = WalmartClient("id", "secret", "http://localhost", session=server, sleep=clock.sleep, clock=clock.time, attempts=4)
    for _ in range(calls):
        before = server.searches
        try:
            assert api.search(upc="036000291452") == [{"itemId": "1"}]  # items come back only from a 200
        except WalmartError as exc:
            assert exc.status in (0, 400, 401, 429, 500, 503)
        assert server.searches - before <= 8  # four attempts, and once more with a new token after a 401
    assert server.sent_early == 0  # never before the time the server gave
    assert all(0 < s <= MAX_WAIT for s in clock.slept)
    assert api.stats["search_requests"] == server.searches
