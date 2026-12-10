"""One query shape behind the report export, the Streamlit table and the detail pane."""
from __future__ import annotations

import json
import re

from .filters import FilterSpec, build_fault_where

CASE_COLUMNS = [
    "fault_id", "cluster_id", "citation", "corpus", "family", "kind", "basis", "severity",
    "words", "explanation", "screen_note", "official_url", "introduced_date", "history_status",
    "case_name", "court", "court_id", "date_filed", "case_cite", "case_url", "case_type",
    "subsection_hit", "version_verified", "materiality", "confidence", "noticed_defect",
    "how_court_handled", "material_reason", "outcome", "evidence_quotes", "quotes_verified",
    "fault_looks_real", "score", "status", "review_status", "review_note", "dataset_commit",
]

_APPELLATE = re.compile(r"^(ca\d{1,2}|cadc|cafc|scotus-?)?$|app|ctapp|appdiv|superior", re.IGNORECASE)


def court_level(court_id: str | None, court: str | None = None) -> str:
    """Coarse level from the CourtListener court id, falling back to the court's name."""
    cid = (court_id or "").lower()
    name = (court or "").lower()
    if cid == "scotus" or "supreme court of the united states" in name:
        return "supreme"
    if re.fullmatch(r"ca\d{1,2}|cadc|cafc", cid):
        return "appellate"
    if re.search(r"(app|ctapp|appdiv|appeal)", cid) or "court of appeals" in name:
        return "appellate"
    if re.search(r"(dist|dct)", cid) or "district court" in name:
        return "district"
    if re.search(r"(bankr|bap)", cid):
        return "bankruptcy"
    if re.search(r"(tax|court of federal claims|vetapp|uscfc)", cid):
        return "special"
    return "other"


def build_case_where(fault_spec: str | None, *, court_levels: list[str] | None = None,
                     case_types: list[str] | None = None,
                     date_from: str | None = None, date_to: str | None = None,
                     noticed_defect: bool | None = None,
                     materialities: list[str] | None = None,
                     confidences: list[str] | None = None,
                     version_verified: bool | None = None,
                     lead_status: list[str] | None = None,
                     review_status: list[str] | None = None,
                     showcase: bool = False) -> tuple[str, list]:
    where, params = build_fault_where(FilterSpec.parse(fault_spec))
    clauses = [where]

    if court_levels:
        clauses.append("1=1")  # level is derived in Python; SQL filter applied below

    if case_types:
        clauses.append(f"COALESCE(fc.case_type,'unknown') IN ({','.join('?'*len(case_types))})")
        params += case_types
    if date_from:
        clauses.append("c.date_filed >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("c.date_filed <= ?")
        params.append(date_to)
    if noticed_defect is not None:
        clauses.append("l.noticed_defect = ?")
        params.append(int(noticed_defect))
    if materialities:
        clauses.append(f"l.materiality IN ({','.join('?'*len(materialities))})")
        params += materialities
    if confidences:
        clauses.append(f"l.confidence IN ({','.join('?'*len(confidences))})")
        params += confidences
    if version_verified is not None:
        clauses.append("fc.version_verified = ?")
        params.append(int(version_verified))
    if lead_status:
        clauses.append(f"l.status IN ({','.join('?'*len(lead_status))})")
        params += lead_status
    if review_status:
        clauses.append(f"COALESCE(rv.status,'unreviewed') IN ({','.join('?'*len(review_status))})")
        params += review_status
    if showcase:
        # a defensible example for a public write-up: the court engaged with the words,
        # the quote is verbatim, the defect looks real, and the materiality is possible+
        clauses.append(
            "l.noticed_defect = 1 AND COALESCE(l.quotes_verified,0) >= 1"
            " AND l.materiality IN ('possible','likely') AND l.fault_looks_real = 1")
    return " AND ".join(clauses), params


def fetch_leads(conn, where: str, params: list, *, limit: int | None = None,
                court_levels: list[str] | None = None, only_leads: bool = True) -> list[dict]:
    lim = "" if limit is None else f" LIMIT {int(limit)}"
    sql = f"""
      SELECT f.id AS fault_id, fc.cluster_id, f.citation, f.corpus, f.family, f.kind,
             f.basis, f.severity, f.words, f.explanation, f.screen_note, f.official_url,
             h.introduced_date, h.history_status,
             c.case_name, c.court, c.court_id, c.date_filed, c.citation AS case_cite,
             c.absolute_url AS case_url, c.suit_nature,
             o.plain_text AS opinion_text,
             fc.case_type, fc.subsection_hit, fc.version_verified, fc.windows,
             l.materiality, l.confidence, l.noticed_defect, l.how_court_handled,
             l.material_reason, l.materiality_reason, l.outcome, l.evidence_quotes,
             l.quotes_verified, l.fault_looks_real, l.l1_reason, l.score, l.status,
             rv.status AS review_status, rv.note AS review_note, f.dataset_commit
      FROM fault_cases fc
      JOIN faults f ON f.id = fc.fault_id
      LEFT JOIN fault_history h ON h.fault_id = f.id
      JOIN cases c ON c.cluster_id = fc.cluster_id
      LEFT JOIN opinions o ON o.opinion_id = fc.opinion_id
      LEFT JOIN leads l ON l.fault_id = fc.fault_id AND l.cluster_id = fc.cluster_id
      LEFT JOIN reviews rv ON rv.fault_id = fc.fault_id AND rv.cluster_id = fc.cluster_id
      WHERE {where}
      ORDER BY COALESCE(l.score, 0) DESC, c.date_filed DESC{lim}
    """
    rows = [dict(r) for r in conn.execute(sql, params)]
    for r in rows:
        r["court_level"] = court_level(r.get("court_id"), r.get("court"))
        r["case_url"] = ("https://www.courtlistener.com" + r["case_url"]
                         if r.get("case_url") and r["case_url"].startswith("/") else r.get("case_url"))
        r["label"] = "lead for review"
        if isinstance(r.get("windows"), str):
            try:
                r["windows"] = json.loads(r["windows"])
            except json.JSONDecodeError:
                r["windows"] = []
        if isinstance(r.get("evidence_quotes"), str):
            try:
                r["evidence_quotes"] = json.loads(r["evidence_quotes"])
            except json.JSONDecodeError:
                r["evidence_quotes"] = []
    if court_levels:
        rows = [r for r in rows if r["court_level"] in court_levels]
    return rows
