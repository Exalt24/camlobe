"""The buyer's own rules: what is restricted and what a purchase has to earn. The values shipped are samples."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from ..normalize import canonical_brand

SAMPLE = Path(__file__).resolve().parent / "policy_sample.json"

HAZMAT_YES = frozenset({"yes", "y", "true", "1"})
HAZMAT_NO = frozenset({"no", "n", "false", "0"})


@dataclass(frozen=True)
class Policy:
    min_profit_cents: int
    min_roi: Decimal
    max_months_of_cover: Decimal
    min_cases: int
    inbound_cents_per_lb: int
    prep_cents_per_listing: int
    gated_brands: frozenset[str]
    blocked_categories: frozenset[str]
    hazmat_words: tuple[str, ...]
    raw: dict

    @classmethod
    def load(cls, path: str | Path = SAMPLE) -> "Policy":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            min_profit_cents=int(data["min_profit_cents"]),
            min_roi=Decimal(str(data["min_roi"])),
            max_months_of_cover=Decimal(str(data["max_months_of_cover"])),
            min_cases=int(data["min_cases"]),
            inbound_cents_per_lb=int(data["inbound_cents_per_lb"]),
            prep_cents_per_listing=int(data["prep_cents_per_listing"]),
            gated_brands=frozenset(canonical_brand(b) for b in data["gated_brands"]),
            blocked_categories=frozenset(c.strip().lower() for c in data["blocked_categories"]),
            hazmat_words=tuple(w.lower() for w in data["hazmat_words"]),
            raw=data,
        )

    def category_blocked(self, category: str) -> str:
        if category and category.strip().lower() in self.blocked_categories:
            return f"restricted category: {category.strip()}"
        return ""

    def restrictions(self, brand: str, category: str, hazmat: str, title: str) -> list[str]:
        """Every restriction the supplier's own row already shows, so no lookup is spent on a row that cannot be bought."""
        reasons = []
        if brand and canonical_brand(brand) in self.gated_brands:
            reasons.append(f"gated brand: {brand.strip()}")
        blocked = self.category_blocked(category)
        if blocked:
            reasons.append(blocked)
        flag = (hazmat or "").strip().lower()
        word = next((w for w in self.hazmat_words if re.search(rf"\b{re.escape(w)}\b", title.lower())), "")
        if flag in HAZMAT_YES:
            reasons.append("hazmat: the supplier marks it")
        elif word:
            reasons.append(f"possible hazmat: the title says '{word}'")
        return reasons

    @staticmethod
    def hazmat_unstated(hazmat: str) -> bool:
        flag = (hazmat or "").strip().lower()
        return flag not in HAZMAT_YES and flag not in HAZMAT_NO
