"""The referral and fulfillment fees, computed from a versioned table (fee_tables/*.json). Money is whole US cents; a fee is
rounded up, so a profit is never flattered by rounding."""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

TABLES = Path(__file__).resolve().parent / "fee_tables"
DEFAULT_TABLE = "walmart-us-2026-12-31"


class TooHeavy(ValueError):
    """Over the standard weight limit: it ships by freight, which this table does not price."""


def cents_up(amount: Decimal) -> int:
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


@dataclass(frozen=True)
class FeeTable:
    version: str
    data: dict

    @classmethod
    def load(cls, name: str = DEFAULT_TABLE) -> "FeeTable":
        data = json.loads((TABLES / f"{name}.json").read_text(encoding="utf-8"))
        if data.get("version") != name:
            raise ValueError(f"fee table {name} says it is version {data.get('version')}")
        return cls(name, data)

    def category(self, *names: str) -> tuple[str, bool]:
        """The first of `names` the table has, and True; the table's catch-all and False when it has none of them."""
        known = self.data["referral"]["categories"]
        by_lower = {k.lower(): k for k in known}
        for name in names:
            if name and name.strip().lower() in by_lower:
                return by_lower[name.strip().lower()], True
        return self.data["referral"]["default_category"], False

    def referral_cents(self, price_cents: int, category: str) -> int:
        rule = self.data["referral"]["categories"][category]
        if rule["mode"] == "whole":  # one rate on the whole price, chosen by which bracket the price falls in
            rate = next(r for upto, r in rule["tiers"] if upto is None or price_cents <= upto)
            return cents_up(price_cents * Decimal(rate))
        total, floor = Decimal(0), 0  # "portion": each slice of the price at its own rate
        for upto, rate in rule["tiers"]:
            top = price_cents if upto is None else min(price_cents, upto)
            if top > floor:
                total += (top - floor) * Decimal(rate)
                floor = top
        return cents_up(total)

    def shipping_weight_lb(self, unit_weight_lb: Decimal, dims_in: tuple[Decimal, Decimal, Decimal] | None = None) -> int:
        """Pounds billed: from 1 lb up the greater of weight and dimensional weight, plus packaging, rounded up."""
        rules = self.data["fulfillment"]
        weight = unit_weight_lb
        if weight >= 1 and dims_in:
            length, width, height = dims_in
            weight = max(weight, length * width * height / Decimal(rules["dimensional_divisor"]))
        return cents_up(weight + Decimal(rules["packaging_lb"]))

    def fulfillment_cents(
        self, shipping_lb: int, price_cents: int, category: str, hazmat: bool = False
    ) -> int:
        rules = self.data["fulfillment"]
        if shipping_lb > rules["max_standard_lb"]:
            raise TooHeavy(f"{shipping_lb} lb ships by freight, which the fee table does not price")
        band = next(b for b in rules["bands"] if b["up_to_lb"] is None or shipping_lb <= b["up_to_lb"])
        fee = band["base_cents"] + band["per_lb_cents"] * max(0, shipping_lb - band["over_lb"])
        extra = rules["surcharges"]
        if category == extra["apparel_category"]:
            fee += extra["apparel_cents"]
        if hazmat:
            fee += extra["hazmat_cents"]
        if price_cents < extra["low_price_below_cents"]:
            fee += extra["low_price_cents"]
        return fee
