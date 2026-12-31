"""The stock alerts page: signed in only, handled and reopened by POST, supplier text shown as text."""
import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse

from catalog.models import StockAlert
from catalog.wholesale import alerts
from catalog.wholesale.alerts import Problem

pytestmark = pytest.mark.django_db

HOSTILE = "<script>alert(1)</script>"


@pytest.fixture
def stored():
    alerts.sync("127.0.0.1:1", [
        Problem(kind="short", sku=HOSTILE, shipment_id="S100", units=4, figures={}, message="4 units short on S100", action="File a claim."),
        Problem(kind="expiring", sku="CV-SOAP", lot="L9", expires="2027-02-01", units=12, figures={}, message="up to 12 units", action="Sell them first."),
    ], lambda a: True)
    return {a.kind: a for a in StockAlert.objects.all()}


@pytest.fixture
def signed_in():
    client = Client()
    client.force_login(User.objects.create_user("buyer", password="local-test-only"))
    return client


def page(client, query=""):
    return client.get(reverse("wholesale-alerts") + query).content.decode()


def test_a_stranger_is_asked_to_sign_in_and_cannot_handle(stored):
    response = Client().get(reverse("wholesale-alerts"))
    assert response.status_code == 302 and response.url.startswith("/wholesale/login/")
    Client().post(reverse("wholesale-alert-handle", args=[stored["short"].pk]), {"units": "4"})
    assert StockAlert.objects.get(kind="short").handled_at is None


def test_the_open_list_names_the_sku_the_numbers_and_what_to_do(stored, signed_in):
    body = page(signed_in)
    for text in ("Open (2)", "Handled (0)", "CV-SOAP", "lot L9", "shipment S100", "4 units short on S100", "File a claim."):
        assert text in body
    assert HOSTILE not in body and "&lt;script&gt;" in body


def test_marking_handled_moves_the_row_and_reopen_brings_it_back(stored, signed_in):
    pk = stored["short"].pk
    response = signed_in.post(reverse("wholesale-alert-handle", args=[pk]), {"units": "4", "show": "open", "page": "1"})
    assert response.status_code == 302 and response.url.endswith("?show=open&page=1")
    assert "4 units short on S100" not in page(signed_in) and "Open (1)" in page(signed_in)
    handled = page(signed_in, "?show=handled")
    assert "4 units short on S100" in handled and "by buyer" in handled
    signed_in.post(reverse("wholesale-alert-reopen", args=[pk]), {"show": "handled"})
    assert "Open (2)" in page(signed_in)


def test_a_stale_number_answers_409_and_a_get_or_a_missing_token_changes_nothing(stored, signed_in):
    url = reverse("wholesale-alert-handle", args=[stored["short"].pk])
    assert signed_in.post(url, {"units": "3"}).status_code == 409
    assert signed_in.post(url, {}).status_code == 400
    assert signed_in.get(url).status_code == 405
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(User.objects.get(username="buyer"))
    assert strict.post(url, {"units": "4"}).status_code == 403
    assert signed_in.post(reverse("wholesale-alert-handle", args=[999999]), {"units": "4"}).status_code == 404
    assert StockAlert.objects.filter(handled_at__isnull=False).count() == 0


def test_a_cleared_row_is_listed_apart(stored, signed_in):
    alerts.sync("127.0.0.1:1", [], lambda a: a.kind == "short")
    assert "a later read no longer showed it" in page(signed_in, "?show=cleared")
    assert "Cleared (1)" in page(signed_in) and "Open (1)" in page(signed_in)


def test_alerts_of_more_than_one_account_say_which_is_which(stored, signed_in):
    assert page(signed_in).count("127.0.0.1:1") == 1  # one account: named once, in the line above the table
    alerts.sync("marketplace.walmartapis.com", [
        Problem(kind="short", sku="CV-SOAP", shipment_id="S100", units=2, figures={}, message="2 units short", action="File a claim."),
    ], lambda a: True)
    body = page(signed_in)
    assert body.count("127.0.0.1:1") == 3 and body.count("marketplace.walmartapis.com") == 2  # the line above, then each row
