"""Stage 3b — hydrate: fetch full opinion text for the leads that survived tier 1.

`find-cases --snippets` finds candidates for one request per fault and stores only the
highlighted snippet. Tier 2 needs the whole opinion, so this stage fetches text **once per
opinion** (deduplicated across faults), re-confirms the subsection against the full text,
and refreshes the windows and case type from it.

One CourtListener request per opinion; budget-aware and resumable.
"""
from __future__ import annotations

import json
import time

from .. import config, db
from ..classify import guess_case_type
from ..corpus import match_fault_subsection, parse_provision, text_windows
from ..courtlistener import CLQuotaExhausted, CourtListener
from ..filters import FilterSpec, build_fault_where

PENDING_SQL = """
  SELECT fc.fault_id, fc.cluster_id, fc.opinion_id, fc.excluded_reason,
         f.provision_id, f.citation, o.char_count, c.court, c.court_id, c.suit_nature
  FROM fault_cases fc
  JOIN faults f ON f.id = fc.fault_id
  JOIN opinions o ON o.opinion_id = fc.opinion_id
  LEFT JOIN cases c ON c.cluster_id = fc.cluster_id
  LEFT JOIN leads l ON l.fault_id = fc.fault_id AND l.cluster_id = fc.cluster_id
  WHERE (o.plain_text IS NULL OR o.char_count = 0)
    AND fc.excluded_reason IS NULL
    AND ({passed})
    AND ({where})
  ORDER BY fc.opinion_id
"""


def run(spec: str | None = None, *, limit: int | None = None, budget: int | None = None,
        refresh: bool = False, only_passed: bool = False, verbose: bool = True) -> dict:
    settings = config.load_settings()
    corpus_map = settings["corpus_map"]
    fc_cfg = settings["find_cases"]
    where, params = build_fault_where(FilterSpec.parse(spec))
    conn = db.connect()
    db.init_db(conn)
    # fetch text for any candidate tier 1 has not dropped: screening needs the opinion, so
    # waiting for tier 1 to pass would deadlock (tier 1 refuses to run without text)
    passed = "l.l1_ok = 1" if only_passed else "COALESCE(l.l1_ok, 0) <> 0 OR l.l1_ok IS NULL"
    rows = [dict(r) for r in conn.execute(
        PENDING_SQL.format(where=where, passed=passed), params)]
    if not rows:
        conn.close()
        return {"pending": 0, "note": "no lead is waiting for full text"}

    opinions = sorted({r["opinion_id"] for r in rows})
    if limit:
        opinions = opinions[:limit]
    cl = CourtListener(refresh=refresh, verbose=verbose)
    stats = {"pending_opinions": len(opinions), "fetched": 0, "empty": 0,
             "still_subsection_match": 0, "dropped_on_full_text": 0,
             "calls": 0, "quota_stop": False}
    started = time.time()

    try:
        for opinion_id in opinions:
            if budget is not None and stats["calls"] >= budget:
                stats["quota_stop"] = True
                break
            try:
                data = cl.opinion(opinion_id)
            except CLQuotaExhausted as exc:
                stats["quota_stop"] = True
                if verbose:
                    print(f"  quota stop: {exc}")
                break
            if not data or data.get("_status") == 404:
                stats["empty"] += 1
                continue
            text = data.get("plain_text") or data.get("html_with_citations") or ""
            if not text:
                stats["empty"] += 1
                conn.execute("UPDATE opinions SET char_count=-1 WHERE opinion_id=?", (opinion_id,))
                continue
            conn.execute(
                "UPDATE opinions SET plain_text=?, char_count=?, kind=COALESCE(kind,?),"
                " author=COALESCE(author,?), fetched_at=? WHERE opinion_id=?",
                (text, len(text), data.get("type"), data.get("author_str"),
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), opinion_id))
            stats["fetched"] += 1

            for r in [x for x in rows if x["opinion_id"] == opinion_id]:
                prov = parse_provision(r["provision_id"], corpus_map)
                m = match_fault_subsection(text, prov)
                if not m.matched:
                    stats["dropped_on_full_text"] += 1
                    conn.execute(
                        "UPDATE fault_cases SET subsection_hit=0,"
                        " windows=?, matched_cite=NULL WHERE fault_id=? AND opinion_id=?",
                        (json.dumps([], ensure_ascii=False), r["fault_id"], opinion_id))
                    continue
                stats["still_subsection_match"] += 1
                windows = text_windows(text, m.hits, window_chars=fc_cfg["window_chars"],
                                       min_chars=fc_cfg["min_window_chars"])
                ctype, _ev = guess_case_type(r.get("court"), r.get("court_id"),
                                            r.get("suit_nature"), text)
                conn.execute(
                    "UPDATE fault_cases SET subsection_hit=1, matched_cite=?, windows=?,"
                    " case_type=? WHERE fault_id=? AND opinion_id=?",
                    (m.hits[0].cite_text, json.dumps(windows, ensure_ascii=False), ctype,
                     r["fault_id"], opinion_id))
            if verbose and stats["fetched"] % 10 == 0:
                print(f"  hydrated {stats['fetched']}/{len(opinions)} opinions")
    finally:
        st = cl.stats()
        stats["calls"] = st["calls_made"]
        stats["cached"] = st["calls_cached"]
        stats["remaining_day"] = st.get("remaining_day")
        stats["elapsed_s"] = round(time.time() - started, 1)
        cl.close()
        conn.close()
    return stats
