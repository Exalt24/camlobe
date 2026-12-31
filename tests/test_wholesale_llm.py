"""The model step with scripted answers (no network): what is accepted, what becomes "unsure", and that advice moves nothing."""
import io
import json

import pytest
import requests
from django.core.management import call_command

from catalog.management.commands import eval_adjudicator
from catalog.models import WholesaleLine, WholesaleRun
from catalog.wholesale.llm import AdjudicatorError, GeminiAdjudicator, Pair, adjudicate, pending, validate
from catalog.wholesale.match import match_by_title
from catalog.wholesale.titles import read_title

PAIR = Pair("Brightmill", "Brightmill Choc Chip Granola 11 oz", "Brightmill", "Brightmill Chocolate Chip Granola 11 oz")


def answer(text):
    return Reply(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


GOOD = json.dumps({"verdict": "same", "reason": "Choc is Chocolate."})


class Reply:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


class Session:
    def __init__(self, *replies):
        self.replies, self.sent, self.headers = list(replies), [], {}

    def post(self, url, json=None, timeout=None):
        self.sent.append((url, json))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def model(*replies, slept=None):
    return GeminiAdjudicator("key-Planted-91c2", session=Session(*replies), sleep=(slept if slept is not None else []).append)


def test_a_good_answer_is_taken_and_the_request_asks_for_that_schema():
    judge = model(answer(GOOD))
    got = judge.judge(PAIR)
    assert (got.verdict, got.reason, got.valid) == ("same", "Choc is Chocolate.", True)
    url, body = judge.session.sent[0]
    assert body["generationConfig"]["responseSchema"]["properties"]["verdict"]["enum"] == ["same", "different", "unsure"]
    assert json.loads(body["contents"][0]["parts"][0]["text"])["supplier_title"] == PAIR.supplier_title
    assert "key-Planted-91c2" not in url and "key-Planted-91c2" not in json.dumps(body)
    assert judge.session.headers["x-goog-api-key"] == "key-Planted-91c2"


@pytest.mark.parametrize(
    "text",
    [
        "", "same", "[1]", '{"verdict": "yes", "reason": "x"}', '{"verdict": "same"}', '{"verdict": "same", "reason": ""}',
        '{"verdict": "same", "reason": 3}', '{"verdict": "same", "reason": "x", "approve": true}', '{"verdict": ["same"], "reason": "x"}',
    ],
)
def test_an_answer_outside_the_schema_is_unsure_and_marked(text):
    got = validate(text)
    assert got.verdict == "unsure" and not got.valid


def test_an_empty_or_blocked_answer_is_unsure():
    assert model(Reply(200, {"promptFeedback": {"blockReason": "SAFETY"}})).judge(PAIR).verdict == "unsure"


def test_a_429_and_a_dropped_connection_are_retried_waiting_as_asked():
    slept = []
    judge = model(Reply(429, headers={"Retry-After": "11"}), requests.ConnectionError(), answer(GOOD), slept=slept)
    assert judge.judge(PAIR).verdict == "same" and judge.calls == 3 and slept == [11.0, 4.0]


def test_a_refused_key_stops_at_once_and_an_endless_503_stops_after_the_last_attempt():
    judge = model(Reply(403))
    with pytest.raises(AdjudicatorError, match="403"):
        judge.judge(PAIR)
    assert judge.calls == 1
    endless = model(*[Reply(503)] * 5)
    with pytest.raises(AdjudicatorError, match="503"):
        endless.judge(PAIR)
    assert endless.calls == 5


def test_no_key_is_refused():
    with pytest.raises(AdjudicatorError, match="GEMINI_API_KEY"):
        GeminiAdjudicator("")


def _line(run, n, **changes):
    base = dict(
        run=run, line_no=n, status="review", title_pair=True, brand="Brightmill", title=PAIR.supplier_title,
        item_brand="Brightmill", item_title=PAIR.listing_title,
    )
    base.update(changes)
    return WholesaleLine.objects.create(**base)


@pytest.mark.django_db
def test_advice_is_asked_only_for_title_pairs_that_would_pass_and_moves_nothing():
    run = WholesaleRun.objects.create(source_ref="s.csv", fee_version="v", policy={})
    wanted = _line(run, 2)
    _line(run, 3, title_pair=False)                          # held for something a title cannot settle
    _line(run, 4, held_reasons=["profit is under the minimum"])  # a yes would still not buy it
    _line(run, 5, status="excluded")
    assert [l.line_no for l in pending(run)] == [2]
    counts = adjudicate(run, model(answer(GOOD)))
    wanted.refresh_from_db()
    assert counts == {"same": 1, "different": 0, "unsure": 0}
    assert (wanted.status, wanted.model_verdict, wanted.match_kind, wanted.approved_at, wanted.decided_at) == ("review", "same", "", None, None)
    assert adjudicate(run, model()) == {"same": 0, "different": 0, "unsure": 0}  # nothing is asked twice


@pytest.mark.django_db
def test_a_run_of_questions_that_fails_part_way_keeps_what_it_got():
    run = WholesaleRun.objects.create(source_ref="s.csv", fee_version="v", policy={})
    _line(run, 2)
    _line(run, 3)
    with pytest.raises(AdjudicatorError):
        adjudicate(run, model(answer(GOOD), Reply(400)))
    assert [l.line_no for l in pending(run)] == [3]


def test_every_pair_of_the_evaluation_set_is_one_the_rules_send_to_a_person():
    pairs = eval_adjudicator.load_pairs()
    assert len(pairs) >= 60 and {label for label, _ in pairs} == {"same", "different"}
    for label, pair in pairs:
        ours = read_title(pair.supplier_title, pair.supplier_brand)
        got = match_by_title(ours, [{"title": pair.listing_title, "brand": pair.listing_brand}])
        assert got.kind == "review" and got.title_pair, (pair.supplier_title, pair.listing_title, got)


def test_the_evaluation_command_counts_what_the_model_said(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    pairs = eval_adjudicator.load_pairs()
    monkeypatch.setattr(requests, "Session", lambda: Session(*[answer(GOOD)] * len(pairs)))
    out = io.StringIO()
    call_command("eval_adjudicator", stdout=out)
    same = sum(label == "same" for label, _ in pairs)
    assert f"correct {same} of {len(pairs)}, unsure 0, wrong {len(pairs) - same}" in out.getvalue()
