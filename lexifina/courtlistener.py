"""CourtListener REST v4 client: throttled, cached, honest about quota.

Verified from the live docs (2026-12-10):
  search   GET /api/rest/v4/search/?q=<query>&type=o      cursor pagination via `next`
  opinion  GET /api/rest/v4/opinions/<id>/
  cluster  GET /api/rest/v4/clusters/<id>/
  usage    GET /api/rest/v4/api-usage/     (its own throttle; safe to call when exhausted)
Default authenticated limits: 5 requests/minute, 50/hour, 125/day.
Set COURT_LISTENER per-hour/per-day caps from /api-usage/ at run time rather than trusting
the default, because a membership tier raises them.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import httpx

from . import config, db
from .ratelimit import Bucket, Limits

BUCKET = "courtlistener"


class CLQuotaExhausted(RuntimeError):
    pass


class CourtListener:
    def __init__(self, settings: dict | None = None, *, refresh: bool = False,
                 max_wait: float = 120.0, verbose: bool = True, limits: Limits | None = None):
        s = (settings or config.load_settings())["courtlistener"]
        self.base = s["base"].rstrip("/")
        self.api = s["api"]
        self.timeout = s.get("timeout_s", 60)
        self.token = config.courtlistener_token()
        self.refresh = refresh
        self.verbose = verbose
        self.max_wait = max_wait
        self._conn = db.connect()
        db.init_db(self._conn)
        lim = limits or Limits(**s.get("default_limits", {}))
        self.bucket = Bucket(BUCKET, lim, conn=self._conn)
        self._client = httpx.Client(
            timeout=self.timeout,
            headers=self._headers(),
            follow_redirects=True,
        )
        self.calls_made = 0
        self.calls_cached = 0
        self.live_limits: dict | None = None

    def _headers(self) -> dict:
        h = {"User-Agent": "lexifina-leads/0.1 (statute-fault lead research; polite)"}
        if self.token:
            h["Authorization"] = f"Token {self.token}"
        return h

    # ------------------------------------------------------------------ core
    def _key(self, url: str, params: dict | None) -> str:
        blob = json.dumps({"u": url, "p": params or {}}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, path: str, params: dict | None = None, *, allow_cached_errors: bool = True) -> dict:
        url = path if path.startswith("http") else f"{self.base}{self.api}{path}"
        k = self._key(url, params)
        if not self.refresh:
            row = self._conn.execute("SELECT body, status FROM cl_cache WHERE k=?", (k,)).fetchone()
            if row and row["body"] and (
                row["status"] == "ok" or (allow_cached_errors and row["status"] == "not_found")
            ):
                self.calls_cached += 1
                data = json.loads(row["body"])
                if isinstance(data, dict):
                    data["_cached"] = True
                return data

        if not self.bucket.acquire(max_wait=self.max_wait):
            raise CLQuotaExhausted(
                f"CourtListener quota: next call needs > {self.max_wait:.0f}s "
                f"({self.bucket.snapshot()})")

        t0 = time.time()
        for attempt in range(3):
            try:
                r = self._client.get(url, params=params)
            except httpx.HTTPError:
                time.sleep(2 ** attempt)
                continue

            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = float(ra) if ra.replace(".", "", 1).isdigit() else 20.0
                self.bucket.penalize(wait)
                if self.verbose:
                    print(f"    CourtListener 429; waiting {wait:.0f}s")
                if wait > self.max_wait:
                    raise CLQuotaExhausted(f"429 with Retry-After {wait:.0f}s")
                time.sleep(wait)
                continue

            if r.status_code >= 500:
                # the provider is having a moment: back off and try again. Do NOT cache this
                # and do NOT abort the stage — a 502 once killed a whole 60-fault run.
                wait = min(30.0, 5.0 * (attempt + 1))
                self.bucket.penalize(wait)
                if self.verbose:
                    print(f"    CourtListener {r.status_code}; waiting {wait:.0f}s and retrying")
                time.sleep(wait)
                continue

            if r.status_code in (401, 403):
                # not quota: the token is wrong or missing, and retrying cannot fix it
                raise RuntimeError(
                    f"CourtListener {r.status_code}: check COURTLISTENER_TOKEN ({r.text[:200]})")

            status = "ok" if r.status_code == 200 else (
                "not_found" if r.status_code == 404 else f"http_{r.status_code}")
            body = r.text
            self._conn.execute(
                "INSERT OR REPLACE INTO cl_cache(k, url, status, http_status, body, fetched_at) "
                "VALUES (?,?,?,?,?,?)",
                (k, url, status, r.status_code, body,
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            self.calls_made += 1
            if r.status_code != 200:
                if status == "not_found":
                    return {"_status": 404}
                raise RuntimeError(f"CourtListener {r.status_code} on {url}: {body[:300]}")
            data = r.json()
            if isinstance(data, dict):
                data["_cached"] = False
                data["_latency_ms"] = int((time.time() - t0) * 1000)
            return data

        raise RuntimeError(f"CourtListener unreachable: {url}")

    # --------------------------------------------------------------- endpoints
    def search(self, q: str, *, type_: str = "o", order_by: str | None = None,
               extra: dict | None = None) -> dict:
        params: dict[str, Any] = {"q": q, "type": type_}
        if order_by:
            params["order_by"] = order_by
        if extra:
            params.update(extra)
        return self.get("/search/", params)

    def opinion(self, opinion_id: int) -> dict:
        return self.get(f"/opinions/{opinion_id}/")

    def cluster(self, cluster_id: int) -> dict:
        return self.get(f"/clusters/{cluster_id}/")

    def usage(self) -> dict:
        """Live limits from the usage endpoint (has its own, independent throttle)."""
        if not self.token:
            raise CLQuotaExhausted("COURTLISTENER_TOKEN is not set")
        r = self._client.get(f"{self.base}{self.api}/api-usage/")
        if r.status_code != 200:
            raise RuntimeError(f"api-usage {r.status_code}: {r.text[:200]}")
        self.live_limits = r.json()
        return self.live_limits

    def stats(self) -> dict:
        return {"calls_made": self.calls_made, "calls_cached": self.calls_cached,
                **self.bucket.snapshot()}

    def close(self) -> None:
        self._client.close()
        self._conn.close()
