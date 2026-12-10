"""Cost accounting. The `usage` table is the single source of truth for spending.

Rates come from config/prices.json, whose `as_of` date is shown in the UI, taken from
https://www.anthropic.com/pricing (verified 2026-12-10). Batch = 50% of the standard
rate. Long-context rates (Haiku 5.5 over 100K prompt tokens) are applied when the
model defines them and the prompt crosses the threshold.
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import config, db

CHARS_PER_TOKEN = 4.0  # rough, for estimates only


def prices() -> dict:
    return config.load_prices()


def is_peak(at: float | None = None) -> bool:
    """Whether a vendor's peak rates apply at this moment (UTC, Mon-Fri, by window)."""
    import time as _t

    p = prices()
    windows = p.get("peak_windows_utc") or []
    if not windows:
        return False
    at = _t.time() if at is None else at
    tm = _t.gmtime(at)
    if p.get("peak_weekdays_only", True) and tm.tm_wday >= 5:
        return False
    hhmm = tm.tm_hour * 60 + tm.tm_min
    for start, end in windows:
        sh, sm = (int(x) for x in start.split(":"))
        eh, em = (int(x) for x in end.split(":"))
        if sh * 60 + sm <= hhmm < eh * 60 + em:
            return True
    return False


def model_price(model: str, *, batch: bool = False, input_tokens: int = 0,
                at: float | None = None) -> dict:
    """USD per million tokens for a model, batch- and long-context-aware.

    Vendors with an `off_peak` block use it outside peak hours (DeepSeek halves rates).
    """
    p = prices()
    m = p["models"].get(model)
    if not m:
        raise KeyError(f"no price for model {model!r}; add it to config/prices.json")
    if m.get("off_peak") and not is_peak(at):
        rate = {k: m["off_peak"].get(k, m[k]) for k in
                ("input", "output", "cache_read", "cache_write")}
    else:
        rate = {k: m[k] for k in ("input", "output", "cache_read", "cache_write")}
    lc = m.get("long_context")
    if lc and input_tokens > lc.get("threshold_tokens", 10**9):
        rate = {k: lc[k] for k in ("input", "output", "cache_read", "cache_write")}
    if batch and m.get("vendor", "anthropic") == "anthropic":
        rate = {k: v * p.get("batch_discount", 0.5) for k, v in rate.items()}
    return rate


def cost_of(usage: dict[str, int], model: str, *, batch: bool = False,
            at: float | None = None) -> float:
    """Dollar cost of one response's token usage."""
    rate = model_price(model, batch=batch, input_tokens=usage.get("input_tokens", 0), at=at)
    total = 0.0
    for field, rate_key in (("input_tokens", "input"), ("output_tokens", "output"),
                            ("cache_read_input_tokens", "cache_read"),
                            ("cache_creation_input_tokens", "cache_write")):
        total += usage.get(field, 0) / 1_000_000 * rate[rate_key]
    return round(total, 6)


def normalise_usage(u: Any) -> dict[str, int]:
    """Accept an SDK Usage object or a dict, from Messages or Batches."""
    def g(name: str) -> int:
        if isinstance(u, dict):
            v = u.get(name)
        else:
            v = getattr(u, name, None)
        return int(v or 0)

    return {
        "input_tokens": g("input_tokens"),
        "output_tokens": g("output_tokens"),
        "cache_read_input_tokens": g("cache_read_input_tokens"),
        "cache_creation_input_tokens": g("cache_creation_input_tokens"),
    }


def record(stage: str, model: str, usage: Any, *, batch: bool = False,
           request_id: str | None = None, run_id: str | None = None,
           meta: dict | None = None, conn=None) -> tuple[int, float]:
    """Write one usage row and return (row id, usd)."""
    u = normalise_usage(usage)
    c = cost_of(u, model, batch=batch)
    own = conn is None
    conn = conn or db.connect()
    if own:
        db.init_db(conn)
    cur = conn.execute(
        """INSERT INTO usage(ts, stage, model, input_tokens, output_tokens,
                             cache_read_tokens, cache_write_tokens, batch, cost_usd,
                             request_id, run_id, meta)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), stage, model,
         u["input_tokens"], u["output_tokens"], u["cache_read_input_tokens"],
         u["cache_creation_input_tokens"], int(batch), c, request_id, run_id,
         json.dumps(meta, ensure_ascii=False) if meta else None),
    )
    if own:
        conn.close()
    return cur.lastrowid, c


def totals(conn=None, *, session_start: str | None = None) -> dict:
    """All-time and per-model/per-stage totals for the cost panel."""
    own = conn is None
    conn = conn or db.connect()
    if own:
        db.init_db(conn)
    q = """
      SELECT stage, model,
             COUNT(*) n,
             SUM(input_tokens) tin, SUM(output_tokens) tout,
             SUM(cache_read_tokens) tcr, SUM(cache_write_tokens) tcw,
             SUM(cost_usd) usd
      FROM usage {where} GROUP BY stage, model ORDER BY usd DESC
    """
    where, params = ("WHERE ts >= ?", [session_start]) if session_start else ("", [])
    rows = [dict(r) for r in conn.execute(q.format(where=where), params)]
    allrows = [dict(r) for r in conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd, COALESCE(SUM(input_tokens),0) tin,"
        " COALESCE(SUM(output_tokens),0) tout FROM usage")]
    session = None
    if session_start:
        session = dict(conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd FROM usage WHERE ts >= ?",
            (session_start,)).fetchone())
    if own:
        conn.close()
    return {"by_stage_model": rows, "all_time": allrows[0], "session": session,
            "prices_as_of": prices().get("as_of")}


def estimate(model: str, n_calls: int, input_chars: int, output_tokens: int,
             *, batch: bool = False) -> dict:
    """Estimate before an expensive run: tokens, dollars, and the soft-warning flag."""
    tin_per_call = int(input_chars / CHARS_PER_TOKEN)
    rate = model_price(model, batch=batch, input_tokens=tin_per_call)
    usd = ((tin_per_call * n_calls) / 1_000_000 * rate["input"]
           + (output_tokens * n_calls) / 1_000_000 * rate["output"])
    soft = config.load_settings()["cost"]["soft_warning_usd"]
    return {"model": model, "calls": n_calls, "est_input_tokens": tin_per_call * n_calls,
            "est_output_tokens": output_tokens * n_calls, "est_usd": round(usd, 4),
            "batch": batch, "soft_warning": usd > soft, "soft_warning_usd": soft,
            "prices_as_of": prices().get("as_of")}
