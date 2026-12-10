"""Optional backend: a local global-law clone, spoken to over stdio.

Enable with (in .env or config/settings.json):
    LEXIFINA_LAW_BACKEND=local
    LEXIFINA_LAW_LOCAL_ROOT=/path/to/global-law

Setup (from the global-law README):
    git clone --depth 1 https://github.com/lexifina/global-law && cd global-law
    python3 tools/countries.py add "united-states"
The server is `tools/mcp_server.py`, which speaks newline-delimited JSON-RPC on
stdin/stdout and needs only git and Python 3.9+.

Same contract as the hosted backend, and the same on-disk cache, so switching
backends never re-runs a lookup that the other one already answered.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .. import config, db
from .base import LawHistoryError


def _key(tool: str, args: dict) -> str:
    blob = json.dumps({"backend": "local", "tool": tool, "args": args},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


class LocalLaw:
    name = "local-stdio"

    def __init__(self, settings: dict | None = None, *, refresh: bool = False,
                 verbose: bool = True):
        s = (settings or config.load_settings())["law"]
        root = os.environ.get("LEXIFINA_LAW_LOCAL_ROOT") or s.get("local_root")
        if not root:
            raise LawHistoryError(
                "local backend needs LEXIFINA_LAW_LOCAL_ROOT (a global-law clone)")
        self.root = Path(root)
        script = self.root / "tools" / "mcp_server.py"
        if not script.exists():
            raise LawHistoryError(f"{script} not found; is {root} a global-law clone?")
        self.script = script
        self.refresh = refresh
        self.verbose = verbose
        self._conn = db.connect()
        db.init_db(self._conn)
        self._proc: subprocess.Popen | None = None
        self._id = 0
        self.calls_made = 0
        self.calls_cached = 0

    # ---------------------------------------------------------------- process
    def _start(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [sys.executable, str(self.script)],
            cwd=str(self.root), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        self._rpc("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {},
            "clientInfo": {"name": "lexifina-leads", "version": "0.1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _send(self, msg: dict) -> None:
        assert self._proc and self._proc.stdin
        self._proc.stdin.write(json.dumps(msg) + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict, timeout: float = 130.0) -> dict:
        self._start()
        assert self._proc and self._proc.stdout
        self._id += 1
        self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._proc.stdout.readline()
            if not line:
                raise LawHistoryError("local mcp_server closed the pipe")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise LawHistoryError(f"local mcp error: {msg['error']}")
                return msg.get("result", {})
        raise LawHistoryError("local mcp_server timed out")

    # ------------------------------------------------------------------- core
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

        t0 = time.time()
        result = self._rpc("tools/call", {"name": tool, "arguments": arguments})
        payload = {
            "structured": result.get("structuredContent", {}) or {},
            "text": (result.get("content") or [{}])[0].get("text", ""),
            "is_error": bool(result.get("isError")),
            "cached": False,
        }
        self.calls_made += 1
        self._conn.execute(
            "INSERT OR REPLACE INTO law_cache(k, tool, args, response, status, http_status, "
            "elapsed_ms, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
            (k, tool, json.dumps(arguments, ensure_ascii=False),
             json.dumps(payload, ensure_ascii=False),
             "ok" if not payload["is_error"] else "tool_error", None,
             int((time.time() - t0) * 1000),
             time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        )
        return payload

    # --------------------------------------------------------------- helpers
    def list_jurisdictions(self, jurisdiction: str | None = None) -> dict:
        return self.call("list_jurisdictions", **({"jurisdiction": jurisdiction} if jurisdiction else {}))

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
        return self._rpc("tools/list", {})["tools"]

    def stats(self) -> dict:
        return {"backend": self.name, "calls_made": self.calls_made,
                "calls_cached": self.calls_cached}

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        self._conn.close()
