"""Verbatim quote checking against opinion text.

A model's evidence quote is only usable if it is really in the opinion. This checks
whitespace-normalised text, and accepts an ellipsis-joined quote only when every
segment appears in order. Anything else is unverified and must be dropped or flagged.
"""
from __future__ import annotations

import re

_WS = re.compile(r"\s+")
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-", "\u00a0": " "})
_ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…)\s*")


def normalize(text: str) -> str:
    return _WS.sub(" ", text.translate(_QUOTES)).strip()


def verify_quote(opinion_text: str, quote: str, *, min_len: int = 12) -> dict:
    """{quote, status, segments, span} with status: verbatim | segments | not_found | too_short."""
    q = normalize(quote)
    if len(q) < min_len:
        return {"quote": quote, "status": "too_short", "segments": 0, "span": None}
    hay = normalize(opinion_text)
    idx = hay.find(q)
    if idx >= 0:
        return {"quote": quote, "status": "verbatim", "segments": 1, "span": [idx, idx + len(q)]}

    parts = [p for p in _ELLIPSIS.split(q) if len(p) >= 10]
    if len(parts) > 1:
        pos = 0
        spans = []
        for p in parts:
            j = hay.find(p, pos)
            if j < 0:
                return {"quote": quote, "status": "not_found", "segments": 0, "span": None}
            spans.append([j, j + len(p)])
            pos = j + len(p)
        return {"quote": quote, "status": "segments", "segments": len(parts),
                "span": [spans[0][0], spans[-1][1]]}

    return {"quote": quote, "status": "not_found", "segments": 0, "span": None}


def verify_quotes(opinion_text: str, quotes: list[str]) -> tuple[list[dict], int]:
    """(results, number verified). Drops duplicates, keeps order."""
    seen: set[str] = set()
    out = []
    for q in quotes or []:
        key = normalize(q).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(verify_quote(opinion_text, q))
    verified = sum(1 for r in out if r["status"] in ("verbatim", "segments"))
    return out, verified
