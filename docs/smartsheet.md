# Month-end figures in Smartsheet

`python manage.py smartsheet_report` writes one row per supplier for one month into a Smartsheet sheet, through Smartsheet API 2.0. Without `--month` it takes last month, so it can run from a scheduler on the first of the month.

```bash
python manage.py smartsheet_report --month 2026-11 --dry-run      # print the figures, send nothing
export SMARTSHEET_TOKEN=...  SMARTSHEET_SHEET_ID=...
python manage.py smartsheet_report --month 2026-11                # add or update the rows
```

## The sheet

The sheet needs these column titles: Key (the primary column), Month, Supplier, Feed runs, Failed runs, Partial runs, Rows read, Rows written, Rows rejected, New listings, Delisted, Reviews opened, Reviews still open. The figures come from [`catalog/month_report.py`](../catalog/month_report.py); months are cut in UTC.

## What it guarantees

- **Running it again writes only what differs.** Rows are matched on Key (`2026-11|redline`). An unchanged month sends one read and no write.
- **A renamed column stops the run.** Columns are found by title, never by position.
- **Two rows with one key stop the run**, so a hand-copied row is not half updated.
- **A rate limit (429, error 4003) waits 60 s or `Retry-After`** and sends the same request again, since it was refused before it did anything.
- **A lost answer is not repeated blindly.** After a 500 or 503 the sheet is read again and only what is still missing is sent. A test makes a write land and then answer 500.
- **Rows it did not create are left alone.**

## What it was tested against

A local stand-in ([`tests/smartsheet_fake.py`](../tests/smartsheet_fake.py)) written from Smartsheet's API documentation (read 2026-12-30: rate limits, error codes) and the official Python SDK's request paths. The tests include 25 seeded random histories of suppliers, changing figures, hand-typed rows and failing calls (`tests/test_smartsheet_report.py`).

```bash
docker compose up -d --wait db
python -m pytest tests/test_smartsheet_report.py -o addopts=""
```
