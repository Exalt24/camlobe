"""The buyer's pages: signed in only, changes by POST with a CSRF token, supplier text shown as text."""
import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from catalog.models import WholesaleLine, WholesaleRun

pytestmark = pytest.mark.django_db

HOSTILE = "<script>alert(1)</script> Trail Mix"


@pytest.fixture
def run():
    made = WholesaleRun.objects.create(source_ref="supplier.csv", status="succeeded", fee_version="v1", policy={}, rows_read=3)
    common = dict(run=made, case_cost_cents=2400, units_per_case=12)
    WholesaleLine.objects.create(
        line_no=2, status="shortlist", title=HOSTILE, item_title="Trail Mix 8 oz", match_kind="gtin", profit_cents=864,
        price_cents=1999, cash_at_risk_cents=4080, **common,
    )
    WholesaleLine.objects.create(line_no=3, status="review", title="Held item", item_title="Offered listing", review_reason="title score 0.60 is below 0.90", model_verdict="different", model_reason="Another flavour.", **common)
    WholesaleLine.objects.create(line_no=4, status="excluded", title="Refused item", reasons=["gated brand: Northvale", "no pack size"], **common)
    return made


@pytest.fixture
def signed_in():
    client = Client(enforce_csrf_checks=False)
    client.force_login(User.objects.create_user("buyer", password="local-test-only"))
    return client


def line(run, n):
    return run.lines.get(line_no=n)


@pytest.mark.parametrize("name, args", [("wholesale-runs", []), ("wholesale-run", [1]), ("wholesale-purchase-list", [1])])
def test_a_page_asks_a_stranger_to_sign_in(name, args):
    response = Client().get(reverse(name, args=args))
    assert response.status_code == 302 and response.url.startswith("/wholesale/login/")


def test_signing_in_with_a_password_lands_on_the_runs():
    User.objects.create_user("buyer", password="local-test-only")
    response = Client().post("/wholesale/login/", {"username": "buyer", "password": "local-test-only"})
    assert response.status_code == 302 and response.url == "/wholesale/"


def test_the_three_lists_show_their_rows_reasons_and_advice(run, signed_in):
    base = reverse("wholesale-run", args=[run.pk])
    short = signed_in.get(base).content.decode()
    assert "Shortlist (1)" in short and "Needs review (1)" in short and "Excluded (1)" in short and "$8.64" in short
    review = signed_in.get(base + "?tab=review").content.decode()
    assert "title score 0.60 is below 0.90" in review and "Another flavour." in review and "Offered listing" in review
    excluded = signed_in.get(base + "?tab=excluded").content.decode()
    assert "gated brand: Northvale" in excluded and "no pack size" in excluded
    assert "supplier.csv" in signed_in.get("/wholesale/").content.decode()


def test_supplier_text_is_shown_and_never_run(run, signed_in):
    body = signed_in.get(reverse("wholesale-run", args=[run.pk])).content.decode()
    assert "<script>alert(1)</script>" not in body and "&lt;script&gt;" in body


def test_approving_puts_the_row_on_the_downloaded_list_and_withdrawing_takes_it_off(run, signed_in):
    target = line(run, 2)
    download = reverse("wholesale-purchase-list", args=[run.pk])
    assert signed_in.get(download).content.decode().count("\n") == 1
    response = signed_in.post(reverse("wholesale-approve", args=[target.pk]), {"tab": "shortlist", "page": "1"})
    assert response.status_code == 302 and response.url.endswith("?tab=shortlist&page=1")
    assert "buyer" in signed_in.get(download).content.decode()
    signed_in.post(reverse("wholesale-withdraw", args=[target.pk]))
    assert signed_in.get(download).content.decode().count("\n") == 1


def test_a_get_changes_nothing(run, signed_in):
    target = line(run, 2)
    assert signed_in.get(reverse("wholesale-approve", args=[target.pk])).status_code == 405
    target.refresh_from_db()
    assert target.approved_at is None


def test_a_post_without_the_csrf_token_is_refused(run):
    client = Client(enforce_csrf_checks=True)
    client.force_login(User.objects.create_user("buyer", password="local-test-only"))
    assert client.post(reverse("wholesale-approve", args=[line(run, 2).pk])).status_code == 403
    assert line(run, 2).approved_at is None


def test_a_stranger_cannot_approve(run):
    response = Client().post(reverse("wholesale-approve", args=[line(run, 2).pk]))
    assert response.status_code == 302 and line(run, 2).approved_at is None


def test_approving_what_is_not_shortlisted_answers_409_and_changes_nothing(run, signed_in):
    response = signed_in.post(reverse("wholesale-approve", args=[line(run, 4).pk]))
    assert response.status_code == 409 and line(run, 4).approved_at is None
    assert signed_in.post(reverse("wholesale-approve", args=[999999])).status_code == 404


@pytest.mark.parametrize(
    "match_kind, hazmat, button, reason",
    [
        ("", False, ">Same product</button>", "a person said the listing is a different product"),
        ("gtin", True, ">Not hazmat</button>", "a person said the item is hazmat"),
        ("", True, ">Same product, not hazmat</button>", "a person did not confirm both the product and that it is not hazmat"),
    ],
)
def test_the_question_put_to_the_person_says_what_a_yes_confirms(run, signed_in, match_kind, hazmat, button, reason):
    target = line(run, 3)
    target.match_kind = match_kind
    if hazmat:
        target.review_reason = WholesaleLine.HAZMAT_UNSTATED
    target.save()
    assert button in signed_in.get(reverse("wholesale-run", args=[run.pk]) + "?tab=review").content.decode()
    signed_in.post(reverse("wholesale-decide", args=[target.pk]), {"same": "no"})
    target.refresh_from_db()
    assert target.reasons == [reason]


def test_a_review_answer_needs_yes_or_no_and_moves_the_row(run, signed_in):
    target = line(run, 3)
    url = reverse("wholesale-decide", args=[target.pk])
    assert signed_in.post(url, {"same": "maybe"}).status_code == 400
    assert signed_in.post(url, {"same": "no", "tab": "review"}).status_code == 302
    target.refresh_from_db()
    assert target.status == "excluded" and target.decided_by.username == "buyer"
