"""The month-end figures and the Smartsheet upsert, against a local stand-in (tests/smartsheet_fake.py)."""
import datetime as dt
import random

import pytest
from django.core.management import CommandError, call_command

from catalog import month_report, smartsheet
from catalog.models import PipelineRun

from .helpers import get_supplier, row, run_all, write_csv
from .smartsheet_fake import TITLES, TOKEN, FakeSmartsheet


@pytest.fixture
def fake():
    server = FakeSmartsheet()
    yield server
    server.close()


@pytest.fixture
def waits():
    return []


@pytest.fixture
def client(fake, waits):
    return smartsheet.SmartsheetClient(TOKEN, base_url=fake.url, sleep=waits.append)


def record(key="2026-11|s1", read=10):
    values = dict.fromkeys(TITLES, 0)
    values.update({"Key": key, "Month": key[:7], "Supplier": "S1", "Rows read": read})
    return values


def test_month_bounds_roll_over_the_year():
    start, end = month_report.month_bounds("2026-12")
    assert (start.year, start.month, end.year, end.month) == (2026, 12, 2027, 1)
    assert month_report.previous_month(dt.date(2027, 1, 1)) == "2026-12"
    for bad in ("2026-13", "2026-1", "November", ""):
        with pytest.raises(ValueError):
            month_report.month_bounds(bad)


@pytest.mark.django_db
def test_figures_come_from_the_runs_of_that_month_only(tmp_path):
    supplier = get_supplier("s1")
    path = write_csv(tmp_path / "feed.csv", [row("A-100"), row("A-200"), row("", desc="no number")])
    run = run_all(supplier, path)
    month = run.started_at.strftime("%Y-%m")
    [figures] = month_report.build(month)
    assert figures["Key"] == f"{month}|s1"
    assert (figures["Feed runs"], figures["Failed runs"], figures["Rows read"], figures["Rows written"], figures["Rows rejected"]) == (1, 0, 3, 2, 1)
    assert figures["New listings"] == 2
    PipelineRun.objects.filter(pk=run.pk).update(started_at=dt.datetime(2020, 1, 15, tzinfo=dt.timezone.utc))
    assert month_report.build(month)[0]["Feed runs"] == 0
    assert month_report.build("2020-01")[0]["Rows read"] == 3


def test_a_second_publish_writes_nothing(fake, client):
    records = [record("2026-11|s1"), record("2026-11|s2")]
    assert smartsheet.publish(client, 77, records) == smartsheet.Published(added=2)
    fake.requests.clear()
    assert smartsheet.publish(client, 77, records) == smartsheet.Published(unchanged=2)
    assert [method for method, _ in fake.requests] == ["GET"]


def test_a_changed_figure_updates_the_same_row(fake, client):
    smartsheet.publish(client, 77, [record(read=10)])
    before = fake.rows[0]["id"]
    assert smartsheet.publish(client, 77, [record(read=12)]) == smartsheet.Published(updated=1)
    assert len(fake.rows) == 1 and fake.rows[0]["id"] == before
    assert fake.value("2026-11|s1", "Rows read") == 12


def test_a_rate_limit_waits_and_sends_again(fake, client, waits):
    fake.failures.append({"method": "POST", "status": 429, "code": 4003})
    assert smartsheet.publish(client, 77, [record()]).added == 1
    assert waits == [smartsheet.RATE_LIMIT_WAIT]
    assert len(fake.rows) == 1


def test_a_write_whose_answer_was_lost_is_not_repeated(fake, client, waits):
    fake.failures.append({"method": "POST", "status": 500, "code": 4004, "after_write": True})
    smartsheet.publish(client, 77, [record()])
    assert len(fake.rows) == 1
    assert [method for method, _ in fake.requests] == ["GET", "POST", "GET"]


def test_maintenance_that_does_not_end_is_reported(fake, client):
    fake.failures.extend({"method": "GET", "status": 503, "code": 4001} for _ in range(3))
    with pytest.raises(smartsheet.SmartsheetError) as caught:
        smartsheet.publish(client, 77, [record()])
    assert caught.value.code == 4001 and fake.rows == []


def test_a_renamed_column_stops_the_run(client, fake):
    fake.columns[6]["title"] = "Rows received"
    with pytest.raises(smartsheet.SmartsheetError, match="Rows read"):
        smartsheet.publish(client, 77, [record()])
    assert fake.rows == []


def test_two_rows_with_one_key_are_refused(client, fake):
    smartsheet.publish(client, 77, [record()])
    fake.rows.append({"id": 5, "cells": dict(fake.rows[0]["cells"])})
    with pytest.raises(smartsheet.SmartsheetError, match="two rows"):
        smartsheet.publish(client, 77, [record(read=99)])


def test_a_wrong_token_is_reported_without_printing_it(fake):
    client = smartsheet.SmartsheetClient("wrong-secret-value", base_url=fake.url, sleep=lambda s: None)
    with pytest.raises(smartsheet.SmartsheetError) as caught:
        client.get_sheet(77)
    assert caught.value.code == 1002 and "wrong-secret-value" not in str(caught.value)


@pytest.mark.django_db
def test_the_command_publishes_and_a_dry_run_sends_nothing(fake, tmp_path, monkeypatch, capsys):
    run = run_all(get_supplier("s1"), write_csv(tmp_path / "feed.csv", [row("A-100")]))
    month = run.started_at.strftime("%Y-%m")
    monkeypatch.setenv("SMARTSHEET_TOKEN", TOKEN)
    monkeypatch.setenv("SMARTSHEET_BASE_URL", fake.url)
    call_command("smartsheet_report", month=month, sheet_id="77", dry_run=True)
    assert fake.requests == [] and f"{month}|s1" in capsys.readouterr().out
    call_command("smartsheet_report", month=month, sheet_id="77")
    assert "1 rows added" in capsys.readouterr().out
    call_command("smartsheet_report", month=month, sheet_id="77")
    assert "1 already right" in capsys.readouterr().out
    with pytest.raises(CommandError):
        call_command("smartsheet_report", month="2026-13", sheet_id="77")


@pytest.mark.parametrize("seed", range(25))
def test_random_months_with_failures_keep_one_right_row_per_key(seed, fake, client):
    """Suppliers come and go, figures change, a person adds a row of their own, and calls fail before or after
    they write. After every run that succeeds: one row per key with the latest figures, other rows untouched."""
    rng = random.Random(seed)
    latest: dict[str, dict] = {}
    note = {"id": 9, "cells": {100 + TITLES.index("Supplier"): "typed by hand"}}
    fake.rows.append({"id": note["id"], "cells": dict(note["cells"])})
    keys = [f"2026-{m:02d}|{s}" for m in (10, 11) for s in ("s1", "s10", "S1", "s1 ")]
    for _ in range(8):
        batch = [record(key, read=rng.randrange(3)) for key in rng.sample(keys, rng.randrange(1, len(keys)))]
        fake.failures.clear()
        for _ in range(rng.randrange(3)):
            method = rng.choice(["GET", "POST", "PUT"])
            status, code = rng.choice([(429, 4003), (500, 4004), (503, 4001)])
            after = method != "GET" and status == 500 and rng.random() < 0.7
            fake.failures.append({"method": method, "status": status, "code": code, "after_write": after})
        before = {key for key in latest}
        done = smartsheet.publish(client, 77, batch, rounds=4)
        latest.update({r["Key"]: r for r in batch})
        assert done.added + done.updated + done.unchanged == len(batch)
        assert done.added == len({r["Key"] for r in batch} - before)
        stored = [row for row in fake.rows if row["cells"].get(100)]
        assert sorted(row["cells"][100] for row in stored) == sorted(latest)
        for row_ in stored:
            want = latest[row_["cells"][100]]
            assert {title: row_["cells"][100 + i] for i, title in enumerate(TITLES)} == want
        assert fake.rows[0] == note
