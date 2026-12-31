"""The rules of the wholesale analyzer, each in both directions: what must be read and the near miss that must not be.

Money is checked against figures worked out by hand from the fee pages, not against what the code returns.
"""
from decimal import Decimal

import pytest

from catalog.wholesale.economics import Demand, Supply, evaluate
from catalog.wholesale.fees import FeeTable, TooHeavy
from catalog.wholesale.gtin import parse_barcode, search_params, unit_gtin_of_case
from catalog.wholesale.match import match_by_gtin, match_by_title
from catalog.wholesale.packs import parse_pack, title_pack
from catalog.wholesale.policy import Policy
from catalog.wholesale.titles import abbreviates, compare, read_title

FEES = FeeTable.load()
POLICY = Policy.load()


# ---- barcodes ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, gtin14",
    [
        ("036000291452", "00036000291452"),  # UPC-A
        ("0 36000 29145 2", "00036000291452"),
        ("'036000291452", "00036000291452"),
        ("4006381333931", "04006381333931"),  # EAN-13
        ("10614141000415", "10614141000415"),  # GTIN-14
    ],
)
def test_a_valid_barcode_is_kept_as_14_digits(raw, gtin14):
    assert parse_barcode(raw).gtin14 == gtin14 and not parse_barcode(raw).problem


@pytest.mark.parametrize(
    "raw, says",
    [
        ("036000291453", "check digit"),
        ("4006381333932", "check digit"),
        ("10614141000416", "check digit"),
        ("36000291452", "leading zero"),  # 11 digits: not repaired by guessing
        ("3.60003E+10", "scientific notation"),
        ("36000291452E+1", "scientific notation"),
        ("036000291452.0", "other than digits"),
        ("SKU-036000291452", "other than digits"),
        ("12345678", "8 digits"),
        ("000000000000", "check digit"),
    ],
)
def test_a_broken_barcode_is_refused_with_its_reason(raw, says):
    got = parse_barcode(raw)
    assert not got.gtin14 and says in got.problem and not got.missing


def test_an_empty_cell_is_missing_rather_than_broken():
    assert parse_barcode("  ").missing and parse_barcode(None).missing


def test_a_case_gtin_gives_the_unit_gtin_and_a_unit_gtin_gives_none():
    assert unit_gtin_of_case("10036000291459") == "00036000291452"
    assert unit_gtin_of_case("00036000291452") == ""
    assert unit_gtin_of_case("90036000291451") == ""  # indicator 9 is a variable measure item, not a case


def test_a_upc_is_searched_as_a_upc_and_anything_longer_as_a_gtin():
    assert search_params("00036000291452") == {"upc": "036000291452"}
    assert search_params("04006381333931") == {"gtin": "04006381333931"}


# ---- pack sizes ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, units",
    [
        ("case of 6", 6), ("Case of 6.", 6), ("12x", 12), ("x12", 12), ("pk/24", 24), ("PK 24", 24), ("24/cs", 24), ("24 ct", 24),
        ("24ct", 24), ("6-pack", 6), ("6pk", 6), ("pack of 4", 4), ("box of 10", 10), ("CS/12", 12), ("12/case", 12),
        ("12 per case", 12), ("12 pk/cs", 12), ("dozen", 12), ("2 dz", 24), ("each", 1), ("EA", 1), ("36", 36),
        ("12/16 oz", 12), ("6 x 355 ml", 6), ("24/12 fl oz", 24),
    ],
)
def test_a_pack_size_is_read(raw, units):
    assert parse_pack(raw) == parse_pack(str(units))
    assert parse_pack(raw).units == units


@pytest.mark.parametrize(
    "raw, says",
    [
        ("", "no pack size"), ("assorted", "not understood"), ("6x4 pk", "more than one count"), ("4 packs of 6", "more than one count"),
        ("2 x 12 ct x 3", "more than one count"), ("case of 0", "not plausible"), ("20000", "not plausible"), ("case", "not understood"),
        ("-6", "not understood"),
    ],
)
def test_a_pack_size_that_is_not_certain_is_refused(raw, says):
    got = parse_pack(raw)
    assert got.units == 0 and says in got.problem


def test_a_listing_title_states_its_pack_and_a_count_of_contents_is_not_a_pack():
    assert title_pack("Trail Mix 8 oz (Pack of 3)")[0] == 3
    assert title_pack("Trail Mix 8 oz, 6-Pack")[0] == 6
    assert title_pack("Trail Mix 8 oz")[0] == 1
    assert title_pack("Gel Pens, 24 count")[0] == 1
    assert "Pack" not in title_pack("Mix (Pack of 3)")[1]


# ---- titles and matching -------------------------------------------------------------------------------------------


def listing(title, brand="Brightmill", item_id="1", **extra):
    return {"itemId": item_id, "title": title, "brand": brand, "price": {"amount": "9.99", "currency": "USD"}, **extra}


OURS = read_title("Brightmill Summit Honey Cashew Trail Mix 8 oz", "Brightmill")


def test_the_same_product_worded_in_another_order_scores_one():
    got = compare(OURS, read_title("Trail Mix, Honey Cashew, Summit - 8 ounces", "BRIGHTMILL"))
    assert got.score == 1.0 and got.brands_agree and got.sizes_identical and not got.conflict


@pytest.mark.parametrize(
    "title, brand, conflict",
    [
        ("Summit Honey Cashew Trail Mix 16 oz", "Brightmill", "size differs"),
        ("Summit Honey Cashew Trail Mix 8 oz (Pack of 3)", "Brightmill", "pack differs"),
        ("Summit Honey Cashew Trail Mix 8 oz", "Corvale", "brand differs"),
    ],
)
def test_a_different_size_pack_or_brand_scores_zero_and_says_why(title, brand, conflict):
    got = compare(OURS, read_title(title, brand))
    assert got.score == 0.0 and conflict in got.conflict


def test_another_variant_scores_below_the_automatic_line():
    got = compare(OURS, read_title("Summit Cranberry Almond Trail Mix 8 oz", "Brightmill"))
    assert 0.40 <= got.score < 0.90


def test_abbreviations_bring_a_pair_to_a_person_and_never_match_it_by_themselves():
    short = read_title("Brightmill Smmt Hny Cshw Trl Mx 8 oz", "Brightmill")
    got = compare(short, read_title("Summit Honey Cashew Trail Mix 8 oz", "Brightmill"))
    assert got.score < 0.40 <= got.loose
    held = match_by_title(short, [listing("Brightmill Summit Honey Cashew Trail Mix, 8 oz")])
    assert held.kind == "review" and "below 0.90" in held.reason


@pytest.mark.parametrize(
    "a, b, yes",
    [("grnd", "ground", True), ("choc", "chocolate", True), ("rd", "red", False), ("tea", "coffee", False), ("oat", "goat", False), ("mint", "mint", False)],
)
def test_what_counts_as_an_abbreviation(a, b, yes):
    assert abbreviates(a, b) is yes


def test_a_title_with_no_barcode_and_one_clear_listing_is_matched():
    got = match_by_title(OURS, [listing("Brightmill Summit Honey Cashew Trail Mix, 8 oz")])
    assert got.kind == "title" and got.score == 1.0


@pytest.mark.parametrize(
    "items, kwargs, says",
    [
        ([listing("Brightmill Summit Cashew Trail Mix, 8 oz")], {"barcode_problem": "barcode check digit does not match"}, "check digit"),
        ([listing("Brightmill Summit Honey Cashew Trail Mix, 8 oz")], {"barcode_missed": True}, "no listing answers"),
        ([listing("Brightmill Summit Cranberry Almond Trail Mix, 8 oz")], {}, "below 0.90"),
        ([listing("Summit Honey Cashew Trail Mix, 8 oz", brand="")], {}, "brand is not stated"),
        ([listing("Brightmill Summit Honey Cashew Trail Mix")], {}, "same sizes"),
        ([listing("Brightmill Summit Honey Cashew Trail Mix 8 oz"), listing("Brightmill Summit Honey Cashew Trail Mix, 8 oz", item_id="2")], {}, "second listing"),
    ],
)
def test_a_title_match_with_any_doubt_is_held_for_a_person(items, kwargs, says):
    got = match_by_title(OURS, items, **kwargs)
    assert got.kind == "review" and says in got.reason and got.title_pair


def test_no_close_title_is_no_match_and_a_size_that_ruled_one_out_is_named():
    assert match_by_title(OURS, []).kind == "none"
    got = match_by_title(OURS, [listing("Brightmill Summit Honey Cashew Trail Mix, 16 oz")])
    assert got.kind == "none" and "size differs" in got.reason


def test_a_barcode_with_one_listing_that_agrees_is_a_match():
    got = match_by_gtin(OURS, [listing("Honey Cashew Mix 8 oz")])
    assert got.kind == "gtin" and got.listing_pack == 1


@pytest.mark.parametrize(
    "items, via_case, says",
    [
        ([listing("Trail Mix 8 oz (Pack of 3)")], False, "pack of 3"),
        ([listing("Trail Mix 16 oz")], False, "size differs"),
        ([listing("Trail Mix 8 oz", brand="Corvale")], False, "brand is Corvale"),
        ([listing("Trail Mix 8 oz"), listing("Trail Mix 8 oz", item_id="2")], False, "2 listings"),
        ([listing("Trail Mix 8 oz")], True, "case GTIN-14"),
    ],
)
def test_a_barcode_match_that_does_not_add_up_is_held_for_a_person(items, via_case, says):
    got = match_by_gtin(OURS, items, via_case)
    assert got.kind == "review" and says in got.reason and not got.title_pair


# ---- fees ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "category, price, fee",
    [
        ("Grocery", 1500, 120), ("Grocery", 1501, 226),  # 8% up to $15, then 15% on the whole price, rounded up
        ("Apparel & Accessories", 1500, 75), ("Apparel & Accessories", 1501, 151), ("Apparel & Accessories", 2000, 200),
        ("Apparel & Accessories", 2001, 301),
        ("Baby Products", 1000, 80), ("Baby Products", 1001, 151),
        ("Indoor & Outdoor Furniture", 25000, 3500),  # 15% of the first $200, 10% of the rest
        ("Watches", 160000, 22800),  # 15% of the first $1,500, 3% of the rest
        ("Toys & Games", 999, 150),
    ],
)
def test_the_referral_fee_at_each_tier_edge(category, price, fee):
    assert FEES.referral_cents(price, category) == fee


def test_a_category_is_found_whatever_its_capitals_and_an_unknown_one_takes_the_catch_all():
    assert FEES.category("grocery") == ("Grocery", True)
    assert FEES.category("Snacks", "Pet Supplies") == ("Pet Supplies", True)
    assert FEES.category("Snacks", "") == ("Everything Else", False)


@pytest.mark.parametrize(
    "pounds, fee",
    [(1, 345), (2, 495), (3, 545), (4, 575), (5, 615), (20, 1215), (21, 1555), (30, 1915), (31, 1455), (50, 2215), (51, 1755)],
)
def test_the_fulfillment_fee_for_each_weight_band(pounds, fee):
    assert FEES.fulfillment_cents(pounds, 2000, "Grocery") == fee


def test_the_fulfillment_surcharges_add_up_and_only_where_they_apply():
    assert FEES.fulfillment_cents(1, 1000, "Grocery") == 345
    assert FEES.fulfillment_cents(1, 999, "Grocery") == 445
    assert FEES.fulfillment_cents(1, 999, "Apparel & Accessories", hazmat=True) == 345 + 50 + 50 + 100


def test_over_the_standard_limit_is_refused_and_not_priced():
    assert FEES.fulfillment_cents(150, 2000, "Grocery")
    with pytest.raises(TooHeavy):
        FEES.fulfillment_cents(151, 2000, "Grocery")


@pytest.mark.parametrize(
    "weight, dims, pounds",
    [
        ("0.5", None, 1), ("0.75", None, 1), ("0.8", None, 2), ("1", None, 2), ("1.75", None, 2), ("1.8", None, 3),
        ("2", ("12", "12", "12"), 13),  # 1728 cubic inches / 139 = 12.43 lb, plus packaging
        ("0.5", ("12", "12", "12"), 1),  # under 1 lb the unit weight alone counts
    ],
)
def test_the_shipping_weight_that_is_billed(weight, dims, pounds):
    assert FEES.shipping_weight_lb(Decimal(weight), tuple(map(Decimal, dims)) if dims else None) == pounds


# ---- the money for one row -----------------------------------------------------------------------------------------

CASE = Supply(case_cost_cents=2400, units_per_case=12, unit_weight_lb=Decimal("1.5"))
SELLS = Demand(monthly_sales=120, sellers=3)


def test_the_whole_sum_for_one_row_worked_by_hand():
    got = evaluate(CASE, 1999, "Grocery", 1, SELLS, POLICY, FEES)
    assert got.landed_cents == 200 + 90 + 50  # a twelfth of the case, 1.5 lb of inbound at $0.60, prep
    assert got.referral_cents == 300  # 15% of $19.99, rounded up
    assert got.fulfillment_cents == 495  # 1.5 lb + 0.25 packaging bills as 2 lb
    assert got.profit_cents == 1999 - 340 - 300 - 495
    assert got.roi == Decimal("2.5412")
    assert got.cash_at_risk_cents == 2400 + 12 * (90 + 50)
    assert got.months_of_cover == Decimal("0.40")  # 12 units at 120 / 4 a month
    assert got.months_to_recover == Decimal("0.13")  # 4 sales of $12.04 pay back $40.80
    assert got.reasons == []


def test_a_listing_of_three_costs_three_units_and_one_case_makes_four():
    got = evaluate(CASE, 4999, "Grocery", 3, SELLS, POLICY, FEES)
    assert got.landed_cents == 600 + 270 + 50 and got.units_to_sell == 4
    assert got.cash_at_risk_cents == 2400 + 4 * (270 + 50)


def test_a_share_that_does_not_divide_is_rounded_against_the_buyer():
    got = evaluate(Supply(1000, 3, Decimal("0.5")), 1999, "Grocery", 1, SELLS, POLICY, FEES)
    assert got.landed_cents == 334 + 30 + 50


@pytest.mark.parametrize(
    "price, demand, says",
    [
        (900, SELLS, "profit"),
        (900, SELLS, "ROI"),
        (1999, None, "no demand figure"),
        (1999, Demand(0, 3), "does not sell"),
        (1999, Demand(3, 2), "months of stock"),
        (500, SELLS, "would not pay back"),
    ],
)
def test_a_row_that_fails_the_buying_rules_says_why(price, demand, says):
    got = evaluate(CASE, price, "Grocery", 1, demand, POLICY, FEES)
    assert any(says in r for r in got.reasons), got.reasons


def test_units_that_do_not_fill_a_pack_are_still_paid_for():
    """12 units sold five to a listing leaves 2 over: each sale makes money, and the two sales never repay the case."""
    got = evaluate(CASE, 2800, "Grocery", 5, SELLS, POLICY, FEES)
    assert got.profit_cents > 0 and got.units_to_sell == 2 and got.months_to_recover is None
    assert "selling the whole order would not pay back the cash put in" in got.reasons


def test_the_roi_rule_stands_alone_when_the_profit_passes():
    dear = Supply(case_cost_cents=120000, units_per_case=12, unit_weight_lb=Decimal("1"))  # $100 a unit
    got = evaluate(dear, 13000, "Toys & Games", 1, SELLS, POLICY, FEES)
    assert got.profit_cents >= POLICY.min_profit_cents and got.reasons == [r for r in got.reasons if r.startswith("ROI")]
    assert got.reasons


def test_an_order_that_cannot_fill_one_pack_and_a_freight_item_are_refused():
    assert "does not fill" in evaluate(Supply(600, 2, Decimal(1)), 999, "Grocery", 3, SELLS, POLICY, FEES).reasons[0]
    heavy = evaluate(Supply(60000, 6, Decimal(160)), 99999, "Grocery", 1, SELLS, POLICY, FEES)
    assert "freight" in heavy.reasons[0] and heavy.profit_cents is None


# ---- restrictions --------------------------------------------------------------------------------------------------


def test_restrictions_name_the_brand_the_category_and_the_hazard():
    got = POLICY.restrictions("NORTHVALE", "Jewelry and Precious Metals", "yes", "Ring")
    assert len(got) == 3 and "gated brand" in got[0] and "restricted category" in got[1] and "hazmat" in got[2]
    assert "lithium" in POLICY.restrictions("Brightmill", "Grocery", "no", "Lithium coin cells")[0]


def test_an_ordinary_row_has_no_restriction_and_a_hazard_word_inside_another_word_is_not_one():
    assert POLICY.restrictions("Brightmill", "Grocery", "no", "Batterygate tray, bleached look") == []
    assert POLICY.restrictions("", "", "no", "Trail Mix") == []


def test_hazmat_is_unstated_only_when_the_supplier_says_neither_yes_nor_no():
    assert Policy.hazmat_unstated("") and Policy.hazmat_unstated("unknown")
    assert not Policy.hazmat_unstated("No") and not Policy.hazmat_unstated("YES")
