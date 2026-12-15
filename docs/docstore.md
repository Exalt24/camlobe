# MongoDB copy of the catalog

`catalog/docstore.py` copies the canonical catalog into one MongoDB collection, `parts`, with pymongo. Postgres stays the source of truth. `python manage.py sync_docstore --report --bench 200` runs the copy, the price spread report and a timing.

## Schema

- A part embeds its supplier listings: a part has one listing per supplier, so the array is as long as the number of suppliers, and part detail and the price comparison read them with the part.
- A part embeds its vehicle fitments with the vehicle fields copied in. They are read with the part and never updated alone. They are capped at 200 per document, and `fitments_total` keeps the real count.
- Raw rows are not copied. They are append only, grow with every feed run and are never read with a part, so they stay in Postgres.
- The `_id` is the natural key `<brand>|<number>`. An upsert needs no lookup, and a second sync replaces each document with an identical one, which MongoDB reports as unmodified.
- `offer_count`, `cheapest_cents` and `spread_cents` are computed when the document is built, from the active listings that carry a price. A delisted listing or one with a blank cost is not an offer.

## Indexes

| Index | Keys | Serves |
|---|---|---|
| `brand_number_idx` | brand, number | a brand plus number prefix lookup |
| `fitment_vehicle_idx` | fitments.make, fitments.model, fitments.year (multikey) | which parts fit a vehicle |
| `multi_offer_idx` | offer_count, brand, spread_cents, partial on offer_count of 2 or more | the price spread report, from the index alone (a covered query) |
| `sync_log_ttl` | at, expires after 30 days | the sync log |

The explain output of each is asserted in `tests/test_docstore.py`: an index lookup examines the documents it returns, the same lookup as a collection scan examines all of them, and the report examines no documents.

## The report

An aggregation pipeline groups the parts priced by two or more active suppliers by brand and returns the count, the sum of their spreads (highest minus lowest cost) and the largest spread. `spread_report_sql` writes the same report over the relational tables, and a test and the saved run compare the two.

## Limits

- The copy is a full pass that replaces documents. It is not a change stream, and it does not delete the document of a part removed from Postgres (the pipeline never removes parts).
- The TTL index is checked by its definition. The server deletes expired entries on a 60 second cycle and no test waits for one.
- One MongoDB node: no replica set, transactions or sharding.
- Nothing in the API reads from it yet.
- The timings are one process against MongoDB 8.3.18 in Docker on the same machine, so they include no network.
- The data is generated.

Saved run: [run output](test-runs/2026-12-15-docstore-run.txt). Nine deliberate breaks of the module, each turning a test red: `python tools/mutation_check.py --only docstore`.
