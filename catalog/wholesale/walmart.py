"""A small Walmart Marketplace client: a token, then item search by UPC, GTIN or keywords.

Written from developer.walmart.com (read 2026-12-31): the Token API (client credentials, a 15 minute token), Item search
(`GET /v3/items/walmart/search`, `{}` when nothing matches) and the rate limiting guide (a token bucket per endpoint,
reported in response headers). It is tested against the local stand-in in catalog/demo/walmart_standin.py, not against a
seller account. See docs/wholesale.md.
"""
from __future__ import annotations

import base64
import random
import time
import uuid
from urllib.parse import urlsplit

import requests

from ..ingest.rest import _retry_after

DEFAULT_BASE_URL = "https://marketplace.walmartapis.com"
SERVICE_NAME = "Walmart Marketplace"
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
TOKEN_MARGIN = 60  # seconds before expiry at which a new token is asked for
# the developer pages spell this header two ways and give no unit for its value, so both spellings and both epochs are read
REPLENISH_HEADERS = ("x-next-replenishment-time", "x-next-replenish-time")
COUNT_HEADER = "x-current-token-count"
MAX_WAIT = 120.0
MARGIN = 0.05  # seconds past the replenishment time: a clock a few milliseconds early earns a 429


class WalmartError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def replenish_at(headers) -> float | None:
    """The replenishment time as epoch seconds, from either header spelling, in milliseconds or seconds."""
    for name in REPLENISH_HEADERS:
        value = headers.get(name)
        if value:
            try:
                number = float(value)
            except ValueError:
                return None
            return number / 1000 if number > 1e11 else number
    return None


class WalmartClient:
    def __init__(
        self, client_id: str, client_secret: str, base_url: str = DEFAULT_BASE_URL, *, session=None, sleep=time.sleep,
        clock=time.time, rng=random.random, attempts: int = 5, backoff: float = 0.5, max_backoff: float = 30.0,
        timeout: tuple[float, float] = (5.0, 30.0),
    ):
        if not client_id or not client_secret:
            raise WalmartError("no Walmart credentials: set WALMART_CLIENT_ID and WALMART_CLIENT_SECRET", status=401)
        parts = urlsplit(base_url)
        if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise WalmartError("the base URL must be https: the client secret is sent with the token request")
        self.base_url = base_url.rstrip("/")
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self.session = session or requests.Session()
        self.sleep, self.clock, self.rng = sleep, clock, rng
        self.attempts, self.backoff, self.max_backoff, self.timeout = attempts, backoff, max_backoff, timeout
        self._token = ""
        self._token_expires = 0.0
        self._hold_until = 0.0  # set when the bucket reported itself empty
        self.stats = {"token_requests": 0, "search_requests": 0, "throttled": 0, "retried": 0, "seconds_waited": 0.0}

    # ---- transport ---------------------------------------------------------------------------------------------------

    def _wait(self, seconds: float) -> None:
        seconds = min(max(0.0, seconds), MAX_WAIT)
        if seconds:
            self.stats["seconds_waited"] += seconds
            self.sleep(seconds)

    def _delay(self, attempt: int) -> float:
        """Exponential backoff with jitter: between half and all of backoff x 2^(attempt - 1), capped."""
        return min(self.max_backoff, self.backoff * 2 ** (attempt - 1)) * (0.5 + self.rng() / 2)

    def _headers(self) -> dict[str, str]:
        return {"Accept": "application/json", "WM_SVC.NAME": SERVICE_NAME, "WM_QOS.CORRELATION_ID": str(uuid.uuid4())}

    def _send(self, counter: str, what: str, method: str, path: str, headers, **kwargs) -> requests.Response:
        """One logical call: waits out an empty bucket, retries what is worth retrying, and raises for the rest."""
        for attempt in range(1, self.attempts + 1):
            self._wait(self._hold_until - self.clock())
            self._hold_until = 0.0
            self.stats[counter] += 1
            try:
                response = self.session.request(method, self.base_url + path, headers=headers(), timeout=self.timeout, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt == self.attempts:
                    raise WalmartError(f"{what}: {type(exc).__name__} on every one of {attempt} attempts") from None
                self.stats["retried"] += 1
                self._wait(self._delay(attempt))
                continue
            except requests.RequestException as exc:
                raise WalmartError(f"{what}: {type(exc).__name__}") from None
            refill = replenish_at(response.headers)
            if response.headers.get(COUNT_HEADER, "").strip() == "0" and refill:
                self._hold_until = refill + MARGIN
            status = response.status_code
            if status not in RETRY_STATUS:
                return response
            if status == 429:  # never sooner than the server says, not even by the next call after this one gives up
                self.stats["throttled"] += 1
                asked = _retry_after(response, self.clock) or 0.0
                until_refill = refill + MARGIN - self.clock() if refill else 0.0
                self._hold_until = self.clock() + max(asked, until_refill)
            if attempt == self.attempts:
                raise WalmartError(f"{what}: HTTP {status} on every one of {attempt} attempts", status=status)
            self.stats["retried"] += 1
            wait = self._delay(attempt)
            self._wait(max(wait, self._hold_until - self.clock()) if status == 429 else wait)
        raise WalmartError(f"{what}: no attempt was made (attempts must be at least 1)")

    # ---- calls -------------------------------------------------------------------------------------------------------

    def token(self) -> str:
        if self._token and self.clock() < self._token_expires - TOKEN_MARGIN:
            return self._token
        response = self._send(
            "token_requests", "token", "POST", "/v3/token",
            lambda: {**self._headers(), "Authorization": f"Basic {self._basic}"},
            data={"grant_type": "client_credentials"},
        )
        if response.status_code != 200:
            raise WalmartError(f"token: HTTP {response.status_code}: the credentials were refused", status=response.status_code)
        try:
            body = response.json()
            self._token, lifetime = str(body["access_token"]), float(body["expires_in"])
        except (ValueError, KeyError, TypeError):
            raise WalmartError("token: the answer was not the expected JSON") from None
        self._token_expires = self.clock() + lifetime
        return self._token

    def get(self, counter: str, what: str, path: str, params, extra: dict[str, str] | None = None) -> requests.Response:
        """An authorised GET that answered 200. A 401 gets one new token; anything else but 200 raises."""
        for refreshed in (False, True):
            token = self.token()
            response = self._send(
                counter, what, "GET", path,
                lambda: {**self._headers(), "WM_SEC.ACCESS_TOKEN": token, **(extra or {})}, params=params,
            )
            if response.status_code == 401 and not refreshed:  # revoked or expired early: one new token, then give up
                self._token = ""
                continue
            break
        if response.status_code != 200:
            raise WalmartError(f"{what}: HTTP {response.status_code}", status=response.status_code)
        return response

    def search(self, **params: str) -> list[dict]:
        """Items for `upc=`, `gtin=` or `query=`. An empty list when the catalog has none."""
        response = self.get("search_requests", "item search", "/v3/items/walmart/search", params)
        try:
            body = response.json()
            items = body.get("items", [])
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError
        except (ValueError, AttributeError):
            raise WalmartError("item search: the answer was not the expected JSON") from None
        return items
