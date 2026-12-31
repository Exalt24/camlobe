"""A local stand-in for the two Walmart endpoints the client calls, written from the developer documentation.

It checks what the documentation says is required (Basic auth on the token call, the WM_ headers, a live access token),
limits item search with a token bucket and reports it in the response headers, answers `{}` when nothing matches, and can
fail every Nth search on request. It is not Walmart: real answers, real limits and real refusals will differ.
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


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class Standin:
    def __init__(
        self, items: list[dict], per_minute: float = 200, capacity: int | None = None, host: str = "127.0.0.1", port: int = 0,
        fail_every: int = 0, token_lifetime: int = 900, clock=time.time,
    ):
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

        def answer(self, status: int, body: dict, headers: dict | None = None) -> None:
            data = json.dumps(body).encode()
            standin.stats[f"status_{status}"] += 1
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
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
            if url.path != "/v3/items/walmart/search":
                return self.answer(404, {"error": [{"code": "NOT_FOUND"}]})
            standin.stats["search_requests"] += 1
            if standin.clock() >= standin.issued.get(self.headers.get("WM_SEC.ACCESS_TOKEN", ""), 0):
                return self.answer(401, {"error": [{"code": "UNAUTHORIZED"}]})
            if self.missing_headers():
                return self.answer(400, {"error": [{"code": "MISSING_HEADER"}]})
            allowed, left, next_at = standin.take()
            limit = {"x-current-token-count": str(left), "x-next-replenishment-time": str(int(next_at * 1000))}
            if not allowed:
                return self.answer(429, {"error": [{"code": "REQUEST_THRESHOLD_VIOLATED"}]}, limit)
            if standin.fail_every and standin.stats["search_requests"] % standin.fail_every == 0:
                return self.answer(503, {"error": [{"code": "SERVICE_UNAVAILABLE"}]}, limit)
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            if not {"query", "upc", "gtin", "ean"} & set(params):
                return self.answer(400, {"error": [{"code": "MISSING_REQUEST_PARAM.GMP_ITEM_QUERY_API"}]}, limit)
            found = standin.find(params)
            return self.answer(200, {"items": found} if found else {}, limit)

    return Handler
