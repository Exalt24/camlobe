"""A made-up supplier catalog, the made-up marketplace it is matched against, a demand file and the truth about both.

Every brand, product, barcode and price is generated. The faults are planted on purpose, and `truth.csv` says for each
supplier row which listing it really is, so a wrong automatic match is countable.
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

from ..wholesale.gtin import check_digit

BRANDS = (
    "Brightmill", "Corvale", "Dunlet", "Fennick", "Glasswing", "Harrowgate", "Kindlewood", "Marrowby", "Orrinsby", "Pellow",
    "Saltmarsh", "Tamsin", "Umberly", "Westhollow", "Northvale", "Quillon",
)
LINES = (
    "Harvest", "Summit", "Meadow", "Harbor", "Orchard", "Canyon", "Willow", "Ember", "Frost", "Coastal", "Prairie", "Alpine",
    "Garden", "Morning", "Evening", "Classic", "Heritage", "Everyday", "Studio", "Trailhead", "Lakeside", "Bramble", "Cedar",
    "Dune", "Fieldstone", "Granite", "Hollow", "Juniper", "Lantern", "Maple", "Nimbus", "Outpost", "Pinecrest", "Quarry",
    "Ridgeline", "Sable", "Tidewater", "Upland", "Vale", "Windward",
)
LARGEST = 55_000  # rows: above this the generator runs short of distinct products
# noun, fee category, variants, sizes, pounds per unit of the first size
PRODUCTS = (
    ("Trail Mix", "Grocery", ("Cranberry Almond", "Tropical", "Chocolate Peanut", "Honey Cashew"), ("8 oz", "16 oz"), 0.6),
    ("Ground Coffee", "Grocery", ("Medium Roast", "Dark Roast", "Vanilla", "Hazelnut"), ("12 oz", "24 oz"), 0.9),
    ("Granola", "Grocery", ("Maple Pecan", "Blueberry", "Cinnamon", "Double Chocolate"), ("11 oz", "22 oz"), 0.8),
    ("Hand Soap", "Beauty, Health and Personal Care", ("Lavender", "Lemon", "Unscented", "Sea Salt"), ("12 fl oz", "32 fl oz"), 0.9),
    ("Body Lotion", "Beauty, Health and Personal Care", ("Shea Butter", "Aloe", "Unscented", "Coconut"), ("8 fl oz", "18 fl oz"), 0.6),
    ("Baby Wipes", "Baby Products", ("Unscented", "Aloe", "Sensitive", "Cucumber"), ("64 count", "192 count"), 1.1),
    ("Dog Treats", "Pet Supplies", ("Chicken", "Peanut Butter", "Salmon", "Beef"), ("6 oz", "20 oz"), 0.5),
    ("Storage Bins", "Home, Kitchen, Decor & Garden", ("White", "Gray", "Clear", "Sage"), ("6 in", "12 in"), 1.8),
    ("Dish Towels", "Home, Kitchen, Decor & Garden", ("Striped", "Checked", "Solid Blue", "Natural"), ("2 count", "8 count"), 0.7),
    ("Gel Pens", "Office Products", ("Black", "Blue", "Assorted Colors", "Red"), ("12 count", "36 count"), 0.4),
    ("Building Blocks", "Toys & Games", ("Farm", "City", "Space", "Castle"), ("80 count", "240 count"), 2.2),
    ("Measuring Tape", "Tools & Home Improvement", ("Metric", "Dual Scale", "Magnetic", "Compact"), ("16 ft", "25 ft"), 0.9),
    ("Charm Bracelet", "Jewelry and Precious Metals", ("Silver Tone", "Gold Tone", "Rose", "Pearl"), ("7 in", "8 in"), 0.2),
)
# how the same product is worded differently by a listing (the supplier's word on the left)
REWORDED = {
    "Cranberry Almond": "Cran-Almond", "Chocolate Peanut": "Choc Peanut", "Double Chocolate": "Double Choc", "Unscented": "Fragrance Free",
    "Medium Roast": "Med Roast", "Assorted Colors": "Multicolor", "Dual Scale": "Inch/Metric", "Solid Blue": "Plain Blue",
    "Peanut Butter": "PB", "Shea Butter": "Shea", "Storage Bins": "Storage Baskets", "Dish Towels": "Kitchen Towels",
    "Ground Coffee": "Coffee Grounds", "Hand Soap": "Liquid Hand Wash", "Baby Wipes": "Baby Wipe Cloths",
}
# share of rows of each kind; the rest is an ordinary row whose barcode finds its listing
FAULTS = (
    ("no_listing", 0.10), ("other_barcode", 0.03), ("no_barcode", 0.03), ("no_barcode_reworded", 0.03), ("bad_check_digit", 0.02),
    ("scientific", 0.01), ("case_code", 0.02), ("multipack_listing", 0.02), ("bad_pack", 0.02), ("hazmat", 0.02),
    ("hazmat_blank", 0.01), ("duplicate", 0.01),
)
SUPPLIER_HEADER = ["sku", "brand", "title", "upc", "pack", "case_cost", "category", "hazmat", "weight_lb"]
PACK_WORDS = ("case of {n}", "{n}x", "pk/{n}", "{n}/cs", "{n} ct", "{n}-pack", "{n}")


def upc(number: int) -> str:
    body = f"07{number:09d}"  # 11 digits, then the check digit
    return body + check_digit(body)


def _kind(rng: random.Random) -> str:
    roll, floor = rng.random(), 0.0
    for name, share in FAULTS:
        floor += share
        if roll < floor:
            return name
    return "ordinary"


def _listing(item_id: int, gtin14: str, brand: str, title: str, category: str, price_cents: int) -> dict:
    return {
        "gtin14": gtin14,  # what the stand-in searches by; the real search answers no barcode, so neither does it
        "itemId": str(item_id), "title": title, "brand": brand, "productType": category,
        "price": {"amount": f"{price_cents / 100:.2f}", "currency": "USD"},
        "properties": {"categories": [category]},
    }


def generate(rows: int, out_dir: str | Path, seed: int = 20261231) -> dict[str, Path]:
    """Write supplier.csv, marketplace.json, demand.csv and truth.csv. The same rows and seed give the same files."""
    if not 0 < rows <= LARGEST:
        raise ValueError(f"rows must be between 1 and {LARGEST}")
    rng = random.Random(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {name: out / name for name in ("supplier.csv", "marketplace.json", "demand.csv", "truth.csv")}
    items: list[dict] = []
    demand: list[list] = []
    used: set[tuple] = set()
    written: list[list[str]] = []
    truth: list[list] = []

    for number in range(1, rows + 1):
        kind = _kind(rng)
        if kind == "duplicate" and written:
            earlier = rng.randrange(len(written))
            written.append([f"S{number:06d}", *written[earlier][1:]])
            truth.append([number + 1, kind, truth[earlier][2]])
            continue
        while True:
            noun, category, variants, sizes, pounds = rng.choice(PRODUCTS)
            brand, line, variant, size_at = rng.choice(BRANDS), rng.choice(LINES), rng.choice(variants), rng.randrange(len(sizes))
            if kind == "no_barcode_reworded" and variant not in REWORDED and noun not in REWORDED:
                continue
            identity = (brand, line, variant, noun, size_at)
            if identity not in used:
                used.add(identity)
                break
        size, weight = sizes[size_at], round(pounds * (1 + size_at), 2)
        title = f"{brand} {line} {variant} {noun} {size}"
        units = rng.choice((6, 12, 12, 24, 24, 48))
        unit_cents = rng.randint(90, 900)
        barcode = upc(number)
        gtin14 = barcode.zfill(14)
        price = max(299, round(unit_cents * rng.uniform(1.6, 5.0)) + rng.randint(150, 700))
        pack = rng.choice(PACK_WORDS).format(n=units)
        hazmat = "no"
        listing_title, listing_gtin = f"{brand} {line} {variant} {noun}, {size}", gtin14
        item_id = 100000000 + number
        listed, expected = True, str(item_id)

        if kind == "no_listing":
            listed, expected = False, ""
        elif kind == "other_barcode":
            listing_gtin = upc(900_000_000 + number).zfill(14)
        elif kind == "no_barcode":
            barcode = ""
        elif kind == "no_barcode_reworded":
            barcode = ""
            listing_title = f"{brand} {line} {REWORDED.get(variant, variant)} {REWORDED.get(noun, noun)}, {size}"
        elif kind == "bad_check_digit":
            barcode = barcode[:-1] + str((int(barcode[-1]) + 1) % 10)
        elif kind == "scientific":
            barcode = f"{int(barcode) / 1e10:.5f}E+10"
        elif kind == "case_code":
            body = "1" + gtin14[1:13]
            barcode = body + check_digit(body)
        elif kind == "multipack_listing":
            listing_title, price = f"{listing_title} (Pack of 3)", price * 3 - rng.randint(0, 200)
        elif kind == "bad_pack":
            pack = rng.choice(("6x4 pk", "", "assorted", "4 packs of 6"))
        elif kind == "hazmat":
            hazmat = "yes"
        elif kind == "hazmat_blank":
            hazmat = ""

        written.append([
            f"S{number:06d}", brand, title, barcode, pack, f"{unit_cents * units / 100:.2f}", category, hazmat, f"{weight}",
        ])
        truth.append([number + 1, kind, expected])  # line numbers count the header as line 1
        if listed:
            items.append(_listing(item_id, listing_gtin, brand, listing_title, category, price))
            sales = int(rng.lognormvariate(4.2, 1.3))
            demand.append([item_id, sales, rng.randint(0, 12)])

    def write_csv(path: Path, header: list[str], body: list[list]) -> None:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(body)

    write_csv(paths["supplier.csv"], SUPPLIER_HEADER, written)
    write_csv(paths["demand.csv"], ["item_id", "monthly_sales", "sellers"], demand)
    write_csv(paths["truth.csv"], ["line_no", "kind", "item_id"], truth)
    paths["marketplace.json"].write_text(json.dumps(items), encoding="utf-8")
    return paths
