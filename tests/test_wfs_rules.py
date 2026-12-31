"""The alert rules: each case that must alert beside the near miss that must not."""
from datetime import date, timedelta

import pytest

from catalog.wholesale.lots import Lot
from catalog.wholesale.wfs_client import Movement, Shipment, ShipmentItem, Stock
from catalog.wholesale.wfs_rules import find, report_day

TODAY = date(2027, 1, 1)


def run(shipments=(), items=(), stock=(), movements=(), lots=(), **kwargs):
    return find(list(shipments), list(items), list(stock), list(movements), list(lots), TODAY, **kwargs)


def one(problems):
    assert len(problems) == 1, problems
    return problems[0]


def received(shipped, got, damaged=0, status="CLOSED", sku="BM-1"):
    return run([Shipment("S1", status)], [ShipmentItem("S1", sku, shipped, got, damaged)])


def movement(sku="BM-1", start=100, received=0, sold=0, lost=0, found=0, undelivered=0, transferred=0, returned=0, removed=0, end=None):
    if end is None:
        end = start + received + found + undelivered - sold - lost - transferred - returned - removed
    return Movement(sku, start, received, sold, lost, found, undelivered, transferred, returned, removed, end)


# ---- shipped against received ----------------------------------------------------------------------------------------


def test_a_closed_shipment_that_arrived_whole_raises_nothing():
    assert received(48, 48) == []


def test_short_received_names_the_sku_the_shipment_the_numbers_and_what_to_do():
    p = one(received(48, 40))
    assert (p.kind, p.sku, p.shipment_id, p.units) == ("short", "BM-1", "S1", 8)
    assert p.figures == {"shipped": 48, "received": 40, "damaged": 0}
    for text in ("BM-1", "S1", "48", "40", "8"):
        assert text in p.message
    assert "S1" in p.action and "8" in p.action


def test_over_received():
    p = one(received(48, 50))
    assert (p.kind, p.units) == ("over", 2)


def test_damaged_units_are_their_own_alert_and_are_not_counted_short_as_well():
    p = one(received(48, 45, damaged=3))
    assert (p.kind, p.units) == ("damaged", 3)
    kinds = {q.kind: q.units for q in received(48, 40, damaged=3)}
    assert kinds == {"short": 5, "damaged": 3}
    assert {q.kind: q.units for q in received(48, 48, damaged=3)} == {"over": 3, "damaged": 3}


@pytest.mark.parametrize("status", ["AWAITING_DELIVERY", "RECEIVING_IN_PROGRESS", "RECEIVED", "TRANSFER_IN_PROGRESS", "SUBMITTED"])
def test_short_and_over_wait_until_the_shipment_is_closed(status):
    assert received(48, 10, status=status) == [] and received(48, 50, status=status) == []


def test_damage_is_reported_before_the_shipment_closes_and_a_cancelled_shipment_says_nothing():
    assert one(received(48, 10, damaged=2, status="RECEIVING_IN_PROGRESS")).kind == "damaged"
    assert received(48, 0, damaged=2, status="CANCELLED") == []


def test_a_single_unit_is_not_written_as_units():
    for problems in (received(48, 47), received(48, 49), received(48, 47, damaged=1), run(movements=[movement(start=9, lost=1, removed=1)])):
        for p in problems:
            assert "1 units" not in p.message + p.action, p.message + " " + p.action


def test_two_lines_of_one_sku_on_a_shipment_are_added_up_before_judging():
    items = [ShipmentItem("S1", "BM-1", 10, 12, 0), ShipmentItem("S1", "BM-1", 10, 8, 0)]
    assert run([Shipment("S1", "CLOSED")], items) == []


def test_the_same_sku_on_two_shipments_is_judged_per_shipment():
    shipments = [Shipment("S1", "CLOSED"), Shipment("S2", "CLOSED")]
    items = [ShipmentItem("S1", "BM-1", 10, 12, 0), ShipmentItem("S2", "BM-1", 10, 8, 0)]
    assert {(p.shipment_id, p.kind) for p in run(shipments, items)} == {("S1", "over"), ("S2", "short")}


# ---- expiry ----------------------------------------------------------------------------------------------------------


def expiring(days, units=20, on_hand=50, inbound=0, **kwargs):
    lots = [Lot("BM-1", "L1", TODAY + timedelta(days=days), units)]
    return run(stock=[Stock("BM-1", on_hand, inbound, 0)], lots=lots, **kwargs)


def test_stock_expiring_within_the_window_is_alerted_and_a_day_beyond_it_is_not():
    p = one(expiring(90))
    assert (p.kind, p.sku, p.lot, p.units, p.expires) == ("expiring", "BM-1", "L1", 20, "2027-04-01")
    assert expiring(91) == []
    assert expiring(31, expiry_days=30) == [] and one(expiring(30, expiry_days=30)).units == 20


@pytest.mark.parametrize(
    "days, stage, words",
    [
        (90, 1, "Sell it through"), (61, 1, "Sell it through"), (60, 2, "no longer receive"), (31, 2, "no longer receive"),
        (30, 3, "removal order"), (0, 3, "removal order"), (-1, 4, "expired"),
    ],
)
def test_the_advice_follows_walmarts_two_cut_offs(days, stage, words):
    p = one(expiring(days))
    assert p.stage == stage and words in p.action


def test_the_units_at_risk_are_no_more_than_are_at_walmart_or_on_the_way():
    assert one(expiring(10, units=20, on_hand=6)).units == 6
    assert one(expiring(10, units=20, on_hand=6, inbound=4)).units == 10
    assert expiring(10, on_hand=0) == []
    assert run(lots=[Lot("GONE", "L1", TODAY, 5)]) == []  # no stock row: nothing left at Walmart


def test_the_figures_of_an_expiry_alert_do_not_change_just_because_a_day_passed():
    lots = [Lot("BM-1", "L1", date(2027, 3, 1), 20)]
    stock = [Stock("BM-1", 50, 0, 0)]
    first = one(find([], [], stock, [], lots, date(2027, 1, 1)))
    later = one(find([], [], stock, [], lots, date(2027, 1, 2)))
    assert (first.figures, first.units, first.message) == (later.figures, later.units, later.message)


# ---- the month's movements and the count on hand ---------------------------------------------------------------------


def test_lost_units_net_of_found_ones():
    moved = movement(lost=5, found=2)
    p = one(run(stock=[Stock("BM-1", moved.end, 0, 0)], movements=[moved]))
    assert (p.kind, p.units, p.period) == ("lost", 3, "2026-12")
    fine = movement(lost=2, found=2)
    assert run(stock=[Stock("BM-1", fine.end, 0, 0)], movements=[fine]) == []


def test_units_removed_from_the_warehouse_are_unsellable_units():
    moved = movement(removed=4)
    p = one(run(stock=[Stock("BM-1", moved.end, 0, 0)], movements=[moved]))
    assert (p.kind, p.units, p.period, p.shipment_id) == ("damaged", 4, "2026-12", "")


def on_hand(count, moving=0, **moved):
    m = movement(**moved)
    return run(stock=[Stock("BM-1", count, 0, moving)], movements=[m])


def test_a_count_on_hand_that_differs_from_the_report_by_more_than_recent_sales_is_a_mismatch():
    # 31 units sold over 31 days is one a day: two days of sales are allowed for orders since the report's midnight
    assert on_hand(69 - 2, sold=31) == [] and on_hand(69 + 2, sold=31) == []
    p = one(on_hand(69 - 3, sold=31))
    assert (p.kind, p.units, p.sku) == ("mismatch", 3, "BM-1")
    assert p.figures["report_end"] == 69 and p.figures["on_hand"] == 66
    assert one(on_hand(69 + 3, sold=31)).units == 3


def test_a_fast_seller_is_allowed_a_wider_gap():
    assert on_hand(380 - 40, start=1000, sold=620) == []  # 20 a day
    assert one(on_hand(380 - 41, start=1000, sold=620)).units == 41


def test_units_being_moved_between_warehouses_are_not_on_the_reports_shelves():
    assert on_hand(100, moving=30, transferred=30) == []


def test_the_mismatch_shows_what_was_shipped_and_received_too():
    moved = movement(start=0, received=40)
    problems = run(
        [Shipment("S1", "CLOSED")], [ShipmentItem("S1", "BM-1", 48, 40, 0)], [Stock("BM-1", 31, 0, 0)], [moved],
    )
    p = next(p for p in problems if p.kind == "mismatch")
    assert p.figures == {"shipped": 48, "received": 40, "report_end": 40, "on_hand": 31, "unexplained_in_report": 0}
    assert "48" in p.message and "40" in p.message and "31" in p.message


def test_a_report_whose_columns_do_not_add_up_to_its_own_ending_is_a_mismatch():
    moved = movement(start=10, sold=2, end=5)  # 8 by its columns, 5 by its ending
    p = one(run(stock=[Stock("BM-1", 5, 0, 0)], movements=[moved]))
    assert (p.kind, p.units, p.figures["unexplained_in_report"]) == ("mismatch", 3, 3)


def test_a_sku_the_report_has_and_the_inventory_does_not_has_nothing_on_hand():
    assert one(run(movements=[movement(start=10)])).units == 10
    assert run(movements=[movement(start=0)]) == []


def test_a_sku_without_a_report_row_is_not_judged_on_its_count():
    assert run(stock=[Stock("NEW", 40, 0, 0)]) == []


def test_the_report_read_is_the_month_that_holds_yesterday():
    assert report_day(date(2027, 1, 1)) == date(2026, 12, 31)
    assert report_day(date(2027, 1, 2)) == date(2027, 1, 1)


def test_in_the_first_days_of_a_month_the_sales_rate_is_over_the_days_the_report_covers():
    m = movement(start=100, sold=10)  # two days of January at five a day
    stock = [Stock("BM-1", 90 - 10, 0, 0)]
    assert find([], [], stock, [m], [], date(2027, 1, 3)) == []
    assert one(find([], [], stock, [m], [], date(2027, 1, 31))).kind == "mismatch"


def test_no_problem_is_named_twice():
    shipments = [Shipment("S1", "CLOSED")]
    items = [ShipmentItem("S1", "BM-1", 48, 40, 3)]
    lots = [Lot("BM-1", "L1", TODAY, 5), Lot("BM-1", "", TODAY, 5), Lot("BM-1", "", TODAY + timedelta(days=1), 5)]
    problems = run(shipments, items, [Stock("BM-1", 9, 0, 0)], [movement(lost=1, removed=1)], lots)
    assert len({p.key for p in problems}) == len(problems) == 8
