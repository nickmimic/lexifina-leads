"""Stage 3 — find_cases: opinions that cite the fault's provision, confirmed at the
subsection, filtered by when the faulty words entered the law.

Quota discipline (CourtListener free tier: 125 requests/day):
  * one search per fault, stopping at the first variant that returns hits, with the
    subsection-level phrase tried first because it is far more precise;
  * `--snippets` mode uses the `highlight=on` snippet as the evidence window, so no
    opinion text is fetched at all at this stage (1 request per fault);
  * full text is fetched later, only for leads that survive tier 1 (`hydrate`);
  * every step is recorded so a re-run resumes instead of repeating paid calls.
"""
from __future__ import annotations

import json
import time

from .. import config, db
from ..classify import guess_case_type
from ..corpus import (
    citation_variants,
    clean_snippet,
    match_fault_subsection,
    parse_provision,
    text_windows,
)
from ..courtlistener import CLQuotaExhausted, CourtListener
from ..filters import FilterSpec, build_fault_where, select_sql

ALL_DONE = "__all__"


def _cluster_row(result: dict) -> dict:
    citations = result.get("citation") or []
    return {
        "cluster_id": result.get("cluster_id"),
        "case_name": result.get("caseName"),
        "case_name_full": result.get("caseNameFull"),
        "court": result.get("court"),
        "court_id": result.get("court_id"),
        "date_filed": result.get("dateFiled"),
        "citation": json.dumps(citations, ensure_ascii=False) if citations else None,
        "absolute_url": result.get("absolute_url"),
        "docket_number": result.get("docketNumber"),
        "status": result.get("status"),
        "suit_nature": result.get("suitNature"),
        "raw": json.dumps(result, ensure_ascii=False),
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _store_cluster(conn, result: dict) -> int | None:
    cid = result.get("cluster_id")
    if not cid:
        return None
    conn.execute(
        """INSERT INTO cases(cluster_id, case_name, case_name_full, court, court_id, date_filed,
                             citation, absolute_url, docket_number, status, suit_nature, raw, fetched_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(cluster_id) DO UPDATE SET
             case_name=excluded.case_name, case_name_full=excluded.case_name_full,
             court=excluded.court, court_id=excluded.court_id, date_filed=excluded.date_filed,
             citation=excluded.citation, absolute_url=excluded.absolute_url,
             docket_number=excluded.docket_number, status=excluded.status,
             suit_nature=excluded.suit_nature, raw=excluded.raw""",
        tuple(_cluster_row(result).values()),
    )
    return cid


def _mark_pending_opinion(conn, opinion_id: int, cluster_id: int | None, kind: str | None) -> None:
    """Remember an opinion we know about but have not fetched the text of yet."""
    conn.execute(
        "INSERT INTO opinions(opinion_id, cluster_id, kind, plain_text, char_count, fetched_at)"
        " VALUES (?,?,?,NULL,0,?) ON CONFLICT(opinion_id) DO NOTHING",
        (opinion_id, cluster_id, kind, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))


def _fetch_opinion_text(cl: CourtListener, conn, opinion_id: int) -> str | None:
    row = conn.execute("SELECT plain_text FROM opinions WHERE opinion_id=?", (opinion_id,)).fetchone()
    if row and row["plain_text"]:
        return row["plain_text"]
    data = cl.opinion(opinion_id)
    if not data or data.get("_status") == 404:
        return None
    text = data.get("plain_text") or data.get("html_with_citations") or data.get("html") or ""
    if not text:
        return None
    conn.execute(
        "INSERT OR REPLACE INTO opinions(opinion_id, cluster_id, kind, author, plain_text,"
        " char_count, fetched_at) VALUES (?,?,?,?,?,?,?)",
        (opinion_id, data.get("cluster_id"), data.get("type"), data.get("author_str"),
         text, len(text), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
    )
    return text


def _mark_done(conn, fault_id: str, hits: int, status: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO searches(fault_id, variant, query, cache_key, "
        "result_count, status, ran_at) VALUES (?,?,?,?,?,?,?)",
        (fault_id, ALL_DONE, "", None, hits, status,
         time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))


def run(spec: str | None = None, *, limit: int = 50, refresh: bool = False,
        max_variants: int = 3, max_opinions: int = 5, budget: int | None = None,
        snippets: bool = False, verbose: bool = True) -> dict:
    settings = config.load_settings()
    corpus_map = settings["corpus_map"]
    fc = settings["find_cases"]
    where, params = build_fault_where(FilterSpec.parse(spec))
    conn = db.connect()
    db.init_db(conn)
    rows = conn.execute(select_sql(where, order="f.id", limit=limit), params).fetchall()
    if not rows:
        conn.close()
        return {"selected": 0}

    cl = CourtListener(refresh=refresh, verbose=verbose)
    stats = {"selected": len(rows), "skipped_done": 0, "searched": 0, "no_results": 0,
             "candidates": 0, "opinions_fetched": 0, "subsection_hits": 0,
             "excluded_pre_introduced": 0, "version_unverified": 0, "faults_with_hits": 0,
             "mode": "snippets" if snippets else "full-text",
             "calls": 0, "quota_stop": False}
    started = time.time()

    try:
        for i, row in enumerate(rows, 1):
            fault = dict(row)
            done = conn.execute(
                "SELECT 1 FROM searches WHERE fault_id=? AND variant=?", (fault["id"], ALL_DONE)
            ).fetchone()
            if done and not refresh:
                stats["skipped_done"] += 1
                continue
            if budget is not None and stats["calls"] >= budget:
                stats["quota_stop"] = True
                if verbose:
                    print(f"  budget of {budget} CourtListener calls reached; stopping")
                break

            prov = parse_provision(fault["provision_id"], corpus_map)
            variants = citation_variants(fault["citation"] or "", prov,
                                         max_variants=max_variants)
            if not variants:
                _mark_done(conn, fault["id"], 0, "no_variants")
                continue

            results: list[dict] = []
            used_variant = None
            for name, query in variants:
                try:
                    resp = cl.search(query, type_="o",
                                     extra={"highlight": "on"} if snippets else None)
                except CLQuotaExhausted as exc:
                    stats["quota_stop"] = True
                    if verbose:
                        print(f"  CourtListener quota stop: {exc}")
                    raise StopIteration from exc
                count = resp.get("count") or 0
                conn.execute(
                    "INSERT OR REPLACE INTO searches(fault_id, variant, query, cache_key, "
                    "result_count, status, ran_at) VALUES (?,?,?,?,?,?,?)",
                    (fault["id"], name, query, None, count, "ok",
                     time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
                if count:
                    results = resp.get("results") or []
                    used_variant = name
                    break

            stats["searched"] += 1
            if not results:
                stats["no_results"] += 1
                _mark_done(conn, fault["id"], 0, "done")
                continue

            introduced = fault.get("introduced_date")
            dated = fault.get("history_status") == "dated"
            hits = 0

            for result in results[:max(1, max_opinions)]:
                cid = _store_cluster(conn, result)
                if not cid:
                    continue
                for op in (result.get("opinions") or [])[:2]:
                    opinion_id = op.get("id")
                    if not opinion_id:
                        continue
                    _mark_pending_opinion(conn, opinion_id, cid, op.get("type"))

                    if snippets:
                        plain, marked = clean_snippet(op.get("snippet") or "")
                        if not plain:
                            continue
                        m = match_fault_subsection(plain, prov)
                        chain = "".join(f"({s})" for s in prov.subsections)
                        marked_hit = bool(chain) and chain.replace(" ", "") in \
                            marked.replace(" ", "").replace("§", "")
                        if not (m.matched or marked_hit):
                            continue
                        windows = [{"start": 0, "end": len(plain), "snippet": plain,
                                    "cite": (m.hits[0].cite_text if m.hits else marked),
                                    "source": "search-snippet"}]
                        ctype, _ev = guess_case_type(result.get("court"), result.get("court_id"),
                                                     result.get("suitNature"), plain)
                    else:
                        try:
                            text = _fetch_opinion_text(cl, conn, opinion_id)
                        except CLQuotaExhausted as exc:
                            stats["quota_stop"] = True
                            raise StopIteration from exc
                        if not text:
                            continue
                        stats["opinions_fetched"] += 1
                        m = match_fault_subsection(text, prov)
                        if not m.matched:
                            continue
                        windows = text_windows(text, m.hits,
                                               window_chars=fc["window_chars"],
                                               min_chars=fc["min_window_chars"])
                        ctype, _ev = guess_case_type(result.get("court"), result.get("court_id"),
                                                     result.get("suitNature"), text)

                    stats["candidates"] += 1
                    stats["subsection_hits"] += 1

                    excluded = None
                    version_verified = 0
                    filed = result.get("dateFiled") or ""
                    if dated and introduced and filed and filed < introduced:
                        excluded = "pre_introduced"
                        stats["excluded_pre_introduced"] += 1
                    elif dated:
                        version_verified = 1
                    else:
                        stats["version_unverified"] += 1

                    conn.execute(
                        """INSERT OR REPLACE INTO fault_cases
                           (fault_id, cluster_id, opinion_id, variant, subsection_hit,
                            matched_cite, windows, case_type, excluded_reason,
                            version_verified, created_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (fault["id"], cid, opinion_id, used_variant, 1,
                         (m.hits[0].cite_text if m.hits else windows[0].get("cite")),
                         json.dumps(windows, ensure_ascii=False), ctype, excluded,
                         version_verified,
                         time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
                    hits += 1

            if hits:
                stats["faults_with_hits"] += 1
            _mark_done(conn, fault["id"], hits, "done")

            if verbose and i % 10 == 0:
                print(f"  {i}/{len(rows)}  hits={stats['subsection_hits']} "
                      f"calls={cl.calls_made} cached={cl.calls_cached}")
    except StopIteration:
        pass
    finally:
        st = cl.stats()
        stats["calls"] = st["calls_made"]
        stats["cached"] = st["calls_cached"]
        stats["remaining_day"] = st.get("remaining_day")
        stats["elapsed_s"] = round(time.time() - started, 1)
        cl.close()
        conn.close()
    return stats
