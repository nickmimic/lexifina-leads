"""Local app: filter faults and leads, read one lead in detail, mark reviews, run stages.

Everything shown is a lead for human review. Case facts come from CourtListener rows,
never from a model.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import streamlit as st

from lexifina import config, cost, db
from lexifina.filters import FilterSpec, build_fault_where, count_sql
from lexifina.views import build_case_where, fetch_leads

st.set_page_config(page_title="Statute-fault → case-law leads", layout="wide")
ROOT = Path(__file__).resolve().parent
SETTINGS = config.load_settings()
LLM = config.llm_settings()


# --------------------------------------------------------------------- helpers
def conn():
    """Every connection is schema-initialised: a fresh clone has no database yet, and the
    sidebar cost panel must work before anything has been ingested."""
    c = db.connect()
    db.init_db(c)
    return c


def fmt_usd(x: float) -> str:
    """Sub-cent runs are normal with a cheap model; do not round them to $0.00."""
    return f"${x:.2f}" if x >= 0.01 else f"${x:.4f}"


def session_start() -> str:
    if "started" not in st.session_state:
        st.session_state.started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return st.session_state.started


def spec_from_widgets() -> str:
    parts = []
    if fam := st.session_state.get("f_family"):
        parts.append("family=" + ",".join(fam))
    if kind := st.session_state.get("f_kind"):
        parts.append("kind=" + ",".join(kind))
    if basis := st.session_state.get("f_basis"):
        parts.append("basis=" + ",".join(basis))
    if sev := st.session_state.get("f_severity"):
        parts.append("severity=" + ",".join(sev))
    if corp := st.session_state.get("f_corpus"):
        parts.append("corpus=" + ",".join(corp))
    if st.session_state.get("f_in_force"):
        parts.append("in_force=true")
    if (note := st.session_state.get("f_screen_note")) and note != "any":
        parts.append(f"has_screen_note={'true' if note == 'only' else 'false'}")
    if st.session_state.get("f_featured"):
        parts.append("featured=true")
    if hist := st.session_state.get("f_history"):
        parts.append("history_status=" + ",".join(hist))
    if q := (st.session_state.get("f_q") or "").strip():
        parts.append("q=" + q)
    return ";".join(parts)


def run_stage(args: list[str], placeholder) -> int:
    """Run one CLI stage in a child process and stream its output into the app."""
    cmd = [sys.executable, "-m", "lexifina", *args]
    placeholder.code("$ " + " ".join(cmd) + "\n", language="bash")
    lines: list[str] = []
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in proc.stdout:  # type: ignore[union-attr]
        lines.append(line.rstrip())
        placeholder.code("\n".join(lines[-400:]), language="bash")
    proc.wait()
    return proc.returncode


# ---------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("Fault → case-law leads")
    st.caption("Every row: **lead for review**. Never a legal conclusion.")

    c = conn()
    tot = cost.totals(c, session_start=session_start())
    st.subheader("API cost (live)")
    col1, col2 = st.columns(2)
    col1.metric("Session", fmt_usd((tot["session"] or {}).get("usd", 0)))
    col2.metric("All time", fmt_usd(tot["all_time"]["usd"]))
    st.caption(f"{tot['all_time']['tin']:,} in / {tot['all_time']['tout']:,} out tokens "
               f"all time · prices as of {tot['prices_as_of']}")
    if tot["by_stage_model"]:
        st.dataframe(
            pd.DataFrame([{
                "stage": r["stage"], "model": r["model"], "calls": r["n"],
                "in": r["tin"], "out": r["tout"], "cache_r": r["tcr"] or 0,
                "usd": round(r["usd"], 5),
            } for r in tot["by_stage_model"]]),
            hide_index=True, width='stretch')
    soft = SETTINGS["cost"]["soft_warning_usd"]
    if tot["all_time"]["usd"] > soft:
        st.warning(f"Past the soft-warning threshold of ${soft:.2f}.")

    st.divider()
    commit = db.get_meta(c, "dataset_commit") or "not ingested"
    st.caption(f"dataset commit `{commit[:12]}`"
               + (" · **revised over time, findings can be withdrawn**" if commit else ""))
    st.caption(f"LLM: {LLM['provider']} · tier1 `{LLM['tier1_model']}` · "
               f"tier2 `{LLM['tier2_model']}`")

    if st.button("Reload data", width='stretch'):
        st.cache_data.clear()
        st.rerun()

page = st.radio("View", ["Leads", "Pipeline", "How to read this"], horizontal=True,
                label_visibility="collapsed")

# ---------------------------------------------------------------- fault filters
@st.cache_data(ttl=30)
def distinct(col: str) -> list[str]:
    with conn() as cc:
        return [r[0] for r in cc.execute(
            f"SELECT DISTINCT {col} FROM faults WHERE {col} IS NOT NULL ORDER BY 1")]


with st.sidebar:
    st.divider()
    st.subheader("Fault filters")
    st.multiselect("Family", distinct("family"), key="f_family")
    st.multiselect("Kind", distinct("kind"), key="f_kind")
    st.multiselect("Basis", distinct("basis"), key="f_basis")
    st.multiselect("Severity", ["high", "medium", "low"], key="f_severity")
    st.multiselect("Corpus", distinct("corpus"), key="f_corpus")
    st.checkbox("In force only", value=True, key="f_in_force")
    st.radio("Screen note", ["any", "exclude", "only"], key="f_screen_note", horizontal=True)
    st.checkbox("Featured faults only", value=False, key="f_featured")
    st.multiselect("Law-history status", ["dated", "dated_edition", "present_at_start",
                                          "phrase_elsewhere", "words_not_found", "no_words",
                                          "unsupported_corpus", "not_found"],
                   key="f_history")
    st.text_input("Free text in words/explanation", key="f_q")

FAULT_SPEC = spec_from_widgets()

# ------------------------------------------------------------------------ views
if page == "How to read this":
    st.header("How to read a lead")
    st.markdown("""
**This tool does not decide that any case was wrongly decided.** It joins two public records —
Lexifina's report of defects in US statutory text, and court opinions that cite those
provisions — and ranks the pairs worth a human's attention.

| Column | Meaning |
|---|---|
| `materiality` | the model's estimate of how much the defect could have mattered to the holding: none / unlikely / possible / likely |
| `confidence` | the model's confidence in that estimate |
| `noticed_defect` | did the court itself notice a problem with the wording |
| `how_court_handled` | ignored · worked_around · resolved_by_interpretation · decided_on_defect · n/a |
| `history_status` | **dated**: the words provably entered the law on that day, so earlier cases were dropped. Anything else means the date is unknown and no case was excluded — those leads are **version unverified** |
| `basis` | `proved` (Lean kernel), `mechanical` (structural check), `reading` (found by reading — never proved) |
| `screen_note` | a recorded reason the fault itself may be doubtful |

Every evidence quote has been checked verbatim against the stored opinion text; the count
shown is how many survived. Case court, date, citation and holding come from the
CourtListener record, not from the model.
""")

elif page == "Pipeline":
    st.header("Pipeline control")
    where, params = build_fault_where(FilterSpec.parse(FAULT_SPEC))
    with conn() as cc:
        n_match = cc.execute(count_sql(where), params).fetchone()["n"]
        budget = cc.execute(
            "SELECT COALESCE(SUM(days_left),0) FROM (SELECT 1 AS days_left)").fetchone()
    st.caption(f"current fault filter matches **{n_match:,}** faults: `{FAULT_SPEC or 'all'}`")

    sample = st.number_input("Sample size for this run", 1, 5000,
                             min(200, max(1, n_match)), step=10)
    stage = st.selectbox("Stage", ["enrich", "find-cases", "triage", "report"])
    max_opinions = st.slider("Opinion texts per fault (each is one CourtListener call)",
                             1, 10, 3)

    c2 = conn()
    cl_rem = None
    try:
        row = c2.execute("SELECT day, day_count FROM buckets WHERE name='courtlistener'").fetchone()
        if row and row["day"] == time.strftime("%Y-%m-%d", time.gmtime()):
            cl_rem = max(0, SETTINGS["courtlistener"]["default_limits"]["per_day"] - row["day_count"])
    except Exception:  # noqa: BLE001, S110
        pass
    est_calls = int(sample * (1 + max_opinions))
    colA, colB, colC = st.columns(3)
    colA.metric("Est. CourtListener requests", f"{est_calls:,}")
    colB.metric("Free-tier requests left today", "?" if cl_rem is None else f"{cl_rem:,}")
    colC.metric("Est. wall clock", f"~{est_calls * 12 / 60:.0f} min")

    if stage == "triage":
        e1 = cost.estimate(LLM["tier1_model"], int(sample), int(sample) * 1400, 120)
        e2 = cost.estimate(LLM["tier2_model"], int(sample), int(sample) * 40000, 800)
        st.info(f"Estimated LLM spend: **${e1['est_usd'] + e2['est_usd']:.2f}** "
                f"(tier 1 ${e1['est_usd']:.2f} + tier 2 ${e2['est_usd']:.2f}); "
                f"prices as of {e1['prices_as_of']}. You will be asked to confirm.")
    if stage == "find-cases" and cl_rem is not None and est_calls > cl_rem:
        st.warning(f"This run needs about {est_calls:,} requests but only {cl_rem:,} are left "
                   f"today on the free tier. It will stop cleanly and resume where it left off; "
                   f"roughly {(est_calls - cl_rem) // max(1, cl_rem) + 1} more quota days needed.")

    tier = st.selectbox("Tier (triage only)", ["both", "1", "2"]) if stage == "triage" else None
    batch = st.checkbox("Use Batches API for tier 2 (50% cheaper, slower)",
                        value=False, disabled=not LLM.get("supports_batch"),
                        help=None if LLM.get("supports_batch") else
                        f"{LLM['provider']} has no Message Batches API") \
        if stage == "triage" else False
    confirm = st.checkbox("I have seen the estimate — run it")

    if st.button("Run stage", type="primary", disabled=not confirm):
        args = [stage, "--filter", FAULT_SPEC, "--limit", str(int(sample))]
        if stage == "find-cases":
            args += ["--max-opinions", str(int(max_opinions))]
        if stage == "triage":
            args += ["--tier", tier, "--yes"]
            if batch:
                args.append("--batch")
        placeholder = st.empty()
        rc = run_stage(args, placeholder)
        st.success("finished" if rc == 0 else f"exited with {rc}")
        st.cache_data.clear()

else:
    st.header("Leads")
    with st.sidebar:
        st.divider()
        st.subheader("Case / lead filters")
        levels = st.multiselect("Court level", ["supreme", "appellate", "district",
                                                "bankruptcy", "special", "other"])
        ctypes = st.multiselect("Case type", ["criminal", "civil", "administrative", "unknown"])
        d1, d2 = st.columns(2)
        dfrom = d1.date_input("Decided from", value=None)
        dto = d2.date_input("Decided to", value=None)
        mats = st.multiselect("Materiality", ["likely", "possible", "unlikely", "none"],
                              default=["likely", "possible"])
        confs = st.multiselect("Confidence", ["high", "med", "low"])
        noticed = st.selectbox("Court noticed the defect", ["any", "yes", "no"])
        showcase = st.checkbox("Showcase examples only", value=False,
                               help="court engaged with the words, quote verified verbatim, "
                                    "defect looks real, materiality possible or likely")
        vv = st.selectbox("Version verified", ["any", "verified", "unverified"])
        rev = st.multiselect("Review status", ["unreviewed", "reviewed", "interesting",
                                               "dismissed"])

    where, params = build_case_where(
        FAULT_SPEC or None, court_levels=levels or None, case_types=ctypes or None,
        date_from=str(dfrom) if dfrom else None, date_to=str(dto) if dto else None,
        noticed_defect=None if noticed == "any" else (noticed == "yes"),
        materialities=mats or None, confidences=confs or None,
        version_verified=None if vv == "any" else (vv == "verified"),
        review_status=rev or None, showcase=showcase)
    c3 = conn()
    rows = fetch_leads(c3, where, params, limit=2000,
                       court_levels=levels or None)

    if not rows:
        st.info("No leads match yet. Run `find_cases` then `triage` in the Pipeline tab.")
    else:
        st.caption(f"{len(rows):,} leads (showing up to 2000) · all ranked by materiality, "
                   f"then score · **lead for review**")
        table = pd.DataFrame([{
            "score": r["score"], "materiality": r["materiality"], "conf": r["confidence"],
            "noticed": r["noticed_defect"], "handled": r["how_court_handled"],
            "case": r["case_name"], "court": r["court"], "filed": r["date_filed"],
            "type": r["case_type"], "provision": r["citation"],
            "family/kind": f"{r['family']}/{r['kind']}", "basis": r["basis"],
            "history": r["history_status"], "verified": bool(r["version_verified"]),
            "review": r["review_status"] or "unreviewed",
            "label": r["label"],
        } for r in rows])
        ev = st.dataframe(table, hide_index=True, width='stretch', height=420,
                          on_select="rerun", selection_mode="single-row")
        sel = (ev.selection.rows if hasattr(ev, "selection") else []) or []
        if not sel:
            st.info("Select a row to read the lead in full.")
        else:
            r = rows[sel[0]]
            left, right = st.columns([3, 2])
            with left:
                st.subheader(f"{r['case_name']} — {r['court']} ({r['date_filed']})")
                st.markdown(f"**LEAD FOR REVIEW** · materiality **{r['materiality']}** · "
                            f"confidence {r['confidence']} · score {r['score']}")
                if r.get("case_cite"):
                    st.caption(f"citation: {r['case_cite']}")
                st.link_button("Opinion on CourtListener", r["case_url"] or "https://www.courtlistener.com")
                st.markdown("**The fault**")
                st.write(f"`{r['citation']}` — {r['family']}/{r['kind']} · basis **{r['basis']}**")
                if r["basis"] == "reading":
                    st.warning("This fault was found by machine reading of the text — it is not "
                               "proved. The defect itself is unconfirmed.")
                st.markdown(f"> {r['words']}")
                st.write(r["explanation"])
                if r.get("official_url"):
                    st.link_button("Official text", r["official_url"])
                if r.get("screen_note"):
                    st.warning(f"Screen note (the fault itself may be doubtful): {r['screen_note']}")
                if r["history_status"] != "dated":
                    st.warning(f"Version unverified — law-history status `{r['history_status']}`. "
                               f"No case was excluded on date grounds.")
                else:
                    st.success(f"Words entered the law on {r['introduced_date']}")
                st.markdown("**Quoted evidence (checked verbatim)**")
                for q in (r.get("evidence_quotes") or []):
                    if q.get("status") in ("verbatim", "segments"):
                        st.markdown(f"> {q['quote']}")
                for q in (r.get("evidence_quotes") or []):
                    if q.get("status") not in ("verbatim", "segments"):
                        st.caption(f"unverified quote dropped: {q['quote'][:120]}…")
                if r.get("windows"):
                    with st.expander("Text window that cites the provision"):
                        st.write(r["windows"][0].get("snippet", ""))
            with right:
                st.markdown("**Model reasoning (tier 2)**")
                st.write(f"noticed defect: **{r['noticed_defect']}** · "
                         f"handled: **{r['how_court_handled']}**")
                st.write(f"material to holding: {r.get('material_reason') or '—'}")
                st.write(f"materiality: {r.get('materiality_reason') or '—'}")
                st.write(f"outcome: {r.get('outcome') or '—'}")
                st.write(f"fault itself looks real: {r.get('fault_looks_real')}")
                st.caption(f"tier 1: {r.get('l1_reason') or '—'}")

                st.markdown("**Review**")
                status = st.selectbox("Mark as", ["reviewed", "interesting", "dismissed"],
                                      index=1, key=f"rs_{r['fault_id']}_{r['cluster_id']}")
                note = st.text_area("Note", key=f"rn_{r['fault_id']}_{r['cluster_id']}")
                if st.button("Save review", key=f"save_{r['fault_id']}_{r['cluster_id']}"):
                    c3.execute(
                        "INSERT OR REPLACE INTO reviews(fault_id, cluster_id, status, note, updated_at)"
                        " VALUES (?,?,?,?,?)",
                        (r["fault_id"], r["cluster_id"], status, note,
                         time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
                    st.success("saved")
                    st.rerun()
                st.download_button(
                    "Export this lead as JSON",
                    data=json.dumps({k: v for k, v in r.items() if k != "opinion_text"},
                                    indent=2, default=str, ensure_ascii=False),
                    file_name=f"lead-{r['fault_id']}-{r['cluster_id']}.json")

        st.divider()
        st.download_button(
            "Export the filtered table (CSV)",
            data=pd.DataFrame(rows).drop(columns=["opinion_text"], errors="ignore")
            .to_csv(index=False).encode(),
            file_name=f"leads-{time.strftime('%Y%m%d-%H%M')}.csv", mime="text/csv")
