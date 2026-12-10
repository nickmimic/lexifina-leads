"""Typed contracts for the LLM stages and for rows moving between stages."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

HowHandled = Literal["ignored", "worked_around", "resolved_by_interpretation", "decided_on_defect", "n/a"]
Materiality = Literal["none", "unlikely", "possible", "likely"]
Confidence = Literal["low", "med", "high"]


class TriageL1(BaseModel):
    """Tier 1: is the faulty subdivision actually in play in this case?"""

    model_config = ConfigDict(extra="ignore")

    applies: bool = Field(description="the faulty subdivision is applied or discussed")
    cite_matches_defect: bool = Field(
        default=False, description="the cite reaches the exact faulty subdivision")
    quotes_defect: bool = Field(
        default=False, description="the passage quotes or paraphrases the faulty words themselves")
    reason: str = Field(default="", description="one line, citing the phrase verbatim")


class TriageL2(BaseModel):
    """Tier 2: how material could the defect have been to the holding?"""

    model_config = ConfigDict(extra="ignore")

    noticed_defect: bool
    how_court_handled: HowHandled
    was_flawed_language_material_to_holding: bool
    material_reason: str = ""
    outcome: str = ""
    materiality: Materiality
    materiality_reasoning: str = ""
    evidence_quotes: list[str] = Field(default_factory=list)
    confidence: Confidence = "low"
    fault_looks_real: bool
    fault_comment: str = ""


class CaseType(BaseModel):
    value: Literal["criminal", "civil", "administrative", "unknown"] = "unknown"
    evidence: str = ""


MATERIALITY_SCORE = {"none": 0.0, "unlikely": 1.0, "possible": 2.0, "likely": 3.0}
CONFIDENCE_SCORE = {"low": 0.0, "med": 1.0, "high": 2.0}


def score_lead(l2: TriageL2, quotes_verified: int) -> float:
    """Ranking score: materiality dominates, confidence and verified quotes adjust it.

    A quote-less answer is capped, so an unverifiable analysis cannot outrank a
    verified one with the same materiality.
    """
    base = MATERIALITY_SCORE.get(l2.materiality, 0.0) * 10.0
    base += CONFIDENCE_SCORE.get(l2.confidence, 0.0) * 2.0
    if l2.noticed_defect:
        base += 3.0
    if l2.was_flawed_language_material_to_holding:
        base += 3.0
    if l2.how_court_handled == "decided_on_defect":
        base += 2.0
    base += min(quotes_verified, 3) * 0.5
    if quotes_verified == 0:
        base = min(base, 8.0)
    return round(base, 2)
