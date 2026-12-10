"""Hosted global-law MCP over Streamable HTTP (JSON-RPC 2.0, stateless).

Verified live 2026-12-10:
  POST https://global-law.lexifina.com/mcp
  Content-Type: application/json   Accept: application/json, text/event-stream
  a tools/call works with no initialize (the server keeps no session)
  answers are application/json with result.structuredContent + result.content[0].text
Limits: 60 calls/min and 10,000/day per IP, one call at a time; answers within 95 s.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

import httpx

from .. import config, db
from ..ratelimit import Bucket, Limits
from .base import LawHistoryError

BUCKET = "global-law-mcp"


def _key(tool: str, args: dict) -> str:
    blob = json.dumps({"tool": tool, "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


class McpHttpLaw:
    name = "mcp-http"

    def __init__(self, settings: dict | None = None, *, refresh: bool = False,
                 max_wait: float = 300.0, verbose: bool = True):
        s = (settings or config.load_settings())["law"]
        self.url = s.get("mcp_url", "https://global-law.lexifina.com/mcp")
        self.timeout = s.get("timeout_s", 120)
        self.max_wait = max_wait
        self.refresh = refresh
        self.verbose = verbose
        self._conn = db.connect()
        db.init_db(self._conn)
        self.bucket = Bucket(
            BUCKET,
            Limits(per_min=s.get("max_calls_per_min", 60), per_day=s.get("max_calls_per_day", 10000)),
            conn=self._conn,
        )
        self._client = httpx.Client(timeout=self.timeout, headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "lexifina-leads/0.1 (research; polite)",
        })
        self.calls_made = 0
        self.calls_cached = 0

    # ------------------------------------------------------------------ core
    def call(self, tool: str, **arguments: Any) -> dict:
        k = _key(tool, arguments)
        if not self.refresh:
            row = self._conn.execute(
                "SELECT response, status FROM law_cache WHERE k=?", (k,)).fetchone()
            if row and row["status"] == "ok":
                self.calls_cached += 1
                payload = json.loads(row["response"])
                payload["cached"] = True
                return payload

        if not self.bucket.acquire(max_wait=self.max_wait):
            raise LawHistoryError(
                f"rate limit: no global-law call possible within {self.max_wait}s "
                f"({self.bucket.snapshot()})")

        body = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 2_000_000_000,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        t0 = time.time()
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                r = self._client.post(self.url, json=body)
            except httpx.HTTPError as exc:
                last_exc = exc
                time.sleep(2 ** attempt)
                continue

            if r.status_code in (429, 503):
                ra = r.headers.get("Retry-After")
                wait = float(ra) if ra and ra.strip().replace(".", "", 1).isdigit() else 30.0
                self.bucket.penalize(wait)
                if self.verbose:
                    print(f"    global-law {r.status_code}; waiting {wait:.0f}s")
                time.sleep(min(wait, 90))
                last_exc = LawHistoryError(f"HTTP {r.status_code}")
                continue
            if r.status_code >= 400:
                self._store(k, tool, arguments, None, f"http_{r.status_code}", r.status_code, t0)
                raise LawHistoryError(f"global-law HTTP {r.status_code}: {r.text[:300]}")

            data = r.json()
            if "error" in data:
                self._store(k, tool, arguments, None, "rpc_error", r.status_code, t0)
                raise LawHistoryError(f"global-law JSON-RPC error: {data['error']}")

            result = data.get("result", {})
            payload = {
                "structured": result.get("structuredContent", {}) or {},
                "text": (result.get("content") or [{}])[0].get("text", ""),
                "is_error": bool(result.get("isError")),
                "cached": False,
            }
            self.calls_made += 1
            self._store(k, tool, arguments, payload, "ok" if not payload["is_error"] else "tool_error",
                        r.status_code, t0)
            return payload

        self._store(k, tool, arguments, None, "network_error", None, t0)
        raise LawHistoryError(f"global-law unreachable after retries: {last_exc}")

    def _store(self, k, tool, args, payload, status, http_status, t0) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO law_cache(k, tool, args, response, status, http_status, "
            "elapsed_ms, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                k, tool, json.dumps(args, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False) if payload else None,
                status, http_status, int((time.time() - t0) * 1000),
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            ),
        )

    # -------------------------------------------------------------- helpers
    def list_jurisdictions(self, jurisdiction: str | None = None) -> dict:
        args = {"jurisdiction": jurisdiction} if jurisdiction else {}
        return self.call("list_jurisdictions", **args)

    def find_provision(self, query: str, jurisdiction: str = "united-states") -> dict:
        return self.call("find_provision", query=query, jurisdiction=jurisdiction, max_results=5)

    def phrase_history(self, query: str, jurisdiction: str = "united-states",
                       max_results: int = 25) -> dict:
        return self.call("phrase_history", query=query, jurisdiction=jurisdiction,
                         max_results=max_results)

    def provision_history(self, path: str) -> dict:
        return self.call("provision_history", path=path)

    def read_law(self, path: str, date: str | None = None, include_text: bool = True) -> dict:
        args: dict[str, Any] = {"path": path, "include_text": include_text}
        if date:
            args["date"] = date
        return self.call("read_law", **args)

    def tools(self) -> list[dict]:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        last: Exception | None = None
        for attempt in range(4):
            try:
                r = self._client.post(self.url, json=body)
                r.raise_for_status()
                return r.json()["result"]["tools"]
            except (httpx.HTTPError, KeyError) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise LawHistoryError(f"tools/list failed after retries: {last}")

    def stats(self) -> dict:
        return {"backend": self.name, "calls_made": self.calls_made,
                "calls_cached": self.calls_cached, **self.bucket.snapshot()}

    def close(self) -> None:
        self._client.close()
        self._conn.close()
