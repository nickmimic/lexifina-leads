"""Persisted token buckets for polite use of free services.

State lives in SQLite so that restarts, parallel CLI invocations and the Streamlit
worker all draw from the same budget. `penalize()` implements Retry-After.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass

from . import db


@dataclass
class Limits:
    per_min: int | None = None
    per_hour: int | None = None
    per_day: int | None = None


class Bucket:
    def __init__(self, name: str, limits: Limits, conn=None):
        self.name = name
        self.limits = limits
        self._conn = conn
        self._events: list[float] = []
        self._day: str | None = None
        self._day_count = 0
        self._penalty_until = 0.0
        self._load()

    # -- persistence -------------------------------------------------------
    def _conn_or(self):
        return self._conn or db.connect()

    def _load(self) -> None:
        conn = self._conn_or()
        row = conn.execute("SELECT events, day, day_count FROM buckets WHERE name=?", (self.name,)).fetchone()
        if row:
            self._events = json.loads(row["events"] or "[]")
            self._day = row["day"]
            self._day_count = row["day_count"] or 0
        if self._conn is None:
            conn.close()

    def _save(self) -> None:
        conn = self._conn_or()
        conn.execute(
            "INSERT OR REPLACE INTO buckets(name, events, day, day_count) VALUES (?,?,?,?)",
            (self.name, json.dumps(self._events[-2000:]), self._day, self._day_count),
        )
        if self._conn is None:
            conn.close()

    # -- budget ------------------------------------------------------------
    def _roll_day(self, now: float) -> None:
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        if self._day != today:
            self._day = today
            self._day_count = 0

    def remaining_day(self) -> int | None:
        if self.limits.per_day is None:
            return None
        self._roll_day(time.time())
        return max(0, self.limits.per_day - self._day_count)

    def remaining_minute(self) -> int | None:
        if self.limits.per_min is None:
            return None
        now = time.time()
        recent = [t for t in self._events if now - t < 60]
        return max(0, self.limits.per_min - len(recent))

    def wait_seconds(self, now: float | None = None) -> float:
        """How long until one more call is permitted (0 = now)."""
        now = now or time.time()
        wait = max(0.0, self._penalty_until - now)
        self._roll_day(now)
        if self.limits.per_day is not None and self._day_count >= self.limits.per_day:
            # no way to wait this out inside one day; caller decides
            return max(wait, float("inf"))
        if self.limits.per_min is not None:
            recent = sorted(t for t in self._events if now - t < 60)
            if len(recent) >= self.limits.per_min:
                wait = max(wait, 60 - (now - recent[-self.limits.per_min]) + 0.5)
        if self.limits.per_hour is not None:
            recent_h = sorted(t for t in self._events if now - t < 3600)
            if len(recent_h) >= self.limits.per_hour:
                wait = max(wait, 3600 - (now - recent_h[-self.limits.per_hour]) + 0.5)
        return wait

    def acquire(self, max_wait: float = 900.0) -> bool:
        """Block until a call may be made. False if the wait would exceed max_wait."""
        while True:
            w = self.wait_seconds()
            if w == float("inf"):
                return False
            if w <= 0:
                break
            if w > max_wait:
                return False
            time.sleep(min(w, 5.0))
        now = time.time()
        self._roll_day(now)
        self._events.append(now)
        self._events = [t for t in self._events if now - t < 3600]
        self._day_count += 1
        self._save()
        return True

    def penalize(self, seconds: float) -> None:
        self._penalty_until = max(self._penalty_until, time.time() + max(0.0, seconds))
        self._save()

    def snapshot(self) -> dict:
        return {
            "name": self.name,
            "used_day": self._day_count,
            "remaining_day": self.remaining_day(),
            "remaining_minute": self.remaining_minute(),
        }
