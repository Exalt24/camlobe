"""Stored stock alerts: one row per problem however often it is read, handled by a named person, opened again only when the
number at stake grows, and marked cleared (never deleted) when a later read no longer shows the problem."""
import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone

from catalog.models import StockAlert
from catalog.wholesale import alerts
from catalog.wholesale.alerts import NotAllowed, Problem

pytestmark = pytest.mark.django_db


def problem(units=5, kind="short", sku="BM-1", shipment_id="S1", lot="", expires=""):
    return Problem(
        kind=kind, sku=sku, shipment_id=shipment_id, lot=lot, expires=expires, units=units,
        figures={"units": units}, message=f"{sku} is {units} short", action="File a claim.",
    )


def everything(alert):
    return True


def sync(*problems, account="standin", covers=everything):
    return alerts.sync(account, list(problems), covers)


@pytest.fixture
def buyer():
    return User.objects.create_user("buyer", password="local-test-only")


def test_the_same_problem_read_twice_is_one_row():
    assert sync(problem()).new == 1
    first = StockAlert.objects.get()
    again = sync(problem())
    assert (again.new, again.changed, again.cleared) == (0, 0, 0)
    row = StockAlert.objects.get()
    assert row.first_seen == first.first_seen and row.last_seen > first.last_seen


def test_another_shipment_sku_kind_lot_expiry_date_or_account_is_another_problem():
    made = [
        problem(), problem(shipment_id="S2"), problem(sku="BM-2"), problem(kind="over"),
        problem(kind="expiring", shipment_id="", lot="L1", expires="2027-02-01"),
        problem(kind="expiring", shipment_id="", lot="L2", expires="2027-02-01"),
        problem(kind="expiring", shipment_id="", lot="L1", expires="2027-03-01"),
    ]
    assert sync(*made).new == 7
    assert sync(problem(), account="marketplace.walmartapis.com").new == 1
    assert StockAlert.objects.count() == 8


def test_two_identifiers_that_only_look_alike_when_joined_stay_two_problems():
    assert sync(problem(sku="A|B", shipment_id="C"), problem(sku="B", shipment_id="C|A")).new == 2


def test_changed_numbers_update_the_row():
    sync(problem(5))
    assert sync(problem(3)).changed == 1
    row = StockAlert.objects.get()
    assert (row.units, row.figures, row.message) == (3, {"units": 3}, "BM-1 is 3 short")


def test_handling_keeps_a_row_handled_until_its_number_grows(buyer):
    sync(problem(5))
    alerts.handle(StockAlert.objects.get().pk, buyer, 5)
    row = StockAlert.objects.get()
    assert row.handled_by == buyer and row.handled_at and row.handled_units == 5
    for units in (5, 4, 5):  # the same, smaller, and back up to what was handled
        sync(problem(units))
        assert StockAlert.objects.get().handled_at is not None
    assert sync(problem(6)).reopened == 1
    row = StockAlert.objects.get()
    assert row.handled_at is None and row.handled_by is None and row.handled_units == 5


def test_a_more_urgent_stage_opens_a_handled_row_again_at_the_same_number(buyer):
    early = Problem(kind="expiring", sku="BM-1", lot="L1", expires="2027-03-01", units=5, stage=1, figures={}, message="m", action="a")
    later = Problem(kind="expiring", sku="BM-1", lot="L1", expires="2027-03-01", units=5, stage=3, figures={}, message="m", action="b")
    sync(early)
    alerts.handle(StockAlert.objects.get().pk, buyer, 5)
    assert sync(early).reopened == 0
    assert sync(later).reopened == 1
    row = StockAlert.objects.get()
    assert row.handled_at is None and row.action == "b"


def test_a_number_that_changed_since_the_page_was_read_cannot_be_handled(buyer):
    sync(problem(9))
    with pytest.raises(NotAllowed, match="changed"):
        alerts.handle(StockAlert.objects.get().pk, buyer, 5)
    assert StockAlert.objects.get().handled_at is None


def test_handling_twice_keeps_the_first_name(buyer):
    sync(problem(5))
    pk = StockAlert.objects.get().pk
    alerts.handle(pk, buyer, 5)
    first = StockAlert.objects.get()
    alerts.handle(pk, User.objects.create_user("second", password="local-test-only"), 5)
    row = StockAlert.objects.get()
    assert row.handled_by == buyer and row.handled_at == first.handled_at


def test_reopen_takes_the_mark_off_and_only_off_a_handled_row(buyer):
    sync(problem(5))
    pk = StockAlert.objects.get().pk
    with pytest.raises(NotAllowed):
        alerts.reopen(pk)
    alerts.handle(pk, buyer, 5)
    alerts.reopen(pk)
    row = StockAlert.objects.get()
    assert row.handled_at is None and row.handled_by is None and row.handled_units is None


def test_a_problem_no_longer_found_is_cleared_and_kept(buyer):
    sync(problem())
    assert sync().cleared == 1
    row = StockAlert.objects.get()
    assert row.cleared_at is not None
    assert sync().cleared == 0 and StockAlert.objects.get().cleared_at == row.cleared_at
    with pytest.raises(NotAllowed, match="cleared"):
        alerts.handle(row.pk, buyer, row.units)
    assert sync(problem()).reopened == 1 and StockAlert.objects.get().cleared_at is None


def test_only_what_this_read_covered_can_be_cleared():
    sync(problem(shipment_id="S1"), problem(shipment_id="S2"))
    assert sync(covers=lambda alert: alert.shipment_id == "S1").cleared == 1
    assert StockAlert.objects.get(shipment_id="S2").cleared_at is None
    assert sync(account="another").cleared == 0


def test_a_handled_problem_that_clears_and_returns_unchanged_stays_handled(buyer):
    sync(problem(5))
    alerts.handle(StockAlert.objects.get().pk, buyer, 5)
    sync()
    assert sync(problem(5)).reopened == 0
    row = StockAlert.objects.get()
    assert row.cleared_at is None and row.handled_at is not None


def test_one_read_naming_a_problem_twice_is_an_error_and_nothing_is_stored():
    with pytest.raises(ValueError, match="twice"):
        sync(problem(1), problem(2))
    assert StockAlert.objects.count() == 0


def test_the_database_refuses_a_second_row_and_a_handled_row_without_a_name():
    sync(problem())
    row = StockAlert.objects.get()
    with pytest.raises(IntegrityError), transaction.atomic():
        StockAlert.objects.create(
            account=row.account, key=row.key, kind="short", sku="x", units=1, figures={}, message="m", action="a",
            first_seen=timezone.now(), last_seen=timezone.now(),
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        StockAlert.objects.filter(pk=row.pk).update(handled_at=timezone.now(), handled_units=5)
