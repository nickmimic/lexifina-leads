"""Stage 5 — reverse validation: do courts actually wrestle with this kind of defect?

Searches CourtListener for opinions that talk about drafting failures in a statute or
regulation ("scrivener's error", "erroneous cross-reference", ...), pulls the statute
citations those opinions discuss, and joins them to the fault table.

The output is a *hit rate*: of the opinions that discuss a statutory defect, how many
discuss a provision that Lexifina also reports a fault in. That measures overlap between
what courts fought with and what the dataset lists — not correctness of either.
"""
from __future__ import annotations

from .. import db
from ..corpus import extract_statute_citations
from ..courtlistener import CLQuotaExhausted, CourtListener

PHRASES = [
    ('scrivener', '"scrivener\'s error" statute'),
    ('scrivener_reg', '"scrivener\'s error" regulation'),
    ('typo_statute', '"typographical error" "the statute"'),
    ('cross_ref', '"erroneous cross-reference"'),
    ('drafting', '"drafting error" statute congress'),
    ('dangling', '"dangling reference" statute'),
    ('clearly_intended', '"clearly intended" "erroneous cross-reference"'),
    ('obvious_mistake', '"obvious mistake" statute congress scrivener'),
    ('wrong_reference', '"wrong section" "clearly a mistake" regulation'),
    ('misnumber', '"misnumber" statute section'),
]


def _fault_ids_for(conn, cite: dict) -> list[str]:
    """Faults whose provision_id starts with this (corpus, title, section)."""
    prefix = f"/us/{cite['corpus']}/t{cite['title']}/s{cite['section']}"
    rows = conn.execute(
        "SELECT id, citation, family, kind FROM faults WHERE provision_id LIKE ?||'%' LIMIT 20",
        (prefix,)).fetchall()
    return [dict(r) for r in rows]


def run(limit: int = 10, max_queries: int = 10, refresh: bool = False,
        verbose: bool = True) -> dict:
    """limit: results per phrase query. max_queries: how many phrases to spend calls on."""
    conn = db.connect()
    db.init_db(conn)
    cl = CourtListener(refresh=refresh, verbose=verbose)

    stats = {"queries": 0, "opinions_seen": 0, "opinions_with_statute_cite": 0,
             "opinions_matching_a_fault": 0, "faults_touched": 0, "examples": [],
             "calls": 0, "quota_stop": False}
    try:
        for name, phrase in PHRASES[:max_queries]:
            try:
                resp = cl.search(phrase, type_="o", extra={"highlight": "on"})
            except CLQuotaExhausted as exc:
                stats["quota_stop"] = True
                print(f"  quota stop: {exc}")
                break
            stats["queries"] += 1
            results = resp.get("results") or []
            for r in results[:limit]:
                stats["opinions_seen"] += 1
                # with highlight=on the snippets are fragments around the match
                snippet = ""
                for op in r.get("opinions") or []:
                    snippet += (op.get("snippet") or "") + "\n"
                cites = extract_statute_citations(snippet)
                if not cites:
                    continue
                stats["opinions_with_statute_cite"] += 1
                matched = []
                for c in cites:
                    hits = _fault_ids_for(conn, c)
                    if hits:
                        matched.extend(hits)
                if matched:
                    stats["opinions_matching_a_fault"] += 1
                    stats["faults_touched"] += len({m["id"] for m in matched})
                    if len(stats["examples"]) < 8:
                        stats["examples"].append({
                            "phrase": name,
                            "case": r.get("caseName"),
                            "court": r.get("court"),
                            "date": r.get("dateFiled"),
                            "url": "https://www.courtlistener.com" + (r.get("absolute_url") or ""),
                            "cites": [c["raw"] for c in cites][:5],
                            "matched_faults": [{"id": m["id"], "citation": m["citation"],
                                                "kind": m["kind"]} for m in matched[:4]],
                            "snippet": snippet[:400],
                        })
            if verbose:
                print(f"  {name}: {len(results)} results, "
                      f"matching={stats['opinions_matching_a_fault']}")
    finally:
        st = cl.stats()
        stats["calls"] = st["calls_made"]
        stats["cached"] = st["calls_cached"]
        seen = max(1, stats["opinions_with_statute_cite"])
        stats["hit_rate"] = round(stats["opinions_matching_a_fault"] / seen, 3)
        cl.close()
        conn.close()
    return stats
