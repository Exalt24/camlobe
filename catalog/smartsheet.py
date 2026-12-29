"""A small Smartsheet API 2.0 client and an upsert that is safe to run again.

The sheet is keyed by the column titled "Key". Columns are found by title, so a renamed column stops the run instead of
filling the wrong one. See docs/smartsheet.md.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import requests

DEFAULT_BASE_URL = "https://api.smartsheet.com/2.0"
KEY_COLUMN = "Key"
RATE_LIMIT_WAIT = 60  # the vendor asks for at least 60 s after error 4003
TRANSIENT = {500, 502, 503, 504}


class SmartsheetError(Exception):
    def __init__(self, message: str, status: int = 0, code: int = 0):
        super().__init__(message)
        self.status = status
        self.code = code

    @property
    def transient(self) -> bool:
        return self.status in TRANSIENT or self.status == 0


class SmartsheetClient:
    def __init__(self, token: str, base_url: str = DEFAULT_BASE_URL, sleep=time.sleep, attempts: int = 4, timeout: int = 30):
        if not token:
            raise SmartsheetError("no Smartsheet token: set SMARTSHEET_TOKEN", status=401)
        self.base_url = base_url.rstrip("/")
        self.sleep = sleep
        self.attempts = attempts
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"

    def _request(self, method: str, path: str, body=None) -> dict:
        for attempt in range(1, self.attempts + 1):
            try:
                response = self.session.request(method, self.base_url + path, json=body, timeout=self.timeout)
            except requests.RequestException as exc:
                raise SmartsheetError(f"{method} {path}: {exc.__class__.__name__}") from None
            if response.status_code < 400:
                return response.json()
            try:
                detail = response.json()
            except ValueError:
                detail = {}
            # a 429 was refused before it did anything, so sending the same request again cannot write twice
            if response.status_code == 429 and attempt < self.attempts:
                self.sleep(float(response.headers.get("Retry-After") or RATE_LIMIT_WAIT))
                continue
            raise SmartsheetError(
                f"{method} {path}: HTTP {response.status_code}, error {detail.get('errorCode', 0)}, {detail.get('message', 'no message')}",
                status=response.status_code,
                code=int(detail.get("errorCode", 0)),
            )

    def get_sheet(self, sheet_id) -> dict:
        return self._request("GET", f"/sheets/{sheet_id}")

    def add_rows(self, sheet_id, rows: list[dict]) -> dict:
        return self._request("POST", f"/sheets/{sheet_id}/rows", rows)

    def update_rows(self, sheet_id, rows: list[dict]) -> dict:
        return self._request("PUT", f"/sheets/{sheet_id}/rows", rows)


@dataclass
class Published:
    added: int = 0
    updated: int = 0
    unchanged: int = 0


def plan(sheet: dict, records: list[dict]) -> tuple[list[dict], list[dict], int]:
    """What has to change in this sheet: rows to add, rows to update and the number already right."""
    columns = {c["title"]: c["id"] for c in sheet.get("columns", [])}
    wanted = [KEY_COLUMN] + [t for t in (records[0] if records else {}) if t != KEY_COLUMN]
    missing = [t for t in wanted if t not in columns]
    if missing:
        raise SmartsheetError(f"the sheet has no column titled: {', '.join(missing)}")
    existing: dict[str, dict] = {}
    for row in sheet.get("rows", []):
        values = {c["columnId"]: c.get("value") for c in row.get("cells", [])}
        key = values.get(columns[KEY_COLUMN])
        if not key:
            continue
        if key in existing:
            raise SmartsheetError(f"two rows carry the key {key}: delete one and run again")
        existing[key] = {"id": row["id"], "values": values}
    adds, updates, unchanged = [], [], 0
    for record in records:
        found = existing.get(record[KEY_COLUMN])
        if found is None:
            adds.append({"toBottom": True, "cells": [{"columnId": columns[t], "value": v} for t, v in record.items()]})
            continue
        cells = [{"columnId": columns[t], "value": v} for t, v in record.items() if found["values"].get(columns[t]) != v]
        if cells:
            updates.append({"id": found["id"], "cells": cells})
        else:
            unchanged += 1
    return adds, updates, unchanged


def publish(client: SmartsheetClient, sheet_id, records: list[dict], rounds: int = 3) -> Published:
    """Upsert the records by key. After a transient failure the sheet is read again before anything is re-sent,
    because a write whose answer was lost may already be there. The counts are those of the first read."""
    total = None
    for attempt in range(1, rounds + 1):
        try:
            adds, updates, unchanged = plan(client.get_sheet(sheet_id), records)
            if total is None:
                total = Published(added=len(adds), updated=len(updates), unchanged=unchanged)
            if updates:
                client.update_rows(sheet_id, updates)
            if adds:
                client.add_rows(sheet_id, adds)
            return total
        except SmartsheetError as exc:
            if not exc.transient or attempt == rounds:
                raise
            client.sleep(2**attempt)
    raise ValueError("rounds must be at least 1")
