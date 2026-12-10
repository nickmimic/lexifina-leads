"""Stage 6 — report: ranked leads as CSV and Markdown, with the caveats attached."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .. import config, cost, db
from ..views import build_case_where, fetch_leads

MAT_ORDER = {"likely": 0, "possible": 1, "unlikely": 2, "none": 3}


def run(outdir: str = "out", *, spec: str | None = None, limit: int | None = None,
        min_materiality: str = "possible", showcase: bool = False) -> dict:
    conn = db.connect()
    db.init_db(conn)
    keep = {"likely", "possible"}
    if min_materiality == "unlikely":
        keep |= {"unlikely"}
    elif min_materiality == "none":
        keep |= {"unlikely", "none"}

    where, params = build_case_where(spec or None, showcase=showcase)
    rows = fetch_leads(conn, where, params, limit=limit)
    rows = [r for r in rows if r.get("materiality") in keep or showcase]
    rows.sort(key=lambda r: (MAT_ORDER.get(r.get("materiality"), 9), -(r.get("score") or 0)))

    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    commit = db.get_meta(conn, "dataset_commit") or config.dataset_commit()

    import pandas as pd

    flat = []
    for r in rows:
        f = dict(r)
        f.pop("opinion_text", None)
        f["evidence_quotes"] = " || ".join(
            q.get("quote", "") for q in (r.get("evidence_quotes") or [])
            if q.get("status") in ("verbatim", "segments"))
        f["windows"] = " || ".join(w.get("snippet", "")[:400] for w in (r.get("windows") or [])[:1])
        flat.append(f)
    df = pd.DataFrame(flat)
    csv_path = out / f"leads-{stamp}.csv"
    df.to_csv(csv_path, index=False)

    totals = cost.totals(conn)["all_time"]
    md = [
        "# Statute-fault → case-law leads",
        "",
        ("**Every row is a lead for human legal review.** Nothing here is a finding that a "
         "case was wrongly decided, and no output is legal advice."),
        "",
        f"- generated: {time.strftime('%Y-%m-%d %H:%M')}",
        f"- dataset commit: `{commit}`",
        f"- leads exported: {len(rows)}",
        (f"- all-time Claude spend: ${totals['usd']:.2f} "
         f"(prices as of {config.load_prices()['as_of']})"),
        "",
        "## Caveats carried with the data",
        "",
        ("- `history_status != dated` means the date the faulty words entered the law is "
         "unknown, so no case was excluded on date grounds: those rows are "
         "**version unverified**."),
        ("- `basis=reading` faults were found by a reading of the text, not proved in Lean; "
         "`screen_note` marks faults a screen found doubtful."),
        "- Case facts (court, date, citation, holding) come from the CourtListener record.",
        "",
    ]
    for i, r in enumerate(rows, 1):
        quotes = [q for q in (r.get("evidence_quotes") or [])
                  if q.get("status") in ("verbatim", "segments")]
        md += [
            f"## {i}. {r.get('case_name')} — {r.get('court')} ({r.get('date_filed')})",
            "",
            (f"- **lead for review** · materiality **{r.get('materiality')}** · "
             f"confidence {r.get('confidence')} · score {r.get('score')}"),
            f"- case: {r.get('case_url')}",
            (f"- fault provision: `{r.get('citation')}` ({r.get('family')}/{r.get('kind')}, "
             f"basis {r.get('basis')}) — [official text]({r.get('official_url')})"),
            f"- words the fault rests on: “{r.get('words')}”",
            f"- what is reported wrong: {r.get('explanation')}",
            f"- law history: {r.get('history_status') or 'not looked up'}"
            + (f", words entered {r.get('introduced_date')}" if r.get("introduced_date") else ""),
            f"- was the defect material to the holding? {r.get('material_reason') or '—'}",
            f"- how the court handled it: {r.get('how_court_handled')} · outcome: {r.get('outcome') or '—'}",
        ]
        if r.get("screen_note"):
            md.append(f"- ⚠ screen note: {r['screen_note']}")
        for q in quotes[:3]:
            md.append(f"- evidence: “{q['quote']}”")
        md.append("")
    md_path = out / f"leads-{stamp}.md"
    md_path.write_text("\n".join(md), encoding="utf-8")

    (out / "leads-latest.json").write_text(
        json.dumps({"generated": stamp, "commit": commit, "count": len(rows),
                    "rows": [{k: v for k, v in r.items() if k != "opinion_text"}
                             for r in rows]}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    conn.close()
    return {"csv": str(csv_path), "markdown": str(md_path), "rows": len(rows),
            "min_materiality": min_materiality, "all_time_usd": totals["usd"]}
