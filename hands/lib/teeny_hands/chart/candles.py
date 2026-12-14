"""The $TINY candles: fetched from a public OHLC endpoint, kept in `chart_candles`.

Read-only public data: no key, no wallet, no trade. `CHART_API_BASE` in
secrets/teeny.env overrides the endpoint so tests can serve it from localhost.
"""
from __future__ import annotations

import json
import math
import sqlite3
import urllib.parse
import urllib.request
from typing import Any

from .. import hand

_LOCAL = ("127.0.0.1", "localhost", "::1")
_MAX_SQLITE_INT = 2**63 - 1
#: The most of an answer I read: a window is a few hundred candles, so a
#: megabyte is already far more than a real one. A bigger answer is a bad
#: answer, not a reason to read it all into memory first.
_MAX_RESPONSE_BYTES = 1024 * 1024

Row = tuple


def _validate_coin_days(coin: object, days: object) -> tuple[str, int]:
    if not isinstance(coin, str) or not coin or not all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in coin):
        raise hand.HandError("chart: bad coin")
    if not isinstance(days, int) or isinstance(days, bool) or days <= 0 or days > _MAX_SQLITE_INT:
        raise hand.HandError("chart: bad days")
    return coin, days


SCHEMA = """
CREATE TABLE IF NOT EXISTS chart_candles (
    coin       TEXT NOT NULL,
    days       INTEGER NOT NULL,
    ts         INTEGER NOT NULL,
    open       REAL NOT NULL,
    high       REAL NOT NULL,
    low        REAL NOT NULL,
    close      REAL NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (coin, days, ts)
);
"""


def _validate_url(url: str, *, label: str, allow_local_http: bool = True,
                  base: bool = False) -> urllib.parse.SplitResult:
    try:
        parts = urllib.parse.urlsplit(url)
        _ = parts.port
    except ValueError:
        raise hand.HandError(f"chart: {label} must be https") from None
    host = (parts.hostname or "").lower()
    is_local_http = allow_local_http and parts.scheme == "http" and host in _LOCAL
    if not host or (parts.scheme != "https" and not is_local_http):
        raise hand.HandError(f"chart: {label} must be https")
    # Credentials in a URL are sent to its host and read back out of any
    # error that quotes it; a base is also glued to the candle path, so a
    # query or fragment on it would swallow that path (`.../api?k=1/coins`)
    # and fetch somewhere else entirely. A redirect target may carry a
    # query (that is its own address), never credentials.
    if parts.username or parts.password or (base and (parts.query or parts.fragment)):
        raise hand.HandError(f"chart: {label} must be https")
    return parts


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, allow_local_http: bool) -> None:
        super().__init__()
        self._allow_local_http = allow_local_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        _validate_url(newurl, label="redirect target", allow_local_http=self._allow_local_http)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _api_base() -> str:
    value = (hand.setting("CHART_API_BASE") or "https://api.coingecko.com/api/v3").strip()
    _validate_url(value, label="CHART_API_BASE", allow_local_http=True, base=True)
    return value.rstrip("/")


def open_db() -> sqlite3.Connection:
    return hand.open_db(SCHEMA)


def fetch(coin: str, days: int) -> dict[str, Any]:
    """Fetch `days` of OHLC candles for `coin` and replace the stored window.

    Returns `{"coin", "days", "candles"}`. A bad answer (over a megabyte, truncated,
    not a list, an empty list, or a row that is not a five-tuple of
    numbers, has a non-positive timestamp, or has a negative price)
    raises HandError and stores nothing.
    """
    coin, days = _validate_coin_days(coin, days)
    base = _api_base()
    base_parts = urllib.parse.urlsplit(base)
    allow_local_http = base_parts.scheme == "http" and (base_parts.hostname or "").lower() in _LOCAL
    url = f"{base}/coins/{coin}/ohlc?vs_currency=usd&days={days}"
    request = urllib.request.Request(url, headers={"accept": "application/json"})
    opener = urllib.request.build_opener(_SafeRedirectHandler(allow_local_http=allow_local_http))
    try:
        with opener.open(request, timeout=30) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) > _MAX_RESPONSE_BYTES:
                raise hand.HandError("chart: answer too large from the endpoint")
            if getattr(response, "length", None):
                # The bounded read does not raise IncompleteRead the way a
                # whole read did: bytes still outstanding mean the server
                # closed before its declared Content-Length, so what
                # arrived is a truncated answer, not a window to store.
                raise hand.HandError("chart: truncated answer from the endpoint")
            payload = json.loads(body or b"[]")
    except hand.HandError:
        raise
    except Exception as exc:
        raise hand.HandError(f"chart: fetch failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(payload, list):
        raise hand.HandError(f"chart: expected a list of candles, got {type(payload).__name__}")
    if not payload:
        raise hand.HandError("chart: no candles from the endpoint")
    rows: list[tuple] = []
    seen_ts: set[int] = set()
    for row in payload:
        if (
            not isinstance(row, (list, tuple))
            or len(row) != 5
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in row)
        ):
            raise hand.HandError("chart: bad candle row from the endpoint")
        raw_ts = row[0]
        if isinstance(raw_ts, int):
            ts_int = raw_ts
        else:
            if not math.isfinite(raw_ts):
                raise hand.HandError("chart: non-finite candle from the endpoint")
            if not raw_ts.is_integer():
                raise hand.HandError("chart: fractional candle timestamp from the endpoint")
            ts_int = int(raw_ts)
        try:
            open_, high, low, close = (float(v) for v in row[1:])
        except OverflowError as exc:
            raise hand.HandError("chart: a number too large to read from the endpoint") from exc
        if not all(math.isfinite(v) for v in (open_, high, low, close)):
            raise hand.HandError("chart: non-finite candle from the endpoint")
        if ts_int <= 0:
            raise hand.HandError("chart: non-positive candle timestamp from the endpoint")
        if ts_int > _MAX_SQLITE_INT:
            raise hand.HandError("chart: candle timestamp too large to store from the endpoint")
        if min(open_, high, low, close) < 0:
            raise hand.HandError("chart: negative candle price from the endpoint")
        if not (low <= high and low <= min(open_, close) <= max(open_, close) <= high):
            raise hand.HandError("chart: bad OHLC range from the endpoint")
        if ts_int in seen_ts:
            raise hand.HandError("chart: duplicate candle timestamp from the endpoint")
        seen_ts.add(ts_int)
        rows.append((ts_int, open_, high, low, close))
    with hand.db() as conn:
        conn.executescript(SCHEMA)
        with hand.transaction(conn):
            conn.execute("DELETE FROM chart_candles WHERE coin = ? AND days = ?", (coin, int(days)))
            conn.executemany(
                "INSERT INTO chart_candles (coin, days, ts, open, high, low, close, fetched_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(coin, days, ts, o, h, l, c, hand.now()) for ts, o, h, l, c in rows],
            )
    return {"coin": coin, "days": int(days), "candles": len(rows)}


def rows(coin: str, days: int) -> list[tuple]:
    """The stored candles for `coin` over `days`, oldest first."""
    coin, days = _validate_coin_days(coin, days)
    with hand.db() as conn:
        conn.executescript(SCHEMA)
        return [
            (int(row[0]), row[1], row[2], row[3], row[4])
            for row in conn.execute(
                "SELECT ts, open, high, low, close FROM chart_candles"
                " WHERE coin = ? AND days = ? ORDER BY ts",
                (coin, int(days)),
            )
        ]
