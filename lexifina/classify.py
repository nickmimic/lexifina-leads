"""Case-type guess from the CourtListener record only (never from the model)."""
from __future__ import annotations

import re

CRIMINAL = re.compile(
    r"\b(indictment|superseding indictment|convicted|conviction|guilty plea|sentenc\w*|"
    r"probation|grand jury|felony|misdemeanor|18 U\.S\.C\.|21 U\.S\.C\. §\s*84[16]|"
    r"petition for habeas corpus|habeas|prisoner|incarcerat\w*|bureau of prisons)\b",
    re.IGNORECASE,
)
ADMIN = re.compile(
    r"\b(administrative law judge|agency|department of|secretary of|board|commission|"
    r"petition for review|final agency action|APA|5 U\.S\.C\. §\s*70[0-6]|"
    r"notice and comment|rule ?making|adjudication)\b",
    re.IGNORECASE,
)

ADMIN_COURTS = ("ca", "tax", "bap", "bankr")
# court_id values CourtListener uses for agencies / Article I bodies
ADMIN_COURT_HINTS = ("agency", "board", "commission", "office", "department", "arbitration")


def guess_case_type(court: str | None, court_id: str | None, suit_nature: str | None,
                    text: str | None = None) -> tuple[str, str]:
    """(criminal|civil|administrative|unknown, short evidence string).

    Reads only fields that came from the CourtListener record.
    """
    nature = (suit_nature or "").lower()
    court_id = (court_id or "").lower()
    court = court or ""

    if "criminal" in nature or nature.startswith(("510", "530")):
        return "criminal", f"suitNature={suit_nature}"
    if any(h in court_id for h in ADMIN_COURT_HINTS) or any(
            h in court.lower() for h in ADMIN_COURT_HINTS):
        return "administrative", f"court={court}"
    if nature:
        return "civil", f"suitNature={suit_nature}"

    if not text:
        return "unknown", "no nature, court or text to judge by"

    head = text[:4000]
    crim = len(CRIMINAL.findall(head))
    adm = len(ADMIN.findall(head))
    if crim >= 3 and crim > adm:
        return "criminal", f"{crim} criminal markers in opening text"
    if adm >= 4 and adm > crim:
        return "administrative", f"{adm} administrative markers in opening text"
    if crim or adm:
        return "civil", f"weak markers (criminal={crim}, administrative={adm})"
    return "civil", "no criminal or administrative markers"
