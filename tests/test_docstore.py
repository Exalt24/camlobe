"""The MongoDB copy of the catalog (catalog/docstore.py): shape, idempotent upsert, the aggregation against SQL, and the index plans.

Needs MongoDB on CAMLOBE_MONGO_URI (default localhost:27018: docker compose up -d --wait mongo). Without it the tests skip,
unless CAMLOBE_REQUIRE_MONGO is set, as in CI, where a missing server must fail the run. Every test uses its own database,
dropped afterwards.
"""
import datetime as dt
import os
import uuid

import pytest
from django.utils import timezone

from catalog import docstore
from catalog.models import Fitment, Part, PartSource, Vehicle

from .helpers import get_supplier, row, run_all, write_csv

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def mongo():
    db = docstore.get_db(name=f"camlobe_test_{uuid.uuid4().hex[:10]}")
    try:
        db.command("ping")
    except Exception:
        if os.environ.get("CAMLOBE_REQUIRE_MONGO"):
            raise
        pytest.skip("MongoDB is not running: docker compose up -d --wait mongo")
    yield db
    db.client.drop_database(db.name)
    db.client.close()


def cost(n: int) -> str:
    return f"{n // 100}.{n % 100:02d}"


def build_world(tmp_path, size=120):
    """Marlow and Dunmore parts. s1 lists all of them, s2 every second one at another price, s3 every third (some with a blank price)."""
    s1, s2, s3 = [], [], []
    for i in range(size):
        brand, number = ("Marlow", f"H{4100 + i}A") if i % 2 == 0 else ("Dunmore", f"ZR{7000 + i}")
        s1.append(row(number, brand, f"Part {i}", cost(1000 + i * 7)))
        if i % 2 == 0 or i % 3 == 0:
            s2.append(row(number, brand, f"Part {i}", cost(1100 + i * 9)))
        if i % 3 == 0:
            s3.append(row(number, brand, f"Part {i}", "" if i % 9 == 0 else cost(900 + i * 5)))
    run_all(get_supplier("s1"), write_csv(tmp_path / "s1.csv", s1))
    run_all(get_supplier("s2"), write_csv(tmp_path / "s2.csv", s2))
    run_all(get_supplier("s3"), write_csv(tmp_path / "s3.csv", s3))


def add_fitment(number_norm: str, year: int, make="ALTAIR", model="T200"):
    vehicle, _ = Vehicle.objects.get_or_create(year=year, make=make, model=model, submodel="", engine="2.0L I4")
    return Fitment.objects.create(part=Part.objects.get(number_norm=number_norm), vehicle=vehicle, position="front")


def test_one_document_per_part_with_its_sources_and_fitments_embedded(tmp_path, mongo):
    build_world(tmp_path)
    add_fitment("H4100A", 2019)
    add_fitment("H4100A", 2020)
    result = docstore.sync_parts(mongo)
    assert result.seen == Part.objects.count() == mongo["parts"].count_documents({})
    doc = mongo["parts"].find_one({"_id": "MARLOW|H4100A"})
    assert doc["brand"] == "MARLOW" and doc["number_norm"] == "H4100A"
    assert [s["supplier"] for s in doc["sources"]] == ["s1", "s2", "s3"]  # i = 0 is in all three
    assert [(f["year"], f["make"], f["position"]) for f in doc["fitments"]] == [(2019, "ALTAIR", "front"), (2020, "ALTAIR", "front")]
    assert doc["fitments_total"] == 2
    # a part only s1 lists carries one source
    one = mongo["parts"].find_one({"number_norm": "ZR7001"})
    assert [s["supplier"] for s in one["sources"]] == ["s1"] and one["offer_count"] == 1 and one["spread_cents"] is None


def test_a_delisted_or_unpriced_source_is_not_an_offer(tmp_path, mongo):
    build_world(tmp_path)
    part = Part.objects.get(number_norm="H4100A")
    PartSource.objects.filter(part=part, supplier__code="s2").update(delisted_at=timezone.now())
    docstore.sync_parts(mongo)
    doc = mongo["parts"].find_one({"_id": f"{part.brand}|{part.number_norm}"})
    assert [s["delisted"] for s in doc["sources"]] == [False, True, False]
    s1_cost, s3_cost = doc["sources"][0]["cost_cents"], doc["sources"][2]["cost_cents"]
    assert doc["offer_count"] == (2 if s3_cost is not None else 1)
    assert doc["cheapest_cents"] == min(c for c in (s1_cost, s3_cost) if c is not None)
    # i = 0 is a multiple of 9, so s3 sent a blank cost for it: that source is listed with no price and is not an offer
    assert s3_cost is None and doc["offer_count"] == 1 and doc["spread_cents"] is None


def test_a_second_sync_changes_nothing_and_a_changed_price_changes_one_document(tmp_path, mongo):
    build_world(tmp_path)
    first = docstore.sync_parts(mongo)
    assert (first.inserted, first.modified) == (first.seen, 0)
    before = {d["_id"]: d for d in mongo["parts"].find()}
    second = docstore.sync_parts(mongo)
    assert (second.inserted, second.modified, second.unchanged) == (0, 0, first.seen)
    assert mongo["parts"].count_documents({}) == first.seen
    assert {d["_id"]: d for d in mongo["parts"].find()} == before
    source = PartSource.objects.filter(part__number_norm="H4102A", supplier__code="s2").get()
    PartSource.objects.filter(pk=source.pk).update(cost_cents=1)
    third = docstore.sync_parts(mongo)
    assert (third.inserted, third.modified) == (0, 1)
    assert mongo["parts"].find_one({"number_norm": "H4102A"})["cheapest_cents"] == 1


def test_the_aggregation_report_equals_the_sql_report_on_the_same_data(tmp_path, mongo):
    build_world(tmp_path)
    PartSource.objects.filter(part__number_norm="H4104A", supplier__code="s2").update(delisted_at=timezone.now())
    docstore.sync_parts(mongo)
    from_mongo = docstore.spread_report(mongo)
    from_sql = docstore.spread_report_sql()
    assert from_sql, "the world must produce a report, or this test compares two empty lists"
    assert from_mongo == from_sql
    assert {r["brand"] for r in from_sql} == {"MARLOW", "DUNMORE"}
    assert sum(r["parts_compared"] for r in from_sql) > 40


def test_lookups_use_their_indexes_and_a_scan_reads_every_document(tmp_path, mongo):
    build_world(tmp_path)
    add_fitment("H4100A", 2019)
    docstore.sync_parts(mongo)
    total = mongo["parts"].count_documents({})
    lookup = {"brand": "MARLOW", "number_norm": {"$regex": "^H410"}}
    plan = docstore.explain_find(mongo, lookup)
    assert plan["index"] == docstore.INDEX_BRAND_NUMBER and "IXSCAN" in plan["stages"] and "COLLSCAN" not in plan["stages"]
    assert plan["docs_examined"] == plan["returned"] > 0
    scan = docstore.explain_find(mongo, lookup, hint={"$natural": 1})
    assert "COLLSCAN" in scan["stages"] and scan["docs_examined"] == total
    fit = docstore.explain_find(mongo, {"fitments.make": "ALTAIR", "fitments.model": "T200", "fitments.year": 2019})
    assert fit["index"] == docstore.INDEX_FITMENT and fit["docs_examined"] == 1
    assert [d["_id"] for d in docstore.parts_fitting(mongo, "ALTAIR", "T200", 2019)] == ["MARLOW|H4100A"]
    report = docstore.explain_aggregate(mongo, docstore._spread_report_pipeline())
    assert report["index"] == docstore.INDEX_MULTI
    multi = mongo["parts"].count_documents({"offer_count": {"$gte": 2}})
    assert report["keys_examined"] == multi < total  # only the multi offer parts are in the index, and it holds every field the report reads
    assert report["docs_examined"] == 0 and "COLLSCAN" not in report["stages"]


def test_the_partial_and_ttl_indexes_are_defined_as_designed(mongo):
    docstore.ensure_indexes(mongo)
    docstore.ensure_indexes(mongo)  # again: creating an index that exists is a no-op
    parts = mongo["parts"].index_information()
    assert set(parts) == {"_id_", docstore.INDEX_BRAND_NUMBER, docstore.INDEX_FITMENT, docstore.INDEX_MULTI}
    assert parts[docstore.INDEX_MULTI]["partialFilterExpression"] == {"offer_count": {"$gte": 2}}
    ttl = mongo["sync_log"].index_information()[docstore.INDEX_TTL]
    assert ttl["expireAfterSeconds"] == docstore.SYNC_LOG_DAYS * 86400
    # the log entry carries a real datetime in `at`, which is what the TTL monitor reads
    Part.objects.create(brand="MARLOW", number_norm="X1", updated_at=timezone.now())
    docstore.sync_parts(mongo)
    entry = mongo["sync_log"].find_one()
    assert isinstance(entry["at"], dt.datetime) and entry["seen"] == 1


def test_fitments_are_capped_so_a_document_cannot_grow_without_limit(tmp_path, mongo, monkeypatch):
    build_world(tmp_path, size=4)
    monkeypatch.setattr(docstore, "MAX_FITMENTS", 3)
    for year in range(2010, 2016):
        add_fitment("H4100A", year)
    docstore.sync_parts(mongo)
    doc = mongo["parts"].find_one({"number_norm": "H4100A"})
    assert len(doc["fitments"]) == 3 and doc["fitments_total"] == 6
