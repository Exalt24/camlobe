# WFS stock alerts

A seller who sends stock to Walmart Fulfillment Services (WFS) has to notice when a shipment arrives short, units are damaged or lost, a lot is about to expire, or the count stops adding up. This reads what Walmart reports, turns it into alerts, and lists them at `/wholesale/alerts/`. It only reads: nothing is changed at Walmart.

It was written from Walmart's published developer documentation and tested against a local stand-in server (`catalog/demo/walmart_standin.py`) with sample data (`catalog/demo/wfs.py`), not against a Walmart seller account.

![The alerts page: twelve open alerts, each with its problem, SKU, units, what was found, what to do and a Mark handled button](wfs-alerts.png)

*The real page on the sample data.*

## The alerts

| Alert | When | Source |
|---|---|---|
| Short received | the shipment is `CLOSED` and sent is more than received plus damaged | shipment items |
| Over received | the shipment is `CLOSED` and received plus damaged is more than sent | shipment items |
| Damaged units | a shipment line has damaged units, at any status but `CANCELLED` | shipment items |
| Damaged units (monthly) | the report shows units `Removed` (damaged, liquidated or expired) | reconciliation report |
| Lost in warehouse | lost is more than found in the month | reconciliation report |
| Expiring stock | a lot expires within 90 days (`--expiry-days`) and units are on hand or inbound | the seller's lot sheet and WFS inventory |
| Count mismatch | the count on hand and the report's ending quantity differ by more than recent sales explain, or the report's columns do not add up to its own ending | WFS inventory and reconciliation report, with the sent and received totals of that SKU's closed shipments shown beside them |

Each alert names the SKU, the numbers and what to do. An expiry alert's advice follows Walmart's two cut-offs for perishables: not received within 60 days of the date, and removed from inventory within 30 days without reimbursement.

The mismatch allowance is my own choice, not Walmart's: two days of the month's average daily sales, and never less than 2 units. The report stops at midnight and the inventory count is live, so orders shipped since then are expected. Units moving between warehouses are taken off the count before comparing.

## Stored once

An alert is one row per account, kind, SKU, shipment, lot, expiry date and report month, enforced by a database constraint. Reading again updates that row.

- **Mark handled** records who and at how many units. A number that changed since the page was loaded is refused.
- A handled alert opens again if its number grows, or an expiry crosses the next cut-off.
- An alert that a later read covered and no longer found is marked **cleared** and kept. A shipment that fell outside the window, or an expiry check run without a lot sheet, clears nothing.
- Everything is fetched before anything is written. A read that fails part way changes nothing.

## Running it

```bash
python manage.py wfs_demo                      # sample data, served by the stand-in, read twice
python manage.py createsuperuser
python manage.py runserver                     # then http://localhost:8000/wholesale/alerts/
```

Against Walmart, with real credentials in the environment:

```bash
WALMART_CLIENT_ID=... WALMART_CLIENT_SECRET=... python manage.py wfs_alerts --lots lots.csv
```

The lot sheet is a CSV with `sku`, `lot`, `expires` (YYYY-MM-DD) and `units`. A row that cannot be read stops the run.

To run it every day, set the schedule and start a worker and beat ([background runs](background.md#the-wfs-stock-read)):

```bash
export CAMLOBE_WFS_SCHEDULE='{"crontab": "0 16 * * *", "options": {"lots": "feeds/lots.csv"}}'
```

The report is updated at 7 am PST, so 16:00 UTC is after it.

## The calls, and the pages they come from

Read on 2027-01-01. The code is in `catalog/wholesale/wfs_client.py`; token, rate limit headers and retries are the [wholesale client's](wholesale.md#the-walmart-client).

| Call | What is used | Pages |
|---|---|---|
| `GET /v3/fulfillment/inbound-shipments` | `shipmentId`, `status`, with `fromCreateDate`, `offset`, `limit` | [reference](https://developer.walmart.com/us-marketplace/reference/getinboundshipments), [guide](https://developer.walmart.com/us-marketplace/docs/retrieve-inbound-shipment-details) |
| `GET /v3/fulfillment/inbound-shipment-items` | `sku`, `itemQty`, `receivedQty`, `damagedQty` | [reference](https://developer.walmart.com/us-marketplace/reference/getinboundshipmentitems), [guide](https://developer.walmart.com/us-marketplace/docs/retrieve-inbound-shipment-item-details) |
| `GET /v3/wfs/inventory` | `sku`, `onhandUnits`, `inboundUnits`, `inventoryMovementUnits` | [guide](https://developer.walmart.com/us-marketplace/docs/wfs-get-inventory-new) |
| `GET /v3/report/wfs/inventoryReconciliationReport` | the month's CSV, by `monthYear` | [reference](https://developer.walmart.com/us-marketplace/reference/getinventoryreconciliationreport), [guide](https://developer.walmart.com/us-marketplace/docs/get-inventory-reconciliation-data-for-wfs-item), [columns](https://marketplacelearn.walmart.com/guides/Walmart%20Fulfillment%20Services%20(WFS)/WFS%20reports/wfs-reports-inventory-reconciliation) |
| expiry cut-offs | 60 and 30 days | [prepare and pack items](https://marketplacelearn.walmart.com/guides/Walmart%20Fulfillment%20Services%20(WFS)/Shipping%20to%20WFS/WFS-inbound-orders-Prepare-and-pack-shipments) |

**Expiry dates are not from the API.** The four responses above carry no lot number and no expiry date, so those come from the lot sheet. The units at risk are written as "up to": the sheet says how many were packed in a lot, not which of them have sold.

## To check first against a real account

The documentation leaves these open. Each is a choice made here.

- Whether `receivedQty` includes damaged units. It is read as not including them, since the inventory health guide says damaged units cannot be received. If it does include them, a short shipment shows smaller by the damaged count.
- The CSV's header names and signs. The developer page names neither, so the headers are the Seller Center guide's. Outflows are read without their sign. A missing column refuses the whole report.
- The shipment items path. The reference and guide give `/v3/fulfillment/inbound-shipment-items`; the overview page gives `/v3/shipment-items`.
- The inventory path. The guide's endpoint line is `/v3/wfs/inventory` while its sample request shows the older `/v3/fulfillment/inventory`, which the reference marks deprecated.

## Limits

- Damaged, lost and removed figures from the report belong to one month and stay open until handled. A read on the 1st covers the month just finished, so run it daily.
- A month with no report fails the read.
- The inventory health report and the inventory log are not read.
