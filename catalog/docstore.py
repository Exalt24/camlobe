"""A MongoDB copy of the catalog, shaped for reading one part with everything that belongs to it.

Postgres stays the source of truth. This module copies the canonical catalog into one MongoDB
collection, `parts`, with one document per part, and everything MongoDB is used for is here.

Schema, and why:
  * sources are EMBEDDED in the part. A part has one listing per supplier, so the array is bounded by
    the number of suppliers, and part detail and the price comparison always read them with the part.
  * fitments are EMBEDDED with the vehicle's fields copied in. They are read with the part and never
    updated on their own. They are capped (MAX_FITMENTS) so a part cannot grow a document without limit.
  * raw rows are NOT embedded and not copied. They are append only, grow with every feed run and are
    never read with the part: they stay in Postgres.
  * the part's _id is its natural key "<brand>|<number_norm>", so an upsert needs no lookup and a second
    sync replaces each document with an identical one.

Indexes (see ensure_indexes): a compound index for brand plus number prefix lookups, a multikey index
over the embedded fitments, a partial index that holds only parts priced by two or more suppliers
(the report reads only those), and a TTL index on the sync log.
"""
from __future__ import annotations

import datetime as dt
import os
import statistics
import time
from dataclasses import dataclass

from django.db import connection
from pymongo import ASCENDING, MongoClient, ReplaceOne

MONGO_URI = os.environ.get("CAMLOBE_MONGO_URI", "mongodb://localhost:27018")
MONGO_DB = os.environ.get("CAMLOBE_MONGO_DB", "camlobe")
MAX_FITMENTS = 200
SYNC_LOG_DAYS = 30
BATCH = 1000

INDEX_BRAND_NUMBER = "brand_number_idx"
INDEX_FITMENT = "fitment_vehicle_idx"
INDEX_MULTI = "multi_offer_idx"
INDEX_TTL = "sync_log_ttl"


def get_db(uri: str | None = None, name: str | None = None):
    client = MongoClient(uri or MONGO_URI, serverSelectionTimeoutMS=3000, tz_aware=True)
    return client[name or MONGO_DB]


def ensure_indexes(db) -> None:
    parts = db["parts"]
    # brand equality plus a prefix on the number: one index serves "ZR72*" for a known brand
    parts.create_index([("brand", ASCENDING), ("number_norm", ASCENDING)], name=INDEX_BRAND_NUMBER)
    # multikey: one entry per embedded fitment, for "which parts fit this vehicle"
    parts.create_index(
        [("fitments.make", ASCENDING), ("fitments.model", ASCENDING), ("fitments.year", ASCENDING)], name=INDEX_FITMENT
    )
    # partial: only parts with two or more priced offers are in this index, so it stays small. It leads with
    # offer_count so the report's $match has a key to use, and it carries brand and spread_cents so the
    # report is answered from the index alone (a covered query, no document read)
    parts.create_index(
        [("offer_count", ASCENDING), ("brand", ASCENDING), ("spread_cents", ASCENDING)],
        name=INDEX_MULTI,
        partialFilterExpression={"offer_count": {"$gte": 2}},
    )
    # TTL: a sync log entry is deleted by the server about SYNC_LOG_DAYS days after its `at`
    db["sync_log"].create_index("at", name=INDEX_TTL, expireAfterSeconds=SYNC_LOG_DAYS * 86400)


def _part_documents(limit: int | None = None):
    """Yield one document per part, built from three queries per batch, not one per part."""
    from .models import Fitment, Part, PartSource

    last_id = 0
    remaining = limit
    while remaining is None or remaining > 0:
        size = BATCH if remaining is None else min(BATCH, remaining)
        parts = list(Part.objects.filter(id__gt=last_id).order_by("id")[:size])
        if not parts:
            return
        ids = [p.id for p in parts]
        sources: dict[int, list] = {i: [] for i in ids}
        for s in PartSource.objects.filter(part_id__in=ids).select_related("supplier").order_by("supplier__code"):
            sources[s.part_id].append(s)
        fitments: dict[int, list] = {i: [] for i in ids}
        for f in Fitment.objects.filter(part_id__in=ids).select_related("vehicle").order_by(
            "vehicle__make", "vehicle__model", "vehicle__year", "vehicle__submodel", "vehicle__engine", "position"
        ):
            fitments[f.part_id].append(f)
        for p in parts:
            yield build_document(p, sources[p.id], fitments[p.id])
        last_id = parts[-1].id
        if remaining is not None:
            remaining -= len(parts)


def build_document(part, sources, fitments) -> dict:
    """The document for one part. Deterministic: the same rows always give the same document."""
    embedded_sources = [
        {
            "supplier": s.supplier.code,
            "listing_key": s.listing_key,
            "supplier_part_number": s.supplier_part_number,
            "cost_cents": s.cost_cents,
            "delisted": s.delisted_at is not None,
        }
        for s in sources
    ]
    offers = [s["cost_cents"] for s in embedded_sources if not s["delisted"] and s["cost_cents"] is not None]
    embedded_fitments = [
        {
            "year": f.vehicle.year,
            "make": f.vehicle.make,
            "model": f.vehicle.model,
            "submodel": f.vehicle.submodel,
            "engine": f.vehicle.engine,
            "position": f.position,
        }
        for f in fitments[:MAX_FITMENTS]
    ]
    return {
        "_id": f"{part.brand}|{part.number_norm}",
        "brand": part.brand,
        "number_norm": part.number_norm,
        "description": part.description,
        "gtin": part.gtin,
        "sources": embedded_sources,
        "offer_count": len(offers),  # active listings that carry a price
        "cheapest_cents": min(offers) if offers else None,
        "spread_cents": (max(offers) - min(offers)) if len(offers) >= 2 else None,
        "fitments": embedded_fitments,
        "fitments_total": len(fitments),
    }


@dataclass
class SyncResult:
    seen: int
    inserted: int
    modified: int
    unchanged: int
    seconds: float


def sync_parts(db, limit: int | None = None) -> SyncResult:
    """Copy the catalog into MongoDB. Safe to run again: each part is replaced by its own _id, so a
    part that did not change reports as unchanged and nothing is added twice."""
    ensure_indexes(db)
    started = time.time()
    seen = inserted = modified = 0
    batch: list[ReplaceOne] = []

    def flush():
        nonlocal inserted, modified
        if batch:
            r = db["parts"].bulk_write(batch, ordered=False)
            inserted += r.upserted_count
            modified += r.modified_count
            batch.clear()

    for doc in _part_documents(limit):
        seen += 1
        batch.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
        if len(batch) >= BATCH:
            flush()
    flush()
    result = SyncResult(seen, inserted, modified, seen - inserted - modified, round(time.time() - started, 2))
    db["sync_log"].insert_one(
        {"at": dt.datetime.now(dt.timezone.utc), "seen": seen, "inserted": inserted, "modified": modified}
    )
    return result


def _spread_report_pipeline() -> list[dict]:
    return [
        {"$match": {"offer_count": {"$gte": 2}}},
        {
            "$group": {
                "_id": "$brand",
                "parts_compared": {"$sum": 1},
                "total_spread_cents": {"$sum": "$spread_cents"},
                "max_spread_cents": {"$max": "$spread_cents"},
            }
        },
        {"$sort": {"_id": 1}},
    ]


def spread_report(db) -> list[dict]:
    """Per brand: parts priced by two or more suppliers, the sum of their price spreads and the largest one."""
    return [
        {
            "brand": r["_id"],
            "parts_compared": r["parts_compared"],
            "total_spread_cents": r["total_spread_cents"],
            "max_spread_cents": r["max_spread_cents"],
        }
        for r in db["parts"].aggregate(_spread_report_pipeline())
    ]


def spread_report_sql() -> list[dict]:
    """The same report from the relational tables, used to check the aggregation pipeline against SQL."""
    sql = """
        WITH offers AS (
            SELECT p.brand, p.id AS part_id, MAX(s.cost_cents) AS hi, MIN(s.cost_cents) AS lo, COUNT(*) AS n
            FROM catalog_part p
            JOIN catalog_partsource s ON s.part_id = p.id
            WHERE s.delisted_at IS NULL AND s.cost_cents IS NOT NULL
            GROUP BY p.brand, p.id
        )
        SELECT brand, COUNT(*), SUM(hi - lo), MAX(hi - lo)
        FROM offers WHERE n >= 2
        GROUP BY brand ORDER BY brand
    """
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return [
            {"brand": b, "parts_compared": int(n), "total_spread_cents": int(total), "max_spread_cents": int(top)}
            for b, n, total, top in cursor.fetchall()
        ]


def find_by_prefix(db, brand: str, prefix: str, hint=None):
    """Parts of one brand whose normalised number starts with `prefix`."""
    cursor = db["parts"].find({"brand": brand, "number_norm": {"$regex": f"^{prefix}"}})
    return cursor.hint(hint) if hint else cursor


def parts_fitting(db, make: str, model: str, year: int):
    return db["parts"].find({"fitments.make": make, "fitments.model": model, "fitments.year": year})


def _plan_stages(plan: dict) -> list[str]:
    """Every stage name in a winning plan, from the top node down."""
    stages = []
    node = plan
    while node:
        stages.append(node.get("stage", ""))
        if "inputStage" in node:
            node = node["inputStage"]
        elif "inputStages" in node:
            for child in node["inputStages"]:
                stages.extend(_plan_stages(child))
            break
        else:
            break
    return stages


def explain_find(db, filter_: dict, hint=None) -> dict:
    """executionStats for a find: the stages, the index used, keys and documents examined, documents returned."""
    cmd = {"find": "parts", "filter": filter_}
    if hint is not None:
        cmd["hint"] = hint
    out = db.command({"explain": cmd, "verbosity": "executionStats"})
    stats = out["executionStats"]
    winning = out["queryPlanner"]["winningPlan"]
    stages = _plan_stages(winning.get("queryPlan", winning))
    index = _find_index_name(winning.get("queryPlan", winning))
    return {
        "stages": stages,
        "index": index,
        "keys_examined": stats["totalKeysExamined"],
        "docs_examined": stats["totalDocsExamined"],
        "returned": stats["nReturned"],
        "millis": stats["executionTimeMillis"],
    }


def explain_aggregate(db, pipeline: list[dict]) -> dict:
    out = db.command({"explain": {"aggregate": "parts", "pipeline": pipeline, "cursor": {}}, "verbosity": "executionStats"})
    # a $match at the front is pushed into the cursor stage: its plan is under the first stage's $cursor
    cursor_stage = out["stages"][0]["$cursor"] if "stages" in out else out
    winning = cursor_stage["queryPlanner"]["winningPlan"]
    stats = cursor_stage["executionStats"]
    plan = winning.get("queryPlan", winning)
    return {
        "stages": _plan_stages(plan),
        "index": _find_index_name(plan),
        "keys_examined": stats["totalKeysExamined"],
        "docs_examined": stats["totalDocsExamined"],
        "returned": stats["nReturned"],
    }


def _find_index_name(node: dict) -> str | None:
    if "indexName" in node:
        return node["indexName"]
    if "inputStage" in node:
        return _find_index_name(node["inputStage"])
    for child in node.get("inputStages", []):
        found = _find_index_name(child)
        if found:
            return found
    return None


def time_lookups(db, queries: list[tuple[str, str]], hint=None, repeats: int = 3) -> dict:
    """Wall time of each (brand, prefix) lookup, taking the best of `repeats` runs per query."""
    per_query = []
    for brand, prefix in queries:
        best = None
        for _ in range(repeats):
            started = time.perf_counter()
            list(find_by_prefix(db, brand, prefix, hint))
            elapsed = (time.perf_counter() - started) * 1000
            best = elapsed if best is None else min(best, elapsed)
        per_query.append(best)
    return {
        "queries": len(per_query),
        "median_ms": round(statistics.median(per_query), 3),
        "p95_ms": round(sorted(per_query)[int(len(per_query) * 0.95) - 1], 3),
    }
