"""Shared helpers for the historical study: polite, cached, unauthenticated HTTP GETs.

Every response body is cached gzip-compressed under research/cache/<namespace>/<sha1>.json.gz keyed
by the full URL, so reruns hit no network. No authentication is ever used.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = ["KXBTC15M", "KXETH15M", "KXSOL15M", "KXXRP15M"]
UA = {"User-Agent": "research-script/0.1"}

_clients: dict[str, httpx.Client] = {}
_lock = threading.Lock()
_last_call: dict[str, float] = {}


def _client(host: str) -> httpx.Client:
    with _lock:
        if host not in _clients:
            _clients[host] = httpx.Client(timeout=30.0, headers=UA, http2=False)
        return _clients[host]


def cache_path(ns: str, url: str) -> Path:
    h = hashlib.sha1(url.encode()).hexdigest()
    d = CACHE / ns
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.json.gz"


def get_json(url: str, ns: str, min_interval: float = 0.15, use_cache: bool = True,
             cache_ok=lambda d: True, max_tries: int = 8):
    """GET url -> parsed JSON, cached. Throttles per host and backs off on 429/5xx."""
    p = cache_path(ns, url)
    if use_cache and p.exists():
        with gzip.open(p, "rt") as f:
            return json.load(f)
    host = url.split("/")[2]
    c = _client(host)
    delay = 1.0
    for attempt in range(max_tries):
        with _lock:
            wait = _last_call.get(host, 0) + min_interval - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = c.get(url)
        except httpx.HTTPError as e:  # network hiccup
            time.sleep(delay)
            delay = min(delay * 2, 30)
            continue
        finally:
            with _lock:
                _last_call[host] = time.time()
        if r.status_code == 429 or r.status_code >= 500:
            ra = r.headers.get("retry-after")
            time.sleep(float(ra) if ra else delay)
            delay = min(delay * 2, 30)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} for {url}: {r.text[:300]}")
        rem = r.headers.get("x-ratelimit-remaining")
        cost = r.headers.get("x-ratelimit-cost")
        if rem is not None and cost is not None and float(rem) < 3 * float(cost):
            time.sleep(1.0)  # let the token bucket refill
        d = r.json()
        if cache_ok(d):
            tmp = p.with_suffix(f".tmp{os.getpid()}{threading.get_ident()}")
            with gzip.open(tmp, "wt") as f:
                json.dump(d, f)
            tmp.replace(p)
        return d
    raise RuntimeError(f"gave up on {url}")


def iso_to_ts(s: str) -> int:
    import calendar
    return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
