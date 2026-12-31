"""A catalog file through the whole analyzer against the local Walmart stand-in, then the approval step. Made-up data."""
import csv
import io
import json
import random
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.utils import timezone

from catalog.demo import wholesale
from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.management.commands.wholesale_demo import NEVER_AUTOMATIC
from catalog.models import MarketLookup, WholesaleLine, WholesaleRun
from catalog.wholesale import approval
from catalog.wholesale.fees import FeeTable
from catalog.wholesale.gtin import check_digit
from catalog.wholesale.lookups import Lookups
from catalog.wholesale.pipeline import CatalogError, analyze
from catalog.wholesale.policy import Policy
from catalog.wholesale.walmart import WalmartClient, WalmartError

pytestmark = pytest.mark.django_db

HEADER = ["sku", "brand", "title", "upc", "pack", "case_cost", "category", "hazmat", "weight_lb"]


def upc(n: int) -> str:
    body = f"0712345{n:04d}"
    return body + check_digit(body)


def item(n: int, title: str, price="19.99", brand="Brightmill", category="Grocery", barcode: str | None = None, currency="USD"):
    return {
        "gtin14": (barcode or upc(n)).zfill(14), "itemId": str(n), "title": title, "brand": brand,
        "price": {"amount": price, "currency": currency}, "properties": {"categories": [category]},
    }


def supplier_row(n: int, title="Brightmill Trail Mix 8 oz", **changes):
    row = {"sku": f"S{n}", "brand": "Brightmill", "title": title, "upc": upc(n), "pack": "case of 12", "case_cost": "24.00",
           "category": "Grocery", "hazmat": "no", "weight_lb": "1.5"}
    row.update(changes)
    return [row[h] for h in HEADER]


def write(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


@pytest.fixture
def run_catalog(tmp_path):
    """Analyze these supplier rows against these listings; returns (run, lines by sku, stand-in)."""
    made = []

    def go(rows, items, demand=None, header=HEADER, **standin_args):
        standin = Standin(items, per_minute=60000, **standin_args).start()
        made.append(standin)
        catalog = write(tmp_path / "supplier.csv", header, rows)
        sales = demand if demand is not None else [[i["itemId"], 120, 3] for i in items]
        demand_file = write(tmp_path / "demand.csv", ["item_id", "monthly_sales", "sellers"], sales)
        lookups = Lookups(WalmartClient(CLIENT_ID, CLIENT_SECRET, standin.url))
        run = analyze(catalog, demand_file, lookups, Policy.load(), FeeTable.load(), batch_size=3)
        return run, {l.supplier_sku: l for l in run.lines.all()}, standin

    yield go
    for standin in made:
        standin.close()


def test_a_good_row_is_shortlisted_with_its_figures(run_catalog):
    run, lines, _ = run_catalog([supplier_row(1)], [item(1, "Brightmill Trail Mix, 8 oz")])
    line = lines["S1"]
    assert (line.status, line.match_kind, line.item_id) == ("shortlist", "gtin", "1")
    assert (line.price_cents, line.landed_cents, line.referral_cents, line.fulfillment_cents, line.profit_cents) == (1999, 340, 300, 495, 864)
    assert line.cash_at_risk_cents == 4080 and line.reasons == [] and line.approved_at is None
    assert run.status == "succeeded" and run.fee_version == "walmart-us-2026-12-31" and run.stats["search_requests"] == 1


@pytest.mark.parametrize(
    "changes, says",
    [
        ({"pack": "6x4 pk"}, "more than one count"),
        ({"case_cost": "N/A"}, "case cost"),
        ({"case_cost": "0"}, "case cost"),
        ({"weight_lb": ""}, "unit weight"),
        ({"brand": "Northvale"}, "gated brand"),
        ({"hazmat": "yes"}, "hazmat"),
        ({"category": "Appliances - Major"}, "restricted category"),
        ({"title": ""}, "no title"),
    ],
)
def test_a_row_the_supplier_file_alone_rules_out_costs_no_request(run_catalog, changes, says):
    run, lines, standin = run_catalog([supplier_row(1, **changes)], [item(1, "Brightmill Trail Mix 8 oz")])
    assert lines["S1"].status == "excluded" and any(says in r for r in lines["S1"].reasons), lines["S1"].reasons
    assert run.stats["search_requests"] == 0 and standin.stats["search_requests"] == 0


@pytest.mark.parametrize(
    "listed, demand, says",
    [
        (item(1, "Brightmill Trail Mix 8 oz", price="7.00"), None, "profit"),
        (item(1, "Brightmill Trail Mix 8 oz"), [], "no demand figure"),
        (item(1, "Brightmill Trail Mix 8 oz", currency="CAD"), None, "no USD price"),
        (item(1, "Brightmill Trail Mix 8 oz", category="Jewelry and Precious Metals"), None, "listing is in a restricted category"),
    ],
)
def test_a_row_the_listing_rules_out_says_why(run_catalog, listed, demand, says):
    _, lines, _ = run_catalog([supplier_row(1)], [listed], demand=demand)
    assert lines["S1"].status == "excluded" and any(says in r for r in lines["S1"].reasons), lines["S1"].reasons


def test_no_listing_is_excluded_and_a_near_title_is_only_offered_for_review(run_catalog):
    other = item(9, "Brightmill Trail Mix 8 oz")  # same words, another barcode
    _, lines, _ = run_catalog([supplier_row(1), supplier_row(2, title="Corvale Gel Pens 12 count", brand="Corvale")], [other])
    assert lines["S1"].status == "review" and "no listing answers the supplier's barcode" in lines["S1"].review_reason
    assert lines["S1"].match_kind == "" and lines["S1"].title_pair
    assert lines["S2"].status == "excluded" and "no listing" in lines["S2"].reasons[0]


def test_a_broken_barcode_is_never_matched_by_itself_and_its_problem_is_shown(run_catalog):
    bad = upc(1)[:-1] + str((int(upc(1)[-1]) + 1) % 10)
    _, lines, _ = run_catalog([supplier_row(1, upc=bad)], [item(1, "Brightmill Trail Mix 8 oz")])
    assert lines["S1"].status == "review" and "check digit" in lines["S1"].review_reason


def test_a_row_without_a_barcode_is_matched_by_an_identical_title(run_catalog):
    _, lines, _ = run_catalog([supplier_row(1, upc="")], [item(1, "Trail Mix 8 oz Brightmill")])
    assert (lines["S1"].status, lines["S1"].match_kind, lines["S1"].match_score) == ("shortlist", "title", 1.0)


def test_a_case_gtin_is_searched_as_its_unit_and_held_for_review(run_catalog):
    body = "1" + upc(1).zfill(14)[1:13]
    _, lines, _ = run_catalog([supplier_row(1, upc=body + check_digit(body))], [item(1, "Brightmill Trail Mix 8 oz")])
    assert lines["S1"].status == "review" and "case GTIN-14" in lines["S1"].review_reason and not lines["S1"].title_pair


def test_a_multipack_listing_for_a_single_unit_is_held_and_priced_as_three(run_catalog):
    _, lines, _ = run_catalog([supplier_row(1)], [item(1, "Brightmill Trail Mix 8 oz (Pack of 3)", price="59.99")])
    line = lines["S1"]
    assert line.status == "review" and "pack of 3" in line.review_reason
    assert line.listing_pack == 3 and line.units_to_sell == 4 and line.landed_cents == 600 + 270 + 50


def test_a_supplier_unit_that_is_itself_a_three_pack_is_one_unit_per_listing(run_catalog):
    _, lines, _ = run_catalog(
        [supplier_row(1, title="Brightmill Trail Mix 8 oz 3-pack")], [item(1, "Brightmill Trail Mix 8 oz (Pack of 3)")]
    )
    line = lines["S1"]
    assert line.status == "shortlist" and line.units_to_sell == 12 and line.landed_cents == 200 + 90 + 50


def test_an_unstated_hazmat_flag_holds_a_row_that_would_otherwise_pass(run_catalog):
    _, lines, _ = run_catalog([supplier_row(1, hazmat="")], [item(1, "Brightmill Trail Mix 8 oz")])
    assert lines["S1"].status == "review" and "hazmat" in lines["S1"].review_reason and not lines["S1"].title_pair


def test_a_repeated_row_is_excluded_and_searched_once(run_catalog):
    run, lines, _ = run_catalog([supplier_row(1), supplier_row(1, sku="AGAIN")], [item(1, "Brightmill Trail Mix 8 oz")])
    assert lines["S1"].status == "shortlist" and "line 2" in lines["AGAIN"].reasons[0]
    assert run.stats["search_requests"] == 1


def test_columns_are_found_by_name_in_any_order_and_a_missing_one_fails_the_run(run_catalog):
    header = ["UPC", "Case Cost", "Title", "Pack Size", "Brand", "Unit Weight Lb", "Item No", "Hazmat"]
    row = [upc(1), "$24.00", "Brightmill Trail Mix 8 oz", "12x", "Brightmill", "1.5", "S1", "no"]
    _, lines, _ = run_catalog([row], [item(1, "Brightmill Trail Mix 8 oz")], header=header)
    assert lines["S1"].status == "shortlist"
    with pytest.raises(CatalogError, match="case_cost"):
        run_catalog([row], [], header=[h if h != "Case Cost" else "Cost" for h in header])
    failed = WholesaleRun.objects.order_by("-id").first()
    assert failed.status == "failed" and "case_cost" in failed.error


def test_a_second_run_asks_nothing_and_nothing_found_is_remembered_too(tmp_path):
    standin = Standin([item(1, "Brightmill Trail Mix 8 oz")], per_minute=60000).start()
    try:
        catalog = write(tmp_path / "s.csv", HEADER, [supplier_row(1), supplier_row(2, title="Corvale Gel Pens")])
        demand = write(tmp_path / "d.csv", ["item_id", "monthly_sales", "sellers"], [["1", 120, 3]])

        def once():
            lookups = Lookups(WalmartClient(CLIENT_ID, CLIENT_SECRET, standin.url), timedelta(hours=24))
            return analyze(catalog, demand, lookups, Policy.load(), FeeTable.load())

        first = once()
        assert first.stats["search_requests"] == 3  # two barcodes, and the words of the one not found
        second = once()
        assert second.stats["search_requests"] == 0 and second.stats["token_requests"] == 0 and second.stats["cache_hits"] == 3
        assert [l.status for l in second.lines.order_by("line_no")] == [l.status for l in first.lines.order_by("line_no")]
        MarketLookup.objects.update(fetched_at=timezone.now() - timedelta(hours=25))
        assert once().stats["search_requests"] == 3  # too old to use
    finally:
        standin.close()


def test_a_run_that_dies_keeps_what_it_already_asked_and_is_marked_failed(tmp_path):
    standin = Standin([item(n, "Brightmill Trail Mix 8 oz") for n in range(1, 6)], per_minute=60000, fail_every=4).start()
    try:
        catalog = write(tmp_path / "s.csv", HEADER, [supplier_row(n) for n in range(1, 6)])
        demand = write(tmp_path / "d.csv", ["item_id", "monthly_sales", "sellers"], [])
        client = WalmartClient(CLIENT_ID, CLIENT_SECRET, standin.url, attempts=1)
        with pytest.raises(WalmartError):
            analyze(catalog, demand, Lookups(client), Policy.load(), FeeTable.load())
        run = WholesaleRun.objects.get()
        assert run.status == "failed" and "503" in run.error and MarketLookup.objects.count() == 3
    finally:
        standin.close()


def test_the_cache_of_one_server_never_answers_for_another(tmp_path):
    a, b = Lookups(WalmartClient("i", "s", "http://localhost:1111")), Lookups(WalmartClient("i", "s", "http://localhost:2222"))
    assert a.key({"upc": "036000291452"}) != b.key({"upc": "036000291452"})


# ---- the generated catalog: every row accounted for, no wrong automatic match ---------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_on_a_generated_catalog_no_automatic_match_is_wrong_and_every_exclusion_says_why(tmp_path, seed):
    paths = wholesale.generate(900, tmp_path, seed=seed)
    truth = {int(r["line_no"]): r for r in csv.DictReader(open(paths["truth.csv"], encoding="utf-8"))}
    standin = Standin.from_file(paths["marketplace.json"], per_minute=60000).start()
    try:
        lookups = Lookups(WalmartClient(CLIENT_ID, CLIENT_SECRET, standin.url))
        run = analyze(paths["supplier.csv"], paths["demand.csv"], lookups, Policy.load(), FeeTable.load(), batch_size=250)
    finally:
        standin.close()
    lines = list(run.lines.all())
    assert sorted(l.line_no for l in lines) == sorted(truth)
    automatic = [l for l in lines if l.match_kind in ("gtin", "title")]
    assert len(automatic) > 300 and [l.line_no for l in automatic if l.item_id != truth[l.line_no]["item_id"]] == []
    assert [l.line_no for l in lines if l.status == "shortlist" and truth[l.line_no]["kind"] in NEVER_AUTOMATIC] == []
    assert all(l.reasons for l in lines if l.status == "excluded")
    assert all(l.review_reason for l in lines if l.status == "review")
    assert all(l.profit_cents >= 200 and l.months_of_cover <= 3 for l in lines if l.status == "shortlist")
    assert {l.status for l in lines} == {"shortlist", "review", "excluded"}


def test_the_generator_gives_the_same_files_for_the_same_seed_and_refuses_too_many_rows(tmp_path):
    first = wholesale.generate(200, tmp_path / "a", seed=5)
    second = wholesale.generate(200, tmp_path / "b", seed=5)
    assert all(first[name].read_bytes() == second[name].read_bytes() for name in first)
    with pytest.raises(ValueError):
        wholesale.generate(wholesale.LARGEST + 1, tmp_path / "c")


def test_the_demo_command_runs_twice_and_reports_no_wrong_match(tmp_path):
    out = io.StringIO()
    call_command("wholesale_demo", rows=300, out=str(tmp_path), repeat=True, stdout=out)
    text = out.getvalue()
    assert "automatic matches that are wrong: 0 of" in text and "item search=0 " in text


def test_the_analyze_command_takes_its_secret_from_the_environment(tmp_path, monkeypatch):
    standin = Standin([item(1, "Brightmill Trail Mix 8 oz")], per_minute=60000).start()
    try:
        catalog = write(tmp_path / "s.csv", HEADER, [supplier_row(1)])
        demand = write(tmp_path / "d.csv", ["item_id", "monthly_sales", "sellers"], [["1", 120, 3]])
        monkeypatch.setenv("WALMART_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("WALMART_CLIENT_SECRET", CLIENT_SECRET)
        out = io.StringIO()
        call_command("analyze_catalog", str(catalog), demand=str(demand), base_url=standin.url, stdout=out)
        assert "shortlist=1" in out.getvalue() and CLIENT_SECRET not in out.getvalue()
    finally:
        standin.close()


# ---- approval ------------------------------------------------------------------------------------------------------


@pytest.fixture
def buyer():
    return User.objects.create_user("buyer", password="local-test-only")


def test_nothing_is_on_the_purchase_list_until_a_person_approves(run_catalog, buyer):
    run, lines, _ = run_catalog([supplier_row(1)], [item(1, "Brightmill Trail Mix 8 oz")])
    assert approval.purchase_list(run).count("\n") == 1  # the header alone
    approval.approve(lines["S1"].pk, buyer)
    listed = list(csv.DictReader(io.StringIO(approval.purchase_list(run))))
    assert [(r["supplier_sku"], r["case_cost"], r["cash_at_risk"], r["approved_by"]) for r in listed] == [("S1", "$24.00", "$40.80", "buyer")]
    approval.withdraw(lines["S1"].pk)
    assert approval.purchase_list(run).count("\n") == 1
    with pytest.raises(approval.NotAllowed):
        approval.withdraw(lines["S1"].pk)


def test_an_excluded_or_unreviewed_line_cannot_be_approved_even_behind_the_code(run_catalog, buyer):
    _, lines, _ = run_catalog(
        [supplier_row(1, hazmat="yes"), supplier_row(2, hazmat="")],
        [item(2, "Brightmill Trail Mix 8 oz")],
    )
    for sku in ("S1", "S2"):
        with pytest.raises(approval.NotAllowed):
            approval.approve(lines[sku].pk, buyer)
        with pytest.raises(IntegrityError), transaction.atomic():
            WholesaleLine.objects.filter(pk=lines[sku].pk).update(approved_at=timezone.now(), approved_by=buyer)


def test_confirming_a_review_shortlists_it_only_when_its_numbers_pass(run_catalog, buyer):
    _, lines, _ = run_catalog(
        # rows 1 and 3 are held for the hazmat flag; row 2's listing multiplies it by three at a price that loses money
        [supplier_row(1, hazmat=""), supplier_row(2), supplier_row(3, hazmat="")],
        [item(1, "Brightmill Trail Mix 8 oz"), item(2, "Brightmill Trail Mix 8 oz (Pack of 3)", price="9.00"), item(3, "Brightmill Trail Mix 8 oz")],
    )
    assert lines["S2"].status == "review" and lines["S2"].held_reasons
    cleared = approval.decide(lines["S1"].pk, buyer, same=True)
    assert (cleared.status, cleared.match_kind) == ("shortlist", "gtin")  # the match was never in doubt
    failed = approval.decide(lines["S2"].pk, buyer, same=True)
    assert failed.status == "excluded" and "profit" in failed.reasons[0] and failed.match_kind == "confirmed"
    refused = approval.decide(lines["S3"].pk, buyer, same=False)
    assert refused.status == "excluded" and refused.reasons == ["a person said the item is hazmat"]
    with pytest.raises(approval.NotAllowed):
        approval.decide(lines["S1"].pk, buyer, same=False)  # answered once


@pytest.mark.parametrize("seed", range(5))
def test_after_any_order_of_actions_the_list_is_exactly_the_approved_shortlist(run_catalog, buyer, seed):
    rows = [supplier_row(n, hazmat="" if n % 2 else "no") for n in range(1, 7)]
    items = [item(n, "Brightmill Trail Mix 8 oz", price="7.00" if n % 3 == 0 else "19.99") for n in range(1, 7)]
    run, lines, _ = run_catalog(rows, items)
    rng = random.Random(seed)
    approved: set[str] = set()
    for _ in range(60):
        sku = rng.choice(sorted(lines))
        verb = rng.choice(["approve", "withdraw", "yes", "no"])
        try:
            if verb == "approve":
                approval.approve(lines[sku].pk, buyer)
                approved.add(sku)
            elif verb == "withdraw":
                approval.withdraw(lines[sku].pk)
                approved.remove(sku)
            else:
                approval.decide(lines[sku].pk, buyer, same=verb == "yes")
        except approval.NotAllowed:
            pass
        listed = {r["supplier_sku"] for r in csv.DictReader(io.StringIO(approval.purchase_list(run)))}
        assert listed == approved
        assert not run.lines.filter(approved_at__isnull=False).exclude(status="shortlist").exists()


def test_a_supplier_title_that_looks_like_a_formula_is_defused_in_the_purchase_list(run_catalog, buyer):
    title = '=HYPERLINK("http://x") Brightmill Trail Mix 8 oz'
    run, lines, _ = run_catalog([supplier_row(1, title=title)], [item(1, "Brightmill Trail Mix 8 oz")])
    approval.approve(lines["S1"].pk, buyer)
    assert list(csv.DictReader(io.StringIO(approval.purchase_list(run))))[0]["title"] == "'" + title
