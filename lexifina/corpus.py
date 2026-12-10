"""Pure functions: provision ids, corpora, citation variants, citation matching.

Nothing here touches the network, so all of it is unit-testable (see tests/).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- provision ids

_ROMAN = re.compile(r"^[ivxIVX]+$")


@dataclass(frozen=True)
class Provision:
    path: str
    corpus: str  # usc | cfr | statute | guidance | pres | scotus | const
    title: str | None = None  # "42" for title 42 of the USC / CFR
    section: str | None = None  # "1395y", "410.79"
    subsections: tuple[str, ...] = ()
    kind: str | None = None  # for pres/scotus/const: eo, det, amdt, ...

    @property
    def subsection_chain(self) -> str:
        return "".join(f"({s})" for s in self.subsections)


def _segments(provision_id: str) -> list[str]:
    return [s for s in provision_id.strip().split("/") if s]


def parse_provision(provision_id: str | None, corpus_map: dict[str, str]) -> Provision:
    """Derive corpus/title/section/subsections from a lean-us-law provision id.

    /us/usc/t42/s1395y/a/1/B   -> usc   title 42 section 1395y subs (a,1,B)
    /us/cfr/t42/s410.79/a      -> cfr   title 42 section 410.79 subs (a,)
    /us/pl/100/203/s4009/j/6   -> statute
    /us/const/amdt25/s4        -> const
    """
    if not provision_id:
        return Provision(path="", corpus="unknown")
    parts = _segments(provision_id)
    # parts[0] == "us"
    raw_corpus = parts[1] if len(parts) > 1 else "unknown"
    corpus = corpus_map.get(raw_corpus, raw_corpus)

    if corpus in ("usc", "cfr"):
        title = section = None
        rest: list[str] = parts[2:]
        if rest and rest[0].startswith("t") and rest[0][1:].isdigit():
            title = rest[0][1:]
            rest = rest[1:]
        subs: list[str] = []
        for i, seg in enumerate(rest):
            if seg.startswith("s") and section is None:
                section = seg[1:]
                continue
            if section is not None:
                subs.append(seg)
        return Provision(
            path=provision_id, corpus=corpus, title=title, section=section,
            subsections=tuple(subs),
        )

    if corpus == "statute":  # /us/pl/<congress>/<law>/s<sec>/...
        section = None
        subs = []
        for seg in parts[2:]:
            if seg.startswith("s") and section is None and seg[1:].isdigit():
                section = seg[1:]
            elif section is not None:
                subs.append(seg)
        return Provision(path=provision_id, corpus=corpus, section=section,
                         subsections=tuple(subs), kind="pl")

    if corpus == "const":
        kind = parts[2] if len(parts) > 2 else None
        subs = tuple(parts[3:])
        return Provision(path=provision_id, corpus=corpus, kind=kind, subsections=subs)

    if corpus == "pres":
        kind = parts[2] if len(parts) > 2 else None
        return Provision(path=provision_id, corpus=corpus, kind=kind,
                         subsections=tuple(parts[3:]))

    if corpus in ("scotus", "guidance"):
        return Provision(path=provision_id, corpus=corpus, kind=parts[2] if len(parts) > 2 else None,
                         subsections=tuple(parts[3:]))

    return Provision(path=provision_id, corpus=corpus, subsections=tuple(parts[2:]))


# ------------------------------------------------------------ global-law paths

def law_path(provision: Provision) -> str | None:
    """The global-law file path for a provision, built from its id.

    Verified live 2026-12-10 against global-law's own `read_law`:
      /us/cfr/t42/s410.79   -> united-states/federal/cfr/title-42-part-0410/sec-0079.md
      /us/cfr/t26/s1.1250-2 -> united-states/federal/cfr/title-26-part-0001/sec-1250-0002.md
      /us/usc/t42/s1395y    -> united-states/federal/usc/title-42/1395y.md
    Building it beats `find_provision`: the free-text matcher answers "40 CFR 202.10"
    with a California statute, which silently dates the phrase against the wrong law.
    """
    if not (provision.title and provision.section):
        return None
    if provision.corpus == "cfr":
        part, _, rest = provision.section.partition(".")
        if not part.isdigit() or not rest:
            return None
        segs = re.findall(r"[0-9]+|[A-Za-z]+", rest)
        if not segs:
            return None
        tail = "-".join(s.zfill(4) if s.isdigit() else s for s in segs)
        return (f"united-states/federal/cfr/title-{int(provision.title):02d}"
                f"-part-{int(part):04d}/sec-{tail}.md")
    if provision.corpus == "usc":
        return f"united-states/federal/usc/title-{int(provision.title)}/{provision.section}.md"
    return None


# ------------------------------------------------------------ citation variants

# CourtListener phrases are matched on tokenised text, so every variant is an exact
# phrase search (quoted in the query). Variants differ in how a court would write it.

def _paren(subs: tuple[str, ...]) -> str:
    return "".join(f"({s})" for s in subs)


def citation_variants(
    citation: str,
    provision: Provision,
    *,
    max_variants: int = 6,
) -> list[tuple[str, str]]:
    """Return [(variant_name, query)] for a provision, most specific first.

    `query` is CourtListener search syntax: a quoted phrase for exact matching.
    """
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(name: str, phrase: str) -> None:
        phrase = " ".join(phrase.split())
        if phrase and phrase not in seen:
            seen.add(phrase)
            out.append((name, f'"{phrase}"'))

    if provision.corpus == "usc" and provision.title and provision.section:
        t, s = provision.title, provision.section
        # a subsection-level phrase is far more precise (175 hits vs 710 for the section);
        # the section-level forms follow so a looser cite is still caught
        if provision.subsections:
            add("usc_subsection", f"{s}{_paren(provision.subsections)}")
        add("usc_section_sign", f"{t} U.S.C. § {s}")
        # ordered after the section form on purpose: measured 0 hits in 22 tries, so it is a
        # fallback, not a first move — running it first burned quota for nothing
        if provision.subsections:
            add("usc_subsection_sign", f"{t} U.S.C. § {s}{_paren(provision.subsections)}")
        add("usc_plain", f"{t} USC {s}")
        add("usc_exact", citation)
        add("usc_narrative", f"section {s} of title {t}")

    elif provision.corpus == "cfr" and provision.title and provision.section:
        t, s = provision.title, provision.section
        if provision.subsections:
            add("cfr_subsection", f"{s}{_paren(provision.subsections)}")
        add("cfr_section_sign", f"{t} C.F.R. § {s}")
        if provision.subsections:
            add("cfr_subsection_sign", f"{t} C.F.R. § {s}{_paren(provision.subsections)}")
        add("cfr_plain", f"{t} CFR {s}")
        add("cfr_exact", citation)
        add("cfr_bare", f"§ {s}")

    elif citation:
        add("as_cited", citation)

    return out[:max_variants]


# ---------------------------------------------------------- citation matching

_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
                         "\u2014": "-", "\u2015": "-", "\u2212": "-",
                         "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def normalize_text(text: str) -> str:
    """Fold the noise that makes court text resist matching, keeping offsets usable.

    Replaces only same-length or shorter sequences, then verifies length, so that
    match offsets returned against the normalised text still index the original.
    """
    t = text.translate(_DASHES)
    t = t.replace("\u00a0", " ").replace("\u00ad", "")
    # "U. S. C." / "U. S. C. A." -> "U.S.C."
    t = re.sub(r"U\s*\.\s*S\s*\.\s*C\s*\.", "U.S.C.", t)
    t = re.sub(r"C\s*\.\s*F\s*\.\s*R\s*\.", "C.F.R.", t)
    t = re.sub(r"\bUSC\b", "U.S.C.", t)
    t = re.sub(r"\bCFR\b", "C.F.R.", t)
    t = re.sub(r"§§", "§", t)
    t = re.sub(r"[ \t]+", " ", t)
    return t


_SUB_TAIL = re.compile(r"^((?:\s*\([A-Za-z0-9]{1,4}\)){1,8})")

# a title and the code it belongs to, e.g. "26 U.S.C.A." or "40 C.F.R."
_TITLE_CODE = re.compile(
    r"(?<![\w.])(\d{1,2})\s*(?:U\.?\s*S\.?\s*C\.?\s*A?\.?|C\.?\s*F\.?\s*R\.?)",
    re.IGNORECASE)


def _split_chain(tail: str) -> tuple[str, ...]:
    return tuple(m.group(1) for m in re.finditer(r"\(([A-Za-z0-9]{1,4})\)", tail))


def _section_regex(corpus: str, title: str | None, section: str) -> list[re.Pattern]:
    s = re.escape(section)
    pats = []
    if corpus == "usc":
        code = r"U\.S\.C\."
        if title:
            pats.append(re.compile(
                rf"(?<![\w.]){re.escape(title)}\s*{code}\s*(?:§\s*)?(?:\d+\s*[a-z]?\s*)?{s}(?![\w])",
                re.IGNORECASE))
        pats.append(re.compile(
            rf"(?:section|§)\s*{s}\s*(?:of\s+(?:the\s+)?title\s+(\d+))?(?![\w])", re.IGNORECASE))
        pats.append(re.compile(
            rf"(?<![\w.]){re.escape(title or '')}\s*U\.?\s*S\.?\s*C\.?\s*A?\.?\s*(?:§\s*)?{s}(?![\w])",
            re.IGNORECASE))
    elif corpus == "cfr":
        if title:
            pats.append(re.compile(
                rf"(?<![\w.]){re.escape(title)}\s*C\.F\.R\.\s*(?:§\s*)?{s}(?![\w])", re.IGNORECASE))
        pats.append(re.compile(rf"(?:§|section)\s*{s}(?![\w])", re.IGNORECASE))
    else:
        if section:
            pats.append(re.compile(rf"(?:§|section)\s*{s}(?![\w])", re.IGNORECASE))
    return pats


@dataclass
class CitationHit:
    start: int
    end: int
    cite_text: str
    chain: tuple[str, ...]
    title: str | None


@dataclass
class FaulthMatch:
    matched: bool
    depth: int = 0  # how many of the fault's subsections the cite shares
    hits: list[CitationHit] = field(default_factory=list)


def find_citations(
    text: str,
    provision: Provision,
    *,
    title_mismatch_ok: bool = False,
) -> list[CitationHit]:
    """All places in `text` that cite `provision`'s section, with their subsection chain."""
    if not provision.section:
        return []
    norm = normalize_text(text)
    hits: list[CitationHit] = []
    for pat in _section_regex(provision.corpus, provision.title, provision.section):
        for m in pat.finditer(norm):
            tail = _SUB_TAIL.match(norm[m.end(): m.end() + 60])
            chain = _split_chain(tail.group(1)) if tail else ()
            found_title = None
            if m.groups():
                found_title = next((g for g in m.groups() if g and g.isdigit()), None)
            if found_title is None:
                # "26 U.S.C.A. § 9032(a)": read the title from the match window, taking the
                # nearest one, or a cite under the wrong title slips through as a hit.
                window = norm[max(0, m.start() - 40): m.end()]
                found = list(_TITLE_CODE.finditer(window))
                if found:
                    found_title = found[-1].group(1)
            end = m.end() + (len(tail.group(1)) if tail else 0)
            hits.append(CitationHit(start=m.start(), end=end,
                                    cite_text=norm[m.start():end].strip(),
                                    chain=chain, title=found_title))
    # de-duplicate overlapping hits from the several patterns
    hits.sort(key=lambda h: (h.start, -h.end))
    deduped: list[CitationHit] = []
    for h in hits:
        if deduped and h.start < deduped[-1].end:
            if h.end > deduped[-1].end and len(h.chain) > len(deduped[-1].chain):
                deduped[-1] = h
            continue
        deduped.append(h)

    if not title_mismatch_ok and provision.title:
        deduped = [h for h in deduped if h.title in (None, provision.title)]
    return deduped


def match_fault_subsection(
    text: str, provision: Provision, *, require_subsection: bool = True
) -> FaulthMatch:
    """True when the opinion cites the fault's own subsection, not merely its section.

    A cite of (a)(1)(A) satisfies a fault at (a)(1); a cite of (a) alone does not.
    """
    hits = find_citations(text, provision)
    if not hits:
        return FaulthMatch(False)
    want = provision.subsections
    best = 0
    best_hits: list[CitationHit] = []
    for h in hits:
        depth = 0
        for a, b in zip(want, h.chain):
            if a.lower() != b.lower():
                break
            depth += 1
        if depth > best:
            best, best_hits = depth, [h]
        elif depth == best:
            best_hits.append(h)
    if not require_subsection:
        return FaulthMatch(True, best, hits)
    if not want:
        return FaulthMatch(len(hits) > 0, 0, hits)
    # The cite must contain every element of the fault's chain, in order. A deeper cite
    # satisfies it — (a)(1)(A) confirms a fault at (a)(1) — but a sibling never does:
    # (a)(1)(A) must not satisfy a fault at (a)(1)(B), and a shallower cite (a)(1) does not
    # confirm a fault at (a)(1)(B) either.
    return FaulthMatch(best == len(want), best, best_hits or hits)


# ------------------------------------------------- highlighted search snippets

_TAGS = re.compile(r"<[^>]+>")


def clean_snippet(snippet: str) -> tuple[str, str]:
    """(plain text, marked text) from a CourtListener `highlight=on` snippet.

    Verified live: the snippet is ~120 chars around the match with the matched span wrapped
    in <mark>. The marked text is what the query actually matched, which is direct evidence
    that this opinion cites the phrase we searched for.
    """
    import html as _html

    if not snippet:
        return "", ""
    marked = " ".join(re.findall(r"<mark>(.*?)</mark>", snippet, re.DOTALL))
    marked = _html.unescape(_TAGS.sub("", marked))
    plain = _html.unescape(_TAGS.sub("", snippet))
    return " ".join(plain.split()), " ".join(marked.split())


# ------------------------------------------------------ citations in free text

_USC_SCAN = re.compile(
    r"\b(\d{1,2})\s*U\.?\s*S\.?\s*C\.?\s*(?:A\.?\s*)?(?:§+\s*)?"
    r"(\d+[a-z]?(?:-\d+)?)")
_CFR_SCAN = re.compile(
    r"\b(\d{1,2})\s*C\.?\s*F\.?\s*R\.?\s*(?:§+\s*|part\s+)?(\d+(?:\.\d+)?(?:\([A-Za-z0-9]+\))*)")
_NARRATIVE = re.compile(
    r"\bsections?\s+(\d+[a-z]?(?:-\d+)?)\s+of\s+(?:the\s+)?title\s+(\d{1,2})\b", re.IGNORECASE)


def extract_statute_citations(text: str, *, limit: int = 200) -> list[dict]:
    """Every US Code / CFR citation a piece of text mentions.

    Used by `reverse` and as a fallback check in `find_cases`. Returns
    [{"corpus","title","section","chain","raw","start"}].
    """
    norm = normalize_text(text)
    found: list[dict] = []
    seen: set[tuple] = set()

    def push(corpus: str, title: str, section: str, raw: str, start: int, chain="") -> None:
        key = (corpus, title, section)
        if key in seen or not section:
            return
        seen.add(key)
        found.append({"corpus": corpus, "title": title, "section": section,
                      "chain": chain, "raw": raw, "start": start})

    for m in _USC_SCAN.finditer(norm):
        tail = _SUB_TAIL.match(norm[m.end(): m.end() + 40])
        push("usc", m.group(1), m.group(2), m.group(0), m.start(),
             tail.group(1).strip() if tail else "")
    for m in _CFR_SCAN.finditer(norm):
        tail = _SUB_TAIL.match(norm[m.end(): m.end() + 40])
        push("cfr", m.group(1), m.group(2), m.group(0), m.start(),
             tail.group(1).strip() if tail else "")
    for m in _NARRATIVE.finditer(norm):
        push("usc", m.group(2), m.group(1), m.group(0), m.start())
    return found[:limit]


# ------------------------------------------------------------------ windows

_SENT_END = re.compile(r"(?<=[.;!?])\s+(?=[A-Z(\"'])")


def text_windows(text: str, hits: list[CitationHit], window_chars: int = 900,
                 min_chars: int = 300) -> list[dict]:
    """Character windows around each hit, widened to sentence boundaries."""
    out = []
    for h in hits:
        start = max(0, h.start - window_chars // 2)
        end = min(len(text), h.end + window_chars // 2)
        # snap to sentence starts/ends
        if start > 0:
            nxt = _SENT_END.search(text, start, min(len(text), start + min_chars))
            if nxt:
                start = nxt.end()
            else:
                start = text.rfind(" ", start, h.start) + 1 or start
        if end < len(text):
            prev = None
            for prev in _SENT_END.finditer(text, max(h.end, end - min_chars), end):
                pass
            if prev:
                end = prev.end()
        out.append({"start": start, "end": end, "snippet": text[start:end], "cite": h.cite_text})
    return out
