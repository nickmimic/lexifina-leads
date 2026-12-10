"""Citation variants, provision parsing, subsection matching and citation scanning."""
from __future__ import annotations

from lexifina.corpus import (
    citation_variants,
    clean_snippet,
    extract_statute_citations,
    find_citations,
    law_path,
    match_fault_subsection,
    normalize_text,
    parse_provision,
    text_windows,
)

CMAP = {"usc": "usc", "cfr": "cfr", "pl": "statute", "fr": "guidance",
        "pres": "pres", "scotus": "scotus", "const": "const"}


def P(pid):
    return parse_provision(pid, CMAP)


# ------------------------------------------------------------------ parsing
def test_parse_usc_deep():
    p = P("/us/usc/t42/s1395y/a/1/B")
    assert (p.corpus, p.title, p.section, p.subsections) == ("usc", "42", "1395y", ("a", "1", "B"))
    assert p.subsection_chain == "(a)(1)(B)"


def test_parse_cfr():
    p = P("/us/cfr/t42/s410.79/a")
    assert (p.corpus, p.title, p.section, p.subsections) == ("cfr", "42", "410.79", ("a",))


def test_parse_other_corpora():
    assert P("/us/pl/100/203/s4009/j").corpus == "statute"
    assert P("/us/const/amdt25/s4").corpus == "const"
    assert P("/us/fr/1995/95-12992").corpus == "guidance"
    assert P("/us/pres/eo/11281").corpus == "pres"


def test_law_path_matches_live_paths():
    """Paths verified against global-law's own read_law on 2026-12-10."""
    assert law_path(P("/us/cfr/t42/s410.79/a")) == \
        "united-states/federal/cfr/title-42-part-0410/sec-0079.md"
    assert law_path(P("/us/cfr/t26/s1.1250-2/b")) == \
        "united-states/federal/cfr/title-26-part-0001/sec-1250-0002.md"
    assert law_path(P("/us/cfr/t40/s86.007-30/a")) == \
        "united-states/federal/cfr/title-40-part-0086/sec-0007-0030.md"
    assert law_path(P("/us/usc/t42/s1395y/a")) == \
        "united-states/federal/usc/title-42/1395y.md"
    assert law_path(P("/us/cfr/t2/s1132")) is None  # a part, not a section


# ----------------------------------------------------------------- variants
def test_variants_usc_cover_the_written_forms():
    vs = dict(citation_variants("42 U.S.C. 1395y(a)(1)", P("/us/usc/t42/s1395y/a/1")))
    assert vs["usc_section_sign"] == '"42 U.S.C. § 1395y"'
    assert vs["usc_plain"] == '"42 USC 1395y"'
    assert vs["usc_narrative"] == '"section 1395y of title 42"'
    # title-free, because that is the form that matched live (175 hits vs 710 for the section)
    assert vs["usc_subsection"] == '"1395y(a)(1)"'


def test_subsection_query_is_tried_first_for_precision():
    vs = citation_variants("42 U.S.C. 1395y(a)(1)", P("/us/usc/t42/s1395y/a/1"))
    assert vs[0][0] == "usc_subsection"
    # a fault with no subsections falls back to the section-level form
    vs2 = citation_variants("42 U.S.C. 1395y", P("/us/usc/t42/s1395y"))
    assert vs2[0][0] == "usc_section_sign"


def test_variants_cfr_and_dedup():
    vs = citation_variants("42 CFR 410.79(a)", P("/us/cfr/t42/s410.79/a"))
    names = [n for n, _ in vs]
    assert "cfr_plain" in names and "cfr_section_sign" in names
    phrases = [q for _, q in vs]
    assert len(phrases) == len(set(phrases)), "variants must not repeat a query"


def test_variants_are_quoted_phrases():
    for _, q in citation_variants("1 CFR 304.7(a)", P("/us/cfr/t1/s304.7/a")):
        assert q.startswith('"') and q.endswith('"')


# --------------------------------------------------------- subsection match
OPINION = (
    "The Secretary argues that 42 U.S.C. § 1395y(a)(1)(A) bars the claim. "
    "Other courts have applied 42 USC 1395y to similar facts. "
    "Section 1395y of title 42 says nothing about this. "
)


def test_match_accepts_deeper_cite_than_the_fault():
    p = P("/us/usc/t42/s1395y/a/1")  # fault lives at (a)(1)
    m = match_fault_subsection(OPINION, p)
    assert m.matched
    assert m.depth == 2


def test_wrong_title_is_not_a_hit():
    """15 U.S.C. 9032 must not be confirmed by an opinion citing 26 U.S.C.A. 9032."""
    text = "The statute, 26 U.S.C.A. § 9032(a), defines a presidential primary election."
    assert not match_fault_subsection(text, P("/us/usc/t15/s9032/a")).matched
    # the same cite under the right title still matches
    assert match_fault_subsection(text, P("/us/usc/t26/s9032/a")).matched


def test_title_read_backwards_from_a_bare_section_sign():
    hits = find_citations("See 42 U.S.C. § 1395y(a)(1), as amended.",
                          P("/us/usc/t42/s1395y/a/1"))
    assert hits and hits[0].title == "42"


def test_sibling_subsection_does_not_satisfy_the_fault():
    """A fault at (a)(1)(B) is not in play because an opinion cites (a)(1)(A)."""
    text = "See 42 U.S.C. § 1395y(a)(1)(A) for the exclusion."
    assert not match_fault_subsection(text, P("/us/usc/t42/s1395y/a/1/B")).matched
    # a shallower cite does not confirm a deeper fault either
    assert not match_fault_subsection("See § 1395y(a)(1).", P("/us/usc/t42/s1395y/a/1/B")).matched
    # the exact chain does
    assert match_fault_subsection("See § 1395y(a)(1)(B).", P("/us/usc/t42/s1395y/a/1/B")).matched
    # and a deeper cite confirms the shorter fault
    assert match_fault_subsection("See § 1395y(a)(1)(B)(ii).", P("/us/usc/t42/s1395y/a/1/B")).matched


def test_match_rejects_section_only_cite():
    p = P("/us/usc/t42/s1395y/a/1/B/ii")
    text = "See 42 U.S.C. § 1395y for the rule."
    assert not match_fault_subsection(text, p).matched


def test_match_finds_plain_and_narrative_forms():
    p = P("/us/usc/t42/s1395y")
    hits = find_citations(OPINION, p)
    kinds = " | ".join(h.cite_text for h in hits)
    assert "1395y(a)(1)(A)" in kinds          # the full code-style cite
    assert "section 1395y of title 42" in kinds.lower()  # the narrative cite


def test_normalize_folds_spacing_but_keeps_offsets_usable():
    raw = "42 U. S. C. § 1395y(a)"
    norm = normalize_text(raw)
    assert "U.S.C." in norm
    assert "§ 1395y" in norm
    assert len(norm) <= len(raw) + 2


def test_cfr_bare_section_is_matched():
    p = P("/us/cfr/t42/s410.79/a")
    text = "Under § 410.79(a), the model applies."
    assert match_fault_subsection(text, p).matched


def test_subsection_mismatch_is_not_a_hit():
    p = P("/us/cfr/t42/s410.79/c")
    text = "Under 42 C.F.R. § 410.79(a), the model applies."
    assert not match_fault_subsection(text, p).matched


# -------------------------------------------------------------- text windows
def test_windows_bracket_the_cite():
    p = P("/us/usc/t42/s1395y")
    hits = find_citations(OPINION, p)
    ws = text_windows(OPINION, hits, window_chars=120, min_chars=40)
    assert ws and all(w["start"] <= h.start <= w["end"] for w, h in zip(ws, hits))


def test_extract_citations_from_free_text():
    text = ("See 42 U.S.C. § 1395y(a)(1), 42 USC 1320a-7, and 42 C.F.R. § 410.79; "
            "also sections 1395x of title 42.")
    found = {(c["corpus"], c["title"], c["section"]) for c in extract_statute_citations(text)}
    assert ("usc", "42", "1395y") in found
    assert ("usc", "42", "1320a-7") in found
    assert ("cfr", "42", "410.79") in found
    assert ("usc", "42", "1395x") in found


def test_clean_snippet_separates_marked_text():
    raw = ("functioning of a malformed body member.” Id. § <mark>1395y(a)(1)(A</mark>); "
           "see also Medicare Benefits Policy Manual")
    plain, marked = clean_snippet(raw)
    assert "<mark>" not in plain and "malformed body member" in plain
    assert "1395y(a)(1)(A" in marked
    assert marked.startswith("1395y") and len(marked) < len(plain)


def test_clean_snippet_unescapes_entities():
    plain, _ = clean_snippet("A &amp; B <mark>§ 1983</mark>")
    assert "A & B" in plain and "§ 1983" in plain


def test_extract_citations_reads_section_sign_variants():
    found = extract_statute_citations("42 U. S. C. § 1983 and 18 U.S.C.A. § 371")
    secs = {(c["corpus"], c["section"]) for c in found}
    assert ("usc", "1983") in secs
    assert ("usc", "371") in secs
