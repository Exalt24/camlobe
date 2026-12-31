"""A local stand-in for the Walmart endpoints the clients call, written from the developer documentation.

It checks what the documentation says is required (Basic auth on the token call, the WM_ headers, a live access token),
limits reads with a token bucket and reports it in the response headers, answers `{}` when no item matches, and can
fail every Nth search on request. Given `wfs` data it also serves the inbound shipment, shipment item, WFS inventory and
reconciliation report calls. It is not Walmart: real answers, real limits and real refusals will differ.
"""
from __future__ import annotations

import base64
import json
import re
import secrets
import threading
import time
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..wholesale.walmart import SERVICE_NAME

CLIENT_ID, CLIENT_SECRET = "standin-client", "standin-secret"  # not credentials: the stand-in's fixed pair
SEARCH_RESULTS = 10
SEARCH_PATH = "/v3/items/walmart/search"
SHIPMENTS_PATH = "/v3/fulfillment/inbound-shipments"
ITEMS_PATH = "/v3/fulfillment/inbound-shipment-items"
INVENTORY_PATH = "/v3/wfs/inventory"
REPORT_PATH = "/v3/report/wfs/inventoryReconciliationReport"


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class Standin:
    def __init__(
        self, items: list[dict], per_minute: float = 200, capacity: int | None = None, host: str = "127.0.0.1", port: int = 0,
        fail_every: int = 0, token_lifetime: int = 900, clock=time.time, wfs: dict | None = None, max_page: int = 300,
    ):
        self.wfs, self.max_page = wfs, max_page
        self.seen: list[tuple[str, dict]] = []  # (path, query) of every authorised read
        self.last_headers: dict[str, str] = {}
        self.by_gtin: dict[str, list[dict]] = defaultdict(list)
        self.index: dict[str, set[int]] = defaultdict(set)
        self.items = []
        for item in items:
            public = {k: v for k, v in item.items() if k != "gtin14"}
            if item.get("gtin14"):
                self.by_gtin[item["gtin14"]].append(public)
            words = _words(f"{item.get('brand', '')} {item.get('title', '')}")
            for word in words:
                self.index[word].add(len(self.items))
            self.items.append((public, words))
        self.rate = per_minute / 60
        self.capacity = capacity if capacity is not None else max(1, int(per_minute))
        self.tokens, self.stamp, self.clock = float(self.capacity), clock(), clock
        self.fail_every, self.token_lifetime = fail_every, token_lifetime
        self.issued: dict[str, float] = {}
        self.stats: Counter = Counter()
        self.lock = threading.Lock()
        self.server = ThreadingHTTPServer((host, port), _handler(self))
        self.server.daemon_threads = True
        self._thread: threading.Thread | None = None

    @classmethod
    def from_file(cls, path: str | Path, **kwargs) -> "Standin":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), **kwargs)

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "Standin":
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        if self._thread:
            self.server.shutdown()
            self._thread.join(timeout=5)
        self.server.server_close()

    def take(self) -> tuple[bool, int, float]:
        """(allowed, tokens left, epoch seconds at which the next token arrives)."""
        with self.lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + (now - self.stamp) * self.rate)
            self.stamp = now
            allowed = self.tokens >= 1
            if allowed:
                self.tokens -= 1
            next_at = now + max(0.0, 1 - (self.tokens % 1 if self.tokens >= 1 else self.tokens)) / self.rate
            return allowed, int(self.tokens), next_at

    def wfs_page(self, path: str, params: dict[str, str]) -> dict:
        """One page of a WFS list, in the documented envelope."""
        offset = int(params.get("offset", 0))
        limit = min(int(params.get("limit", 10)), self.max_page)
        if path == SHIPMENTS_PATH:
            since = params.get("fromCreateDate", "")
            rows = [r for r in self.wfs["shipments"] if r["createdDate"] >= since[:10]]
        elif path == ITEMS_PATH:
            rows = self.wfs["shipment_items"].get(params.get("shipmentId", ""), [])
        else:
            rows = self.wfs["inventory"]
        headers = {"offset": offset, "limit": limit, "totalCount": len(rows)}
        page = rows[offset:offset + limit]
        return {"status": "OK", "headers": headers, "payload": {"inventory": page} if path == INVENTORY_PATH else page}

    def find(self, params: dict[str, str]) -> list[dict]:
        if "upc" in params:
            return self.by_gtin.get(params["upc"].zfill(14), [])
        if "gtin" in params:
            return self.by_gtin.get(params["gtin"].zfill(14), [])
        words = _words(params.get("query", ""))
        rarest = sorted((w for w in words if w in self.index), key=lambda w: len(self.index[w]))[:3]
        if not rarest:
            return []
        candidates = set.intersection(*(self.index[w] for w in rarest[:2])) or self.index[rarest[0]]
        ranked = sorted(candidates, key=lambda i: (-len(words & self.items[i][1]) / len(words | self.items[i][1]), i))
        return [self.items[i][0] for i in ranked[:SEARCH_RESULTS]]


def _handler(standin: Standin):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True  # headers and body are two writes: Nagle would add 40 ms to every answer

        def log_message(self, *args):
            pass

        def answer(self, status: int, body: dict | str, headers: dict | None = None) -> None:
            is_file = isinstance(body, str)
            data = body.encode() if is_file else json.dumps(body).encode()
            standin.stats[f"status_{status}"] += 1
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream" if is_file else "application/json")
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def missing_headers(self) -> bool:
            return self.headers.get("WM_SVC.NAME") != SERVICE_NAME or not self.headers.get("WM_QOS.CORRELATION_ID")

        def do_POST(self):
            form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
            if urlsplit(self.path).path != "/v3/token":
                return self.answer(404, {"error": [{"code": "NOT_FOUND"}]})
            standin.stats["token_requests"] += 1
            expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
            if self.headers.get("Authorization") != expected:
                return self.answer(401, {"error": [{"code": "UNAUTHORIZED"}]})
            if self.missing_headers() or form.get("grant_type") != ["client_credentials"]:
                return self.answer(400, {"error": [{"code": "INVALID_REQUEST"}]})
            token = secrets.token_urlsafe(24)
            standin.issued[token] = standin.clock() + standin.token_lifetime
            return self.answer(200, {"access_token": token, "token_type": "Bearer", "expires_in": standin.token_lifetime})

        def do_GET(self):
            url = urlsplit(self.path)
            wfs_paths = (SHIPMENTS_PATH, ITEMS_PATH, INVENTORY_PATH, REPORT_PATH) if standin.wfs is not None else ()
            if url.path != SEARCH_PATH and url.path not in wfs_paths:
                return self.answer(404, {"error": [{"code": "NOT_FOUND"}]})
            counter = "search_requests" if url.path == SEARCH_PATH else "read_requests"
            standin.stats[counter] += 1
            if standin.clock() >= standin.issued.get(self.headers.get("WM_SEC.ACCESS_TOKEN", ""), 0):
                return self.answer(401, {"error": [{"code": "UNAUTHORIZED"}]})
            if self.missing_headers():
                return self.answer(400, {"error": [{"code": "MISSING_HEADER"}]})
            allowed, left, next_at = standin.take()
            limit = {"x-current-token-count": str(left), "x-next-replenishment-time": str(int(next_at * 1000))}
            if not allowed:
                return self.answer(429, {"error": [{"code": "REQUEST_THRESHOLD_VIOLATED"}]}, limit)
            if standin.fail_every and standin.stats[counter] % standin.fail_every == 0:
                return self.answer(503, {"error": [{"code": "SERVICE_UNAVAILABLE"}]}, limit)
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            standin.seen.append((url.path, params))
            standin.last_headers = dict(self.headers.items())
            if url.path == REPORT_PATH:
                if self.headers.get("WM_GLOBAL_VERSION") != "3.1" or not self.headers.get("WM_MARKET"):
                    return self.answer(400, {"error": [{"code": "MISSING_HEADER"}]}, limit)
                report = standin.wfs["reconciliation"].get(params.get("monthYear", ""))
                if report is None:
                    return self.answer(404, {"error": [{"code": "NOT_FOUND"}]}, limit)
                return self.answer(200, report, limit)
            if url.path != SEARCH_PATH:
                return self.answer(200, standin.wfs_page(url.path, params), limit)
            if not {"query", "upc", "gtin", "ean"} & set(params):
                return self.answer(400, {"error": [{"code": "MISSING_REQUEST_PARAM.GMP_ITEM_QUERY_API"}]}, limit)
            found = standin.find(params)
            return self.answer(200, {"items": found} if found else {}, limit)

    return Handler
