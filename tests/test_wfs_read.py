"""The whole path: sample data served by the stand-in, read by the client, judged, stored. The generator says which problems
it planted, so a missed one and an invented one both fail."""
import json
from datetime import date
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command

from catalog.demo import wfs as sample
from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.models import StockAlert
from catalog.wholesale import alerts
from catalog.wholesale.walmart import WalmartError
from catalog.wholesale.wfs import read_wfs
from catalog.wholesale.wfs_client import WfsClient

pytestmark = pytest.mark.django_db

TODAY = date(2027, 1, 1)


@pytest.fixture
def made(tmp_path):
    paths, planted = sample.generate(tmp_path, TODAY)
    return paths, planted, json.loads(paths["wfs.json"].read_text(encoding="utf-8"))


@pytest.fixture
def served():
    running = []

    def start(data):
        standin = Standin([], wfs=data, per_minute=60000).start()
        running.append(standin)
        return standin

    yield start
    for standin in running:
        standin.close()


def read(standin, paths, **kwargs):
    client = WfsClient(CLIENT_ID, CLIENT_SECRET, standin.url, sleep=lambda s: None)
    kwargs.setdefault("lots_path", paths["lots.csv"])
    return read_wfs(client, today=TODAY, account="sample data", **kwargs)


def stored():
    return {(a.kind, a.sku, a.units) for a in StockAlert.objects.filter(cleared_at__isnull=True)}


def test_every_planted_problem_is_found_and_nothing_else(made, served):
    paths, planted, data = made
    result = read(served(data), paths)
    assert stored() == planted and result.counts.new == len(planted) == StockAlert.objects.count()
    assert {kind for kind, _, _ in planted} == {"short", "over", "damaged", "expiring", "lost", "mismatch"}


def test_the_sample_mismatch_shows_sent_received_and_on_hand_together(made, served):
    paths, _, data = made
    read(served(data), paths)
    row = StockAlert.objects.get(kind="mismatch")
    assert row.figures["shipped"] > 0 and row.figures["received"] > 0
    assert f"{row.figures['shipped']} sent, {row.figures['received']} received" in row.message
    assert f"the count on hand is {row.figures['on_hand']}" in row.message


@pytest.mark.parametrize("today", [date(2027, 1, 2), date(2027, 1, 15), date(2027, 3, 1), date(2028, 3, 1)])
def test_the_sample_plants_the_same_problems_whatever_day_it_is(tmp_path, served, today):
    paths, planted = sample.generate(tmp_path, today)
    client = WfsClient(CLIENT_ID, CLIENT_SECRET, served(json.loads(paths["wfs.json"].read_text(encoding="utf-8"))).url)
    read_wfs(client, today=today, lots_path=paths["lots.csv"], account="sample data")
    assert stored() == planted


def test_a_second_read_adds_nothing_and_a_handled_alert_stays_handled(made, served):
    paths, planted, data = made
    standin = served(data)
    read(standin, paths)
    row = StockAlert.objects.filter(kind="short").first()
    alerts.handle(row.pk, User.objects.create_user("buyer", password="local-test-only"), row.units)
    again = read(standin, paths).counts
    assert (again.new, again.changed, again.reopened, again.cleared) == (0, 0, 0, 0)
    assert StockAlert.objects.count() == len(planted) and StockAlert.objects.get(pk=row.pk).handled_at is not None


def test_a_problem_that_is_fixed_is_cleared_on_the_next_read(made, served):
    paths, _, data = made
    read(served(data), paths)
    for rows in data["shipment_items"].values():
        for row in rows:
            if row["receivedQty"] < row["itemQty"] - row["damagedQty"]:
                row["receivedQty"] = row["itemQty"] - row["damagedQty"]
    second = read_wfs(
        WfsClient(CLIENT_ID, CLIENT_SECRET, served(data).url), today=TODAY, account="sample data", lots_path=paths["lots.csv"]
    )
    assert second.counts.cleared == 2
    assert not StockAlert.objects.filter(kind="short", cleared_at__isnull=True).exists()


def test_a_read_that_fails_part_way_stores_and_clears_nothing(made, served):
    paths, planted, data = made
    read(served(data), paths)
    broken = dict(data, reconciliation={}, shipment_items={})  # the report is the last call made
    with pytest.raises(WalmartError):
        read(served(broken), paths)
    assert stored() == planted


def test_without_a_lot_sheet_expiry_alerts_are_left_as_they_were(made, served):
    paths, planted, data = made
    standin = served(data)
    read(standin, paths)
    assert read(standin, paths, lots_path=None).counts.cleared == 0
    assert stored() == planted


def test_a_shipment_that_left_the_window_read_keeps_its_alerts(made, served):
    paths, planted, data = made
    read(served(data), paths)
    read(served(data), paths, since_days=1)  # no shipment is that new
    assert stored() == planted


def test_the_demo_command_reads_twice_without_a_second_copy(tmp_path):
    out = StringIO()
    call_command("wfs_demo", out=str(tmp_path), stdout=out)
    total = StockAlert.objects.count()
    assert total > 5 and "read 2: 0 new" in out.getvalue()
    call_command("wfs_demo", out=str(tmp_path), stdout=StringIO())
    assert StockAlert.objects.count() == total


def test_the_alerts_command_takes_credentials_from_the_environment(made, served, monkeypatch):
    paths, planted, data = made
    standin = served(data)
    monkeypatch.delenv("WALMART_CLIENT_ID", raising=False)
    with pytest.raises(CommandError, match="WALMART_CLIENT_ID"):
        call_command("wfs_alerts", base_url=standin.url)
    monkeypatch.setenv("WALMART_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("WALMART_CLIENT_SECRET", CLIENT_SECRET)
    out = StringIO()
    call_command("wfs_alerts", base_url=standin.url, lots=str(paths["lots.csv"]), today="2027-01-01", stdout=out)
    assert f"{len(planted)} new" in out.getvalue() and StockAlert.objects.count() == len(planted)
    assert set(StockAlert.objects.values_list("account", flat=True)) == {standin.url.split("//")[1]}
    with pytest.raises(CommandError, match="404"):
        call_command("wfs_alerts", base_url=standin.url, today="2026-06-15")  # no report for that month
