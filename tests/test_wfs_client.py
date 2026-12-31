"""The WFS calls against the local stand-in (a real HTTP server), then against answers that are wrong on purpose.

The field names come from Walmart's developer pages (docs/wfs-alerts.md). Nothing here talks to Walmart. A list that cannot be
read whole must fail: a short list read as a whole one would mark real problems as over.
"""
from datetime import date

import pytest
import requests

from catalog.demo.walmart_standin import CLIENT_ID, CLIENT_SECRET, Standin
from catalog.wholesale.walmart import WalmartError
from catalog.wholesale.wfs_client import Movement, Shipment, ShipmentItem, Stock, WfsClient

HEADER = (
    "Start Date,End Date,GTIN,Walmart Item ID,Product Name,Vendor SKU,Fulfillment Center,Starting Quantity,Received,Sold,Lost,"
    "Found,Undelivered,FC Transfer,Returned to Seller,Removed,Ending (Final) Quantity"
)


def csv_row(sku, fc, start, received, sold, lost, found, undelivered, transfer, returned, removed, end):
    numbers = (start, received, sold, lost, found, undelivered, transfer, returned, removed, end)
    return f"2026-12-01,2026-12-31,00012345678905,1,Item,{sku},{fc}," + ",".join(str(n) for n in numbers)


def shipment(number, status="CLOSED"):
    return {"shipmentId": f"S{number:03d}", "inboundOrderId": "IO1", "status": status, "createdDate": "2026-12-01T10:00:00.000Z",
            "shipmentUnits": 10, "receivedUnits": 10}


def item(shipment_id, sku, shipped, received, damaged=0):
    return {"shipmentId": shipment_id, "inboundOrderId": "IO1", "sku": sku, "gtin": "00012345678905", "itemDesc": "Item",
            "itemQty": shipped, "receivedQty": received, "damagedQty": damaged, "fillRate": 0}


def stock(sku, on_hand, inbound=0, moving=0):
    return {"itemInformation": {"sku": sku, "gtin": "00012345678905", "itemName": "Item"},
            "inventoryData": {"availableUnits": on_hand - moving, "reservedUnits": 0, "inboundUnits": inbound, "onhandUnits": on_hand,
                              "unavailableUnits": {"inventoryReviewUnits": 0, "inventoryMovementUnits": moving}}}


def data(**changed):
    made = {
        "shipments": [shipment(n) for n in range(1, 8)],
        "shipment_items": {"S001": [item("S001", f"SKU-{n}", 10, 10) for n in range(7)]},
        "inventory": [stock(f"SKU-{n}", 5 + n, inbound=n, moving=1) for n in range(7)],
        "reconciliation": {"12-2026": "\n".join([HEADER, csv_row("SKU-1", "PHL1", 10, 20, -5, -1, 0, 0, -2, 0, -3, 19)]) + "\n"},
    }
    made.update(changed)
    return made


@pytest.fixture
def served():
    made = []

    def start(wfs=None, **kwargs):
        kwargs.setdefault("per_minute", 60000)
        standin = Standin([], wfs=wfs if wfs is not None else data(), **kwargs).start()
        made.append(standin)
        return standin

    yield start
    for standin in made:
        standin.close()


def client(standin, **kwargs):
    kwargs.setdefault("sleep", lambda s: None)
    return WfsClient(CLIENT_ID, CLIENT_SECRET, standin.url, **kwargs)


def test_shipments_items_and_inventory_are_read_across_every_page(served):
    standin = served()
    api = client(standin, page_size=3)
    assert api.shipments(date(2026, 7, 1)) == [Shipment(f"S{n:03d}", "CLOSED") for n in range(1, 8)]
    assert api.shipment_items("S001") == [ShipmentItem("S001", f"SKU-{n}", 10, 10, 0) for n in range(7)]
    assert api.inventory() == [Stock(f"SKU-{n}", 5 + n, n, 1) for n in range(7)]
    assert api.stats["read_requests"] == 9 and api.stats["token_requests"] == 1
    assert standin.seen[0] == ("/v3/fulfillment/inbound-shipments", {"offset": "0", "limit": "3", "fromCreateDate": "2026-07-01T00:00:00Z"})


def test_a_server_that_gives_fewer_than_asked_is_still_read_to_the_end(served):
    api = client(served(max_page=2), page_size=50)
    assert len(api.shipments(date(2026, 7, 1))) == 7 and len(api.inventory()) == 7


def test_an_account_with_nothing_is_an_empty_list(served):
    api = client(served(data(shipments=[], shipment_items={}, inventory=[])))
    assert api.shipments(date(2026, 7, 1)) == [] and api.shipment_items("S001") == [] and api.inventory() == []


def test_the_reconciliation_report_is_added_up_over_fulfillment_centers(served):
    text = "\n".join([
        "﻿" + HEADER.replace("Ending (Final) Quantity", "Ending (Final) Quantity*").replace("Sold", "Sold*"),
        csv_row("SKU-1", "PHL1", 10, 20, -5, -1, 0, 0, -2, 0, -3, 19),
        csv_row("SKU-1", "DFW2", 0, 2, 0, 0, 1, 1, 0, -1, 0, 3),
        csv_row("SKU-2", "PHL1", 4, 0, 4, 0, 0, 0, 0, 0, 0, 0),  # an outflow printed without its minus sign reads the same
    ]) + "\n"
    standin = served(data(reconciliation={"12-2026": text}))
    api = client(standin)
    assert api.reconciliation(date(2026, 12, 15)) == [
        Movement("SKU-1", start=10, received=22, sold=5, lost=1, found=1, undelivered=1, transferred=2, returned=1, removed=3, end=22),
        Movement("SKU-2", start=4, received=0, sold=4, lost=0, found=0, undelivered=0, transferred=0, returned=0, removed=0, end=0),
    ]
    path, params = standin.seen[-1]
    assert path == "/v3/report/wfs/inventoryReconciliationReport" and params == {"monthYear": "12-2026"}
    assert standin.last_headers["WM_GLOBAL_VERSION"] == "3.1" and standin.last_headers["WM_MARKET"] == "us"


@pytest.mark.parametrize(
    "text, why",
    [
        (HEADER.replace(",Lost", "") + "\n", "lost"),
        (HEADER + "\n" + csv_row("SKU-1", "PHL1", 10, "many", 0, 0, 0, 0, 0, 0, 0, 10) + "\n", "line 2"),
        (HEADER + "\n" + csv_row("", "PHL1", 1, 0, 0, 0, 0, 0, 0, 0, 0, 1) + "\n", "line 2"),
        ("", "empty"),
    ],
)
def test_a_report_that_cannot_be_read_whole_is_refused(served, text, why):
    with pytest.raises(WalmartError, match=why):
        client(served(data(reconciliation={"12-2026": text}))).reconciliation(date(2026, 12, 15))


def test_a_refused_call_raises_with_its_status(served):
    with pytest.raises(WalmartError) as err:
        client(served()).reconciliation(date(2026, 6, 1))  # no report for that month
    assert err.value.status == 404


def test_a_503_is_retried(served):
    standin = served(fail_every=2)
    api = client(standin, page_size=3)
    assert len(api.shipments(date(2026, 7, 1))) == 7 and api.stats["retried"] >= 1


class Answers:
    """A token, then the listed JSON bodies one by one."""

    def __init__(self, *bodies):
        self.bodies = list(bodies)

    def request(self, method, url, **kwargs):
        body = {"access_token": "t", "expires_in": 900} if url.endswith("/v3/token") else self.bodies.pop(0)
        response = requests.Response()
        response.status_code = 200
        response.json = lambda: body
        return response


def scripted(*bodies):
    return WfsClient("id", "secret", "http://localhost", session=Answers(*bodies), page_size=2)


def page(rows, total=None, offset=0):
    return {"headers": {"limit": 2, "offset": offset, "totalCount": len(rows) if total is None else total}, "payload": rows}


@pytest.mark.parametrize(
    "bodies",
    [
        [page([shipment(1)], total=3), page([], total=3, offset=1)],  # the list stopped short of its own count
        [page([shipment(1), shipment(2)], total=4), page([shipment(1), shipment(2)], total=4, offset=0)],  # offset ignored
        [{"payload": "none"}],
        [{"headers": {}, "payload": [{"status": "CLOSED"}]}],  # a shipment without its id
        [[]],
    ],
)
def test_a_list_that_is_short_repeated_or_not_the_documented_shape_is_refused(bodies):
    with pytest.raises(WalmartError):
        scripted(*bodies).shipments(date(2026, 7, 1))


def test_without_a_total_count_only_an_empty_page_ends_the_list():
    # a server that gives fewer than asked and no count would otherwise look finished after its first page
    api = scripted({"payload": [shipment(1)]}, {"payload": [shipment(2)]}, {"payload": [shipment(3)]}, {"payload": []})
    assert [s.shipment_id for s in api.shipments(date(2026, 7, 1))] == ["S001", "S002", "S003"]


@pytest.mark.parametrize("field, value", [("receivedQty", None), ("receivedQty", "7"), ("itemQty", -1), ("damagedQty", 1.5), ("itemQty", True)])
def test_a_quantity_that_is_missing_or_not_a_count_is_never_read_as_zero(field, value):
    row = item("S001", "SKU-1", 10, 10)
    row[field] = value
    if value is None:
        del row[field]
    with pytest.raises(WalmartError):
        scripted(page([row])).shipment_items("S001")


def test_an_item_of_another_shipment_is_refused():
    with pytest.raises(WalmartError, match="S002"):
        scripted(page([item("S002", "SKU-1", 1, 1)])).shipment_items("S001")
