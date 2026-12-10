"""Quote verification: only verbatim (or ellipsis-joined) quotes may be used."""
from __future__ import annotations

from lexifina.verify import normalize, verify_quote, verify_quotes

OPINION = (
    "The court held that the statute's phrase “in any” is, as the government concedes, "
    "a typographical error for “if any.”  We therefore construe the provision as written.\n"
    "Nothing in the legislative history suggests a different reading."
)


def test_verbatim_quote_passes():
    r = verify_quote(OPINION, "a typographical error for")
    assert r["status"] == "verbatim"
    assert r["span"][1] > r["span"][0]


def test_whitespace_and_curly_quotes_are_folded():
    r = verify_quote(OPINION, "the statute's phrase \"in any\" is")
    assert r["status"] == "verbatim"


def test_newline_between_words_still_matches():
    r = verify_quote(OPINION, "as written. Nothing in the legislative history")
    assert r["status"] == "verbatim"


def test_invented_quote_is_rejected():
    r = verify_quote(OPINION, "the court found the statute unconstitutional")
    assert r["status"] == "not_found"


def test_ellipsis_quote_needs_every_segment_present_in_order():
    good = verify_quote(OPINION, "a typographical error for … We therefore construe")
    assert good["status"] == "segments" and good["segments"] == 2
    bad = verify_quote(OPINION, "We therefore construe … a typographical error")  # wrong order
    assert bad["status"] == "not_found"


def test_too_short_quote_is_not_evidence():
    assert verify_quote(OPINION, "the court")["status"] == "too_short"


def test_verify_quotes_counts_and_dedupes():
    quotes = ["a typographical error for", "a typographical error for",
              "the court found the statute unconstitutional",
              "Nothing in the legislative history"]
    results, n = verify_quotes(OPINION, quotes)
    assert n == 2                     # the verbatim one and the second verbatim one
    assert len(results) == 3          # duplicate dropped
    assert sum(1 for r in results if r["status"] == "not_found") == 1


def test_normalize_collapses_space():
    assert normalize("a   b\n\tc") == "a b c"
