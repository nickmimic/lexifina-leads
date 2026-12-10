# PLAN — Statute-Fault → Case-Law Lead Finder

**Purpose.** Join Lexifina's `lean-us-law` fault dataset to real US court opinions and surface
*leads* where a decision may have been affected by a defect in the statutory or regulatory text.
Every row is a **lead for review**, not a legal conclusion. The app never asserts that a verdict
was wrong, and never states facts about a case that did not come from the CourtListener record.

---

## 0. Facts established before design (verified live, 2026-12-10)

| Item | Verified value | How |
|---|---|---|
| `faults.sqlite` at pinned commit | 36,339,712 bytes, plain LFS-free file, HTTP 200 | `curl -I` on raw URL, commit `715f0c4` |
| Rows | 65,288 faults, 56,277 distinct provisions | `sqlite3 faults.sqlite` |
| Families in data | reference 33,991 · wording 21,777 · outdated 7,693 · logic 1,516 · numbering 311 | SQL `group by family` |
| Bases | proved 26,199 · reading 31,512 · mechanical 7,577 | SQL |
| Corpus split (`provision_id`) | cfr 42,976 · usc 16,562 · `/us/<other>` 5,750 · pres 333 · scotus 20 · const 2 | SQL |
| `in_force=1` and corpus in (usc,cfr) | 59,511 faults / 50,852 provisions | SQL |
| `screen_note` populated | only 8 rows | SQL |
| global-law MCP | `POST https://global-law.lexifina.com/mcp`, JSON-RPC 2.0, **stateless** (a `tools/call` succeeds with no `initialize`), `Content-Type: application/json`, returns `application/json` | live calls |
| MCP tools | 18, incl. `list_jurisdictions`, `find_provision`, `read_law`, `provision_history`, `phrase_history`, `who_wrote`, `compare_dates`, `case_check` (renamed from `applies_to_case`/`check_precedent`), `resolve_citations` | live `tools/list` |
| MCP limits | 60 calls/min, 10,000/day **per IP**, one call at a time, 1 tool call per request, ≤95 s per answer → client timeout 120 s | docs + MCP.md |
| US coverage, USC | 55,502 provision files; record from 1925-12-07; titles 1–54; title 26 from 1986-10-22 | `list_jurisdictions` |
| US coverage, CFR | 229,822 provision files; **record starts 2015-12-18** | `list_jurisdictions` |
| US coverage, other | no `stat`/`pres`/`scotus`/`const` corpus; `federal/irs-guidance` (10,111 files, from 1995) + 152 case-law corpora | `list_jurisdictions` |
| `phrase_history` shape | `structuredContent.changes[]` = `{in_force, corpus, law, path, effect, lines_added, lines_removed}`; `effect:"present_at_start"` means *before the record begins* | live call on `1 CFR 304.31(b)(5)` |
| CourtListener search | `GET /api/rest/v4/search/?q=&type=o`, cursor pagination via `next`, fields in camelCase (`caseName`, `dateFiled`, `cluster_id`, `court`, `court_id`, `docketNumber`, `citation[]`, `opinions[].id`, `absolute_url`); `highlight=on` for matched-fragment highlighting | docs |
| CourtListener limits | **5 req/min, 50 req/hr, 125 req/day** by default for authenticated users | docs §Rate Limits |
| Anthropic prices (as of 2026-12-10) | Haiku 5.5 $0.10 in / $0.50 out / $0.01 cache-read / $0.125 cache-write · Sonnet 5.5 $2 / $10 / $0.10 / $2.50 · Opus 5.5 $4 / $20 / $0.20 / $5 (per MTok, ≤100K prompts) · batch = 50% off | anthropic.com/pricing |

Three consequences drive the architecture:

1. **CourtListener quota is the binding constraint, not dollars.** 125 requests/day means a 200-fault
   pilot is 2–3 days of quota if each fault costs one search. The pipeline must be cache-first,
   budget-aware, and resumable, and the UI must show *requests remaining vs. requests needed* next
   to the dollar estimate.
2. **CFR history is shallow (2015-12-18).** Any CFR fault whose words are `present_at_start` cannot be
   dated. That is `history_status="before_record_start"`, **not** a guess and **not** "unknown".
3. **`/us/stat`, `/us/pres`, `/us/scotus`, `/us/const` faults have no global-law corpus.**
   They get `history_status="unsupported_corpus"` and are kept but flagged "version unverified".

---

## 1. Architecture

```
faults.sqlite (pinned commit) ──► ingest ──► faults (+corpus, +commit)
                                              │
                        global-law MCP ───────┴──► enrich (provision path, introduced_date, history_status)
                        (cached, 60/min)               │
                                                       ▼
                     CourtListener v4 search ──► find_cases (variants → subsection regex → date filter)
                        (cached, 125/day)              │
                                                       ▼
                     Claude (tier1 haiku, tier2 sonnet) ──► triage (pydantic strict JSON, quote verify)
                                                       │
                     CourtListener phrase search ──► reverse (validation of dataset overlap)
                                                       ▼
                                                  report / Streamlit
```

**Package layout**

```
lexifina/
  lexifina/
    config.py        env + settings, paths, secrets (.env never committed)
    db.py            SQLite schema, migrations, connection helpers (WAL)
    models.py        pydantic: Fault, CaseRecord, CaseType, TriageL1, TriageL2, Lead
    corpus.py        provision_id → corpus; citation-variant generation
    lawhistory/
      base.py        LawHistory protocol (find_provision, phrase_history, list_jurisdictions)
      mcp_http.py    hosted Streamable-HTTP JSON-RPC backend + disk cache + token bucket
      local.py       local-clone backend (stdio mcp_server.py or import tools/law.py)
    courtlistener.py throttled client, on-disk query cache, backoff, quota tracking
    claude.py        Messages + Batches, usage capture, JSON validation/retry
    cost.py          price table loader, estimator, usage recorder
    stages/          doctor, ingest, enrich, find_cases, triage, reverse, report
    cli.py           `python -m lexifina <stage> --limit --filter ...`
  app.py             Streamlit
  config/            prices.json, settings.yaml
  tests/
```

**Design rules**

- *Cache is the API.* Every paid or rate-limited call is keyed by a SHA-256 of (tool, args) or
  (endpoint, params) and stored with its raw response. `--refresh` is the only way to re-call.
- *Two rate limiters, both persisted.* Token buckets live in SQLite so a restart cannot burst.
  `Retry-After` on 429/503 is honoured exactly.
- *Facts come from the record.* Court, date, case name, citation and URL are copied from the
  CourtListener JSON. The model never supplies them; a lead's case fields are joined from `cases`,
  never parsed out of model output.
- *Filter spec is one grammar.* `--filter "in_force=true;corpus=usc,cfr;basis=proved,mechanical"`
  used identically by every stage and by the Streamlit control panel.

## 2. Milestones

| # | Milestone | Done when |
|---|---|---|
| M0 | Scaffold, PLAN, config, DB, `ingest`, `doctor` | 65,288 faults in SQLite with corpus + commit; doctor prints live service status |
| M1 | global-law adapter + `enrich` | ≥200 real faults dated, distribution of `history_status` shown |
| M2 | `find_cases` + citation variants + subsection matching + date filter | real opinions retrieved, subsection hit rate measured, recall spot-checked |
| M3 | `triage` tier 1 + tier 2 + cost ledger | strict-JSON validated output, quotes verified verbatim, cost per lead shown |
| M4 | `reverse` validation | overlap rate between court-error phrases and the dataset reported |
| M5 | `report` + Streamlit | local app with filters, detail pane, review marking, live cost panel |
| M6 | Pilot (≈200 faults) + scale memo | the pilot report the brief asks for |

Each milestone is run on real data and shown before the next begins.

### Progress

| # | State | Evidence |
|---|---|---|
| M0 | **done** | 65,288 faults ingested, corpus map derived, commit stored; `doctor` prints live service state |
| M1 | **done** | 200-fault pilot slice dated through global-law; two real traps found and fixed (path mismatch, edition-as-law) |
| M2 | **done, live** | `find-cases --snippets`: 5 Medicare faults → 4 candidates at 11 requests and 0 text fetches (19 requests in full-text mode) |
| M3 | **done, live** | DeepSeek tier 1 (4 calls, $0.002) and tier 2 (1 call, $0.0155, quote verified, paraphrased quote correctly rejected) |
| M4 | **code complete, not run live** | needs ~10 more CourtListener requests |
| M5 | **done** | app boots clean under Streamlit AppTest on all three pages; report exports CSV + Markdown |
| M6 | **ready** | 200-fault pilot ≈ 2 quota days; 60-fault pilot fits one day |

Findings from running it live, beyond the plan:

- **The API cannot cover the corpus.** Measured 2.17 requests per fault (query variants plus
  retries). Across 65,288 faults that is ~141,900 requests — **1,135 days** at 125/day. The
  free tier is fine for a pilot and unusable for coverage; the 50/hour window, not 125/day, is
  what blocks a run first.
- **Yield on an honest random slice is thin but real.** 23 faults searched → 5 candidates
  from 4 faults → 1 tier-1 pass (*Bayley v. Commissioner*, 26 CFR 1.151-3(b)). At that rate the
  whole corpus holds ~2,800 tier-1 passes, which is a plausible size for a review queue.
- **Dating is the binding scientific limit, not case law.** This slice: 6 `dated`, 37
  `present_at_start`, 7 `phrase_elsewhere`, 2 `words_not_found`, 7 `no_words` — ~10% get a real
  date, because CFR history starts 2015 and most wording predates it.

- **Subsection matching was wrong and is fixed.** A fault at `(a)(1)(B)` was satisfied by an
  opinion citing `(a)(1)(A)`. The rule is now "the cite must contain every element of the
  fault's chain"; a sibling never satisfies it. Verified on a real opinion (*Porzecanski v.
  Burwell*): exact chain → match (depth 3), sibling → no match.
- **Snippet confirmation is cheap but loose.** Hydrating 4 snippet-confirmed candidates dropped
  3 on full text (25% precision). Full text before spending LLM money, always.
- **A subsection-level phrase is much more precise than a section-level one** (175 vs 710 hits
  for `1395y(a)(1)(A)`), but it also matches noise: `"842(o)"` returned 34 hits, all a NY Slip
  Op number. The marked-text check rejects them, which is why the guard exists.
- **Tier 1 does real discrimination work.** On 4 Medicare candidates it dropped all 4 with
  correct reasons (the cases cite `§ 1395cc(f)(1)(A)`, not the faulty internal cross-reference
  in `(f)(1)`).
- **Tier 2 produces a usable lead**: materiality `none`, `noticed_defect` false, and a sound
  reason (dismissed for want of a private right of action, not the wording), while
  `fault_looks_real` stayed true with an independent check of the cross-reference.

Running it on the targeted slice then exposed three operational defects, all fixed:

- **5xx aborted a whole run.** A transient provider error raised and killed a 60-fault stage;
  it is now backed off and retried, never cached, and a bad token is reported as an auth
  problem instead of being mistaken for quota.
- **A variant that never hits was being queried first.** `42 U.S.C. § 1395y(a)(1)` (title +
  subsection) went 0-for-22 while the bare `1395y(a)(1)` hit 10-of-23. It is now ordered after
  the section form, which roughly halves the requests per fault.
- **Tier 1 and hydrate deadlocked.** Requiring opinion text before tier 1 meant tier 1 waited
  for hydrate while hydrate waited for a tier-1 pass. Hydrate now fetches text for every
  candidate tier 1 has not dropped; `--passed-only` restores the old behaviour.

Pilot-slice history distribution (200 faults, in_force, usc+cfr, 0 API errors):
`present_at_start` 112 · `phrase_elsewhere` 38 · `dated` 16 · `dated_edition` 11 ·
`words_not_found` 9 · `no_words` 14. Only **8%** of faults get a usable introduction date today,
so the date filter is mostly inactive and nearly everything is flagged `version unverified`.
The cause is coverage, not code: the CFR record starts 2015-12-18, and USC words mostly predate
the recorded editions. This is the single most important number to show a reviewer.

## 3. Risks and mitigations

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | CourtListener free quota 125/day; 200-fault pilot needs ≥200 searches + ≥1 fetch per candidate | Pilot cannot finish in one day | Budget planner (`doctor` reads `/api/rest/v4/api-usage/`), per-provision dedupe, `--max-requests`, resumable runs, explicit "X more days of quota" warning. **Ask the user to confirm the tier.** |
| R2 | Subsection matching: courts cite `§ 1395y(a)(1)(A)` but search matches the whole section | Low precision → wasted LLM spend | Search on the section, confirm on the subsection by regex over opinion text; record which subsection matched and the text window |
| R3 | Citation variants: "42 U.S.C. § 1395y" vs "42 USC 1395y" vs "section 1395y of title 42" | Low recall | Generate variants; measure recall against known cases; store which variant found each hit |
| R4 | `introduced_date` unknown (CFR pre-2015, unsupported corpora) | Date filter cannot exclude | Never drop on unknown; flag `version_verified=false` and show it in UI |
| R5 | LLM hallucination in triage | Fake evidence | Every quote re-checked verbatim against opinion text; unverifiable quotes flagged, and leads with zero verified quotes demoted |
| R6 | Model IDs / params guessed from memory | Silent 404s or wrong behaviour | Verify against live API in M3; all model IDs in `config/settings.yaml` |
| R7 | Batch API changes usage accounting (different price) | Wrong cost panel | Store `batch=true` and apply the 50% rate in the ledger |
| R8 | Dataset revised; faults withdrawn | Stale leads | Commit hash pinned + stored per fault, shown in UI |

## 4. Non-goals (v1)
Bulk-data ingestion, embedding/semantic search, non-US jurisdictions, paid CourtListener tiers,
automatic legal conclusions. Every output is labelled **lead for review**.
