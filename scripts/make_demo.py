"""Build a small demo database so the UI can be seen without API keys or a dataset download.

It contains one REAL fault from lean-us-law — 10 U.S.C. 1465(b)(3), a dangling cross-reference
the dataset proves — joined to a SYNTHETIC case that is labelled as such everywhere it appears.
The case is fabricated on purpose: shipping a real opinion's analysis as a demo would invite
someone to mistake a demo row for a finding. Nothing here is a legal conclusion.

    python scripts/make_demo.py            # writes data/demo.sqlite
    LEXIFINA_DB=data/demo.sqlite .venv/bin/python -m streamlit run app.py
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lexifina import db

OUT = ROOT / "data" / "demo.sqlite"
COMMIT = "715f0c4dc28b577fc60adf6a6a27e456bdeb356d"

FAULT = {
    "id": "demo1465b3",
    "family": "reference",
    "kind": "danglingRef",
    "basis": "proved",
    "citation": "10 U.S.C. 1465(b)(3)",
    "provision_id": "/us/usc/t10/s1465/b/3",
    "official_url": "https://www.govinfo.gov/content/pkg/USCODE-2023-title10/html/USCODE-2023-title10-subtitleA-partII-chap73-sec1465.htm",
    "words": "section 1466(b)(2)(D) of this title",
    "target_citation": "10 U.S.C. 1466(b)(2)(D)",
    "target_id": "/us/usc/t10/s1466/b/2/D",
    "explanation": "10 U.S.C. 1466(b)(2) has no subparagraph (D).",
    "severity": None,
    "source": "lean-us-law",
    "cause": "cross-reference",
    "shape": "dangling",
    "in_force": 1,
    "featured": 1,
    "screen_note": None,
    "corpus": "usc",
    "dataset_commit": COMMIT,
}

CASE = {
    "cluster_id": 999001,
    "case_name": "EXAMPLE v. Synthetic Respondent (fabricated demo case)",
    "case_name_full": "EXAMPLE v. Synthetic Respondent (fabricated demo case)",
    "court": "U.S. Court of Appeals for the Ninth Circuit",
    "court_id": "ca9",
    "date_filed": "2019-05-02",
    "citation": "000 F.3d 000",
    "absolute_url": "/opinion/999001/example-v-synthetic-respondent/",
    "docket_number": "00-00000",
    "suit_nature": "899",
}

QUOTE = ("The parties dispute whether the cross-reference in 10 U.S.C. 1465(b)(3) "
         "reaches the subparagraph the Secretary relies on.")


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.unlink()
    conn = db.connect(str(OUT))
    db.init_db(conn)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    cols = ", ".join(FAULT)
    marks = ",".join("?" * len(FAULT))
    conn.execute(f"INSERT INTO faults ({cols}, ingested_at) VALUES ({marks}, ?)",
                 list(FAULT.values()) + [now])
    conn.execute(
        "INSERT INTO cases (cluster_id, case_name, case_name_full, court, court_id, date_filed,"
        " citation, absolute_url, docket_number, suit_nature, status, fetched_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (CASE["cluster_id"], CASE["case_name"], CASE["case_name_full"], CASE["court"],
         CASE["court_id"], CASE["date_filed"], CASE["citation"], CASE["absolute_url"],
         CASE["docket_number"], CASE["suit_nature"], "Published", now))
    conn.execute(
        "INSERT INTO opinions (opinion_id, cluster_id, plain_text, char_count, kind, fetched_at)"
        " VALUES (?,?,?,?,?,?)",
        (999001, 999001, QUOTE, len(QUOTE), "010combined", now))
    conn.execute(
        "INSERT INTO fault_cases (fault_id, cluster_id, opinion_id, subsection_hit, version_verified,"
        " matched_cite, windows, case_type) VALUES (?,?,?,?,?,?,?,?)",
        (FAULT["id"], 999001, 999001, 1, 0, "10 U.S.C. 1465(b)(3)",
         json.dumps([{"start": 0, "end": len(QUOTE), "snippet": QUOTE,
                      "cite": "10 U.S.C. 1465(b)(3)", "source": "demo"}]), "civil"))
    conn.execute(
        """INSERT INTO leads (fault_id, cluster_id, l1_ok, l1_reason, l1_model, status,
                              noticed_defect, how_court_handled, material_to_holding,
                              material_reason, outcome, materiality, materiality_reason,
                              evidence_quotes, quotes_verified, quotes_total, confidence,
                              fault_looks_real, fault_real_reason, l2_model, score,
                              created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (FAULT["id"], 999001, 1,
         "The passage quotes the provision's own cross-reference, so the subdivision is in play.",
         "demo", "tier2_low", 1, "worked_around", 0,
         "The court reads the reference as pointing to subparagraph (C) and says so.",
         "Dismissed on an unrelated procedural ground.", "possible",
         ("If the reference were read literally the provision would be unintelligible, so the "
          "court's savings reading matters, though the holding did not turn on it."),
         json.dumps([{"quote": QUOTE, "status": "verbatim"}]), 1, 1, "med",
         1, "The referenced subparagraph does not exist; the dataset proves this structurally.",
         "demo", 21.5, now, now))
    conn.commit()
    conn.close()
    print(f"wrote {OUT}")
    print("the fault is real (lean-us-law); the case is fabricated and labelled as such")
    print("run: LEXIFINA_DB=data/demo.sqlite .venv/bin/python -m streamlit run app.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
