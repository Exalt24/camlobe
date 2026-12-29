"""A local stand-in for the three Smartsheet endpoints used here, written from the vendor's API documentation."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "test-token"
TITLES = [
    "Key", "Month", "Supplier", "Feed runs", "Failed runs", "Partial runs", "Rows read", "Rows written", "Rows rejected",
    "New listings", "Delisted", "Reviews opened", "Reviews still open",
]


class FakeSmartsheet:
    def __init__(self, titles: list[str] | None = None):
        self.columns = [{"id": 100 + i, "index": i, "title": t, "type": "TEXT_NUMBER"} for i, t in enumerate(titles or TITLES)]
        self.rows: list[dict] = []
        self.requests: list[tuple[str, str]] = []
        self.failures: list[dict] = []  # {"method", "status", "code", "after_write", "retry_after"}
        self._next_id = 1000
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fake._serve(self, "GET")

            def do_POST(self):
                fake._serve(self, "POST")

            def do_PUT(self):
                fake._serve(self, "PUT")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/2.0"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def value(self, key: str, title: str):
        ids = {c["title"]: c["id"] for c in self.columns}
        row = next(r for r in self.rows if r["cells"].get(ids["Key"]) == key)
        return row["cells"].get(ids[title])

    def _answer(self, handler, status: int, body: dict, headers: dict | None = None):
        data = json.dumps(body).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        for name, text in (headers or {}).items():
            handler.send_header(name, text)
        handler.end_headers()
        handler.wfile.write(data)

    def _serve(self, handler, method: str):
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length)
        self.requests.append((method, handler.path))
        if handler.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._answer(handler, 401, {"errorCode": 1002, "message": "Your Access Token is invalid."})
        failure = next((f for f in self.failures if f["method"] == method), None)
        if failure:
            self.failures.remove(failure)
            if not failure.get("after_write"):
                headers = {"Retry-After": str(failure["retry_after"])} if failure.get("retry_after") else None
                return self._answer(handler, failure["status"], {"errorCode": failure["code"], "message": "stand-in failure"}, headers)
        parts = handler.path.strip("/").split("/")
        if parts[:2] != ["2.0", "sheets"] or len(parts) < 3 or parts[2] != "77":
            return self._answer(handler, 404, {"errorCode": 1006, "message": "Not Found."})
        if method == "GET":
            rows = [
                {"id": r["id"], "rowNumber": n, "cells": [{"columnId": c, "value": v} for c, v in r["cells"].items()]}
                for n, r in enumerate(self.rows, 1)
            ]
            return self._answer(handler, 200, {"id": 77, "name": "Month end", "columns": self.columns, "rows": rows})
        body = json.loads(raw)
        if method == "POST":
            for item in body:
                if item.get("toTop") and item.get("toBottom"):
                    return self._answer(handler, 400, {"errorCode": 1062, "message": "Invalid row location."})
                self._next_id += 1
                self.rows.append({"id": self._next_id, "cells": {c["columnId"]: c["value"] for c in item["cells"]}})
        else:
            by_id = {r["id"]: r for r in self.rows}
            if any(item["id"] not in by_id for item in body):
                return self._answer(handler, 404, {"errorCode": 1006, "message": "Not Found."})
            for item in body:
                by_id[item["id"]]["cells"].update({c["columnId"]: c["value"] for c in item["cells"]})
        if failure:  # the write landed and the answer is an error
            return self._answer(handler, failure["status"], {"errorCode": failure["code"], "message": "stand-in failure"})
        return self._answer(handler, 200, {"message": "SUCCESS", "resultCode": 0, "result": []})
