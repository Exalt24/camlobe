"""What one supplier row is worth at one listing price: landed cost, fees, profit, ROI, cash at risk and how long the
order takes to sell. Plain arithmetic in whole cents, with every refusal named.

landed cost of one listing = share of the case cost + inbound freight by weight + prep
profit = price - landed cost - referral fee - fulfillment fee
ROI = profit / landed cost
cash at risk = everything paid before the first sale: the cases, their inbound freight and their prep
monthly share = the listing's monthly sales / (other sellers + 1)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from .fees import FeeTable, TooHeavy, cents_up
from .policy import Policy

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")


@dataclass(frozen=True)
class Demand:
    monthly_sales: int   # units the listing is estimated to sell in a month, all sellers together
    sellers: int         # other sellers already on the listing


@dataclass(frozen=True)
class Supply:
    case_cost_cents: int
    units_per_case: int
    unit_weight_lb: Decimal
    dims_in: tuple[Decimal, Decimal, Decimal] | None = None


@dataclass
class Economics:
    price_cents: int | None = None
    landed_cents: int | None = None
    referral_cents: int | None = None
    fulfillment_cents: int | None = None
    profit_cents: int | None = None
    roi: Decimal | None = None
    cash_at_risk_cents: int | None = None
    units_to_sell: int | None = None
    months_of_cover: Decimal | None = None
    months_to_recover: Decimal | None = None
    reasons: list[str] = field(default_factory=list)


def money(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02d}"


def evaluate(
    supply: Supply, price_cents: int, category: str, listing_pack: int, demand: Demand | None, policy: Policy, fees: FeeTable,
    hazmat: bool = False,
) -> Economics:
    out = Economics(price_cents=price_cents)
    units_bought = supply.units_per_case * policy.min_cases
    sellable = units_bought // listing_pack
    if sellable < 1:
        out.reasons.append(f"the minimum order of {units_bought} units does not fill one pack of {listing_pack}")
        return out

    weight = supply.unit_weight_lb * listing_pack
    shipping = fees.shipping_weight_lb(weight, supply.dims_in if listing_pack == 1 else None)
    inbound = cents_up(weight * policy.inbound_cents_per_lb)
    goods = cents_up(Decimal(supply.case_cost_cents * listing_pack) / supply.units_per_case)
    out.landed_cents = goods + inbound + policy.prep_cents_per_listing
    out.referral_cents = fees.referral_cents(price_cents, category)
    try:
        out.fulfillment_cents = fees.fulfillment_cents(shipping, price_cents, category, hazmat)
    except TooHeavy as exc:
        out.reasons.append(str(exc))
        return out
    out.profit_cents = price_cents - out.landed_cents - out.referral_cents - out.fulfillment_cents
    out.roi = (Decimal(out.profit_cents) / out.landed_cents).quantize(FOUR_PLACES, ROUND_HALF_UP) if out.landed_cents else None
    out.cash_at_risk_cents = supply.case_cost_cents * policy.min_cases + sellable * (inbound + policy.prep_cents_per_listing)
    out.units_to_sell = sellable

    if out.profit_cents < policy.min_profit_cents:
        out.reasons.append(f"profit {money(out.profit_cents)} is under the {money(policy.min_profit_cents)} minimum")
    if out.roi is not None and out.roi < policy.min_roi:
        out.reasons.append(f"ROI {out.roi:.0%} is under the {policy.min_roi:.0%} minimum")

    if demand is None:
        out.reasons.append("no demand figure for this listing, so sell-through is unknown")
        return out
    share = Decimal(demand.monthly_sales) / (demand.sellers + 1)
    if share <= 0:
        out.reasons.append("the demand figure says it does not sell")
        return out
    out.months_of_cover = (sellable / share).quantize(TWO_PLACES, ROUND_HALF_UP)
    if out.months_of_cover > policy.max_months_of_cover:
        out.reasons.append(
            f"the order is {out.months_of_cover} months of stock, over the {policy.max_months_of_cover} month limit"
        )
    comes_back = price_cents - out.referral_cents - out.fulfillment_cents  # per sale, against money already spent
    needed = -(-out.cash_at_risk_cents // comes_back) if comes_back > 0 else None
    if needed is None or needed > sellable:
        out.reasons.append("selling the whole order would not pay back the cash put in")
    else:
        out.months_to_recover = (needed / share).quantize(TWO_PLACES, ROUND_HALF_UP)
    return out
