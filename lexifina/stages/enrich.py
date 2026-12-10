"""Stage 2 — enrich: date each fault's words through global-law history.

Rules (never guess). `history_status` is one of:
  dated              the words entered THIS provision on `introduced_date`, by a change
                     the record credits to a law (change `kind == "law"`). Only this status
                     may be used to exclude cases decided earlier.
  dated_edition      the words first show up in a Code *edition* (kind "baseline" or
                     "printing"), e.g. the 2012 edition of the US Code. That upper-bounds the
                     date but does not date it, so `introduced_date` stays NULL and the
                     upper bound is kept in `detail` only.
  present_at_start   the words are in this provision's first recorded text, so they
                     entered the law before the record begins — date unknown
  phrase_elsewhere   the words changed only in some other provision; that says nothing
                     about when they entered this one — date unknown
  no_words           the fault records no `words` to search for
  unsupported_corpus global-law holds no corpus for this provision (pl, fr, pres, scotus, const)
  not_found          find_provision returned no path for the citation
  error              a call or HTTP request failed; safe to re-run later

A path mismatch is the trap this guards: `phrase_history` searches the whole
jurisdiction, so without a path check a common phrase gets dated from whichever
provision used it first.
"""
from __future__ import annotations

import json
import time

from .. import config, db
from ..corpus import law_path, parse_provision
from ..filters import FilterSpec, build_fault_where, select_sql
from ..lawhistory import get_law
from ..lawhistory.base import LawHistoryError

# corpora global-law actually serves for US federal law (verified 2026-12-10)
SERVED = {"usc", "cfr"}


def _pick_path(structured: dict) -> str | None:
    results = structured.get("results") or []
    for r in results:
        p = r.get("path")
        if p and p.startswith("united-states/federal/"):
            return p
    return results[0].get("path") if results else None


def same_provision(change_path: str | None, provision_path: str | None) -> bool:
    """A change belongs to the fault's provision only if the file is the same file."""
    if not change_path or not provision_path:
        return False
    return change_path.strip().lower() == provision_path.strip().lower()


def candidate_dates(structured: dict, provision_path: str | None) -> dict:
    """Split a phrase_history answer into own additions / at-start / elsewhere."""
    changes = structured.get("changes") or []
    own = [c for c in changes if same_provision(c.get("path"), provision_path)]
    added = sorted(
        [c for c in own if c.get("effect") == "added" and c.get("in_force")],
        key=lambda c: c["in_force"],
    )
    return {
        "n_changes": len(changes),
        "own": own,
        "added": added,
        "at_start": [c for c in own if c.get("effect") == "present_at_start"],
        "elsewhere": [c for c in changes if not same_provision(c.get("path"), provision_path)],
        "effects": [c.get("effect") for c in changes][:10],
    }


def confirm_by_law(law, provision_path: str, date: str) -> dict | None:
    """What provision_history records on that exact day for that provision.

    phrase_history reports no `kind`, so an edition or an uncredited publisher text
    is indistinguishable from a law until this check is made.
    """
    try:
        ph = law.call("provision_history", path=provision_path)
    except LawHistoryError:
        return None
    for c in ph.get("structured", {}).get("changes") or []:
        if c.get("in_force") == date:
            kind = c.get("kind")
            return {"kind": kind, "law": c.get("law"), "commit": c.get("commit"),
                    "is_law": kind == "law"}
    return None


def interpret(law, structured: dict, provision_path: str | None) -> tuple[str | None, str, dict]:
    """Interpret a phrase_history answer into (date, status, detail), confirming with history."""
    cand = candidate_dates(structured, provision_path)
    detail: dict = {
        "n_changes": cand["n_changes"],
        "n_own_changes": len(cand["own"]),
        "effects": cand["effects"],
        "paths": sorted({c.get("path") for c in structured.get("changes") or []
                         if c.get("path")})[:5],
        "provision_path": provision_path,
    }
    if cand["n_changes"] == 0:
        detail["note"] = "phrase_history found no change holding these words anywhere"
        return None, "words_not_found", detail

    if cand["at_start"]:
        detail["note"] = "words are in this provision's first recorded text"
        return None, "present_at_start", detail

    for c in cand["added"]:
        check = confirm_by_law(law, provision_path, c["in_force"])
        detail["confirmation"] = check
        if check and check.get("is_law"):
            detail.update({"effect": "added", "kind": "law", "law": check.get("law"),
                           "commit": check.get("commit")})
            return c["in_force"], "dated", detail
        if check:
            detail.update({"effect": "added", "kind": check.get("kind"),
                           "upper_bound": c["in_force"], "law": check.get("law"),
                           "note": "the change on this day is not credited to a law "
                                   "(a Code edition or uncredited publisher text), so the "
                                   "date is an upper bound only"})
            return None, "dated_edition", detail
        # nothing recorded on that day: try the next candidate

    if cand["added"]:
        first = cand["added"][0]
        detail.update({"effect": "added", "upper_bound": first["in_force"],
                       "note": "candidate change did not confirm against provision_history; "
                               "treated as an upper bound only"})
        return None, "dated_edition", detail

    if not cand["own"]:
        detail["note"] = "words changed only in other provisions; this provision undated"
        return None, "phrase_elsewhere", detail

    # changes exist in this provision but never as an addition (e.g. only removals)
    detail["note"] = "no addition recorded in this provision"
    return None, "phrase_elsewhere", detail


def run(spec: str | None = None, *, limit: int = 200, refresh: bool = False,
        order: str = "f.id", verbose: bool = True) -> dict:
    settings = config.load_settings()
    corpus_map = settings["corpus_map"]
    where, params = build_fault_where(FilterSpec.parse(spec))
    conn = db.connect()
    db.init_db(conn)
    rows = conn.execute(select_sql(where, order=order, limit=limit), params).fetchall()
    if not rows:
        conn.close()
        return {"selected": 0}

    law = get_law(refresh=refresh, verbose=verbose)
    stats: dict = {"selected": len(rows), "dated": 0, "dated_edition": 0,
                   "present_at_start": 0, "phrase_elsewhere": 0, "words_not_found": 0,
                   "no_words": 0, "unsupported_corpus": 0, "not_found": 0, "error": 0}
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    for i, row in enumerate(rows, 1):
        fault = dict(row)
        prov = parse_provision(fault["provision_id"], corpus_map)
        detail: dict = {"corpus": prov.corpus, "title": prov.title,
                        "section": prov.section, "subs": list(prov.subsections)}
        path = None
        date = None

        if prov.corpus not in SERVED:
            status = "unsupported_corpus"
        elif not (fault.get("words") or "").strip():
            status = "no_words"
        else:
            try:
                path = law_path(prov)
                if path:
                    detail["path_source"] = "derived"
                else:
                    fp = law.find_provision(fault["citation"] or fault["provision_id"])
                    path = _pick_path(fp.get("structured", {}))
                    detail["path_source"] = "find_provision"
                    detail["find_text"] = (fp.get("text") or "")[:200]
                if not path:
                    status = "not_found"
                else:
                    ph = law.phrase_history(fault["words"], max_results=25)
                    date, status, ph_detail = interpret(law, ph.get("structured", {}), path)
                    detail["phrase_history"] = ph_detail
                    detail["phrase_text"] = (ph.get("text") or "")[:400]
            except LawHistoryError as exc:
                status = "error"
                detail["error"] = str(exc)[:300]

        conn.execute(
            "INSERT OR REPLACE INTO fault_history"
            "(fault_id, provision_path, introduced_date, history_status, method, detail, looked_up_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (fault["id"], path, date, status, f"global-law:{law.name}",
             json.dumps(detail, ensure_ascii=False), now),
        )
        stats[status] = stats.get(status, 0) + 1
        if verbose and i % 25 == 0:
            print(f"  {i}/{len(rows)} enriched  {json.dumps({k: v for k, v in stats.items() if k not in ('selected',)})}")

    st = law.stats()
    stats["calls"] = st.get("calls_made", 0)
    stats["cached"] = st.get("calls_cached", 0)
    law.close()
    conn.close()
    return stats
