# Statute-Fault → Case-Law Lead Finder

Joins Lexifina's [lean-us-law](https://github.com/lexifina/lean-us-law) fault dataset to real
US court opinions, and ranks **leads for human legal review** where a decision may have been
affected by a defect in statutory or regulatory text.

> **This is not a legal conclusion.** Nothing here says a verdict was wrong, and no output is
> legal advice. Every row is labelled `lead for review`. Case facts (court, date, citation,
> holding) are copied from the CourtListener record, never produced by a model.

See [PLAN.md](PLAN.md) for the architecture, verified external facts, and risks.

---

## 1. Setup

```sh
git clone https://github.com/nickmimic/lexifina-leads.git
cd lexifina-leads
uv venv --python 3.12 .venv                     # or: python3 -m venv .venv
uv pip install --python .venv/bin/python \
    httpx pydantic anthropic streamlit pandas pytest
cp .env.example .env                            # then paste your two keys into .env
```

No `uv`? `python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"` does the same thing.

`.env` (git-ignored):

```
# the LLM key for whichever vendor you chose (see §6)
ANTHROPIC_API_KEY=sk-...
COURTLISTENER_TOKEN=...
```

The provider defaults to **DeepSeek**, which speaks the Anthropic API at
`https://api.deepseek.com/anthropic`, so the same `anthropic` SDK and the same key variable
(`ANTHROPIC_API_KEY`) work for both. To use real Anthropic models instead:

```sh
echo 'LEXIFINA_LLM=anthropic' >> .env
```

Then check everything at once:

```sh
.venv/bin/python -m lexifina doctor
```

`doctor` prints Python, key presence, the ingested dataset commit, live global-law tool list and
US coverage, CourtListener's own limits from `/api/rest/v4/api-usage/`, model ids visible to your
Anthropic key, spend to date, and the remaining quota on both free services.

## 2. Run the pipeline

Every stage takes `--filter` (the same grammar everywhere) and `--limit`.

```sh
# 0. environment + services
.venv/bin/python -m lexifina doctor

# 1. download the pinned dataset and load it
.venv/bin/python -m lexifina ingest
.venv/bin/python -m lexifina ingest --commit <sha> --force     # another revision

# see how big a slice is before spending anything
.venv/bin/python -m lexifina count --filter "in_force=true;corpus=usc,cfr"

# 2. date each fault's words through global-law history
.venv/bin/python -m lexifina enrich --filter "in_force=true;corpus=usc,cfr" --limit 200

# 2b. pick a slice worth spending quota on. A uniform random slice is mostly obscure CFR
#     provisions no court cites (measured: 1 tier-1 pass per 23 faults). `targeted` prefers
#     substantive defect kinds in code provisions, stratified by kind and weighted.
.venv/bin/python -m lexifina sample --n 60 --strategy targeted --seed 7 \
    --out data/slice-targeted.txt
#   -> writes data/slice-targeted.txt (ids) and .manifest.json (seed, commit, distribution)

# 3. find opinions that cite the provision, confirm the subsection, apply the date filter
#    --snippets: 1 request per fault, no opinion text (the frugal way; see §5)
.venv/bin/python -m lexifina find-cases --filter "in_force=true;corpus=usc,cfr" \
    --limit 200 --snippets --budget 100

# 3b. full text first, then tier 1. Tier 1 refuses to screen on 120-char search snippets
#     unless you pass --allow-snippets: measured, 3 of 4 snippet-confirmed candidates died
#     on the full text, so screening snippets spends money on noise.
.venv/bin/python -m lexifina hydrate --limit 50
.venv/bin/python -m lexifina triage --tier 1 --yes

# 4. triage (shows an estimate and asks before spending)
.venv/bin/python -m lexifina triage --filter "in_force=true;corpus=usc,cfr" --limit 200
.venv/bin/python -m lexifina triage --limit 200 --yes          # skip the prompt
.venv/bin/python -m lexifina triage --limit 200 --tier 2 --batch --yes   # Anthropic only

# 5. reverse validation: do courts wrestle with this kind of defect?
.venv/bin/python -m lexifina reverse --max-queries 10

# 6. export
.venv/bin/python -m lexifina report --outdir out --min-materiality possible
.venv/bin/python -m lexifina report --outdir out --showcase   # defensible examples only
```

To use a whole day's quota without babysitting it, run the queue — it resumes where it stopped:

```sh
.venv/bin/python scripts/queue.py
```

Run the app:

```sh
.venv/bin/python -m streamlit run app.py
```

To see the UI before you have keys, build the demo database — one **real** fault from
lean-us-law joined to a **fabricated** case that is labelled as such on every screen:

```sh
.venv/bin/python scripts/make_demo.py
LEXIFINA_DB=data/demo.sqlite .venv/bin/python -m streamlit run app.py
```

With no database at all the app still starts and tells you which stage to run next; nothing is
bundled, because `data/` is generated.

## 3. Filter grammar

One grammar for the CLI, the report and the app:

```
key=value[;key=value]*
```

| key | example |
|---|---|
| `family`, `kind`, `basis`, `severity`, `corpus` | `family=wording;basis=proved,mechanical` |
| `in_force`, `featured`, `has_screen_note` | `in_force=true;has_screen_note=false` |
| `history_status` | `history_status=dated` · `history_status=null` (not yet enriched) |
| `fault_id`, `provision_id`, `target_id` | `fault_id=7bb8d74266aa` |
| `q` | `q=typographical` (words, explanation, citation) |

## 4. What the law-history statuses mean

`enrich` never guesses. Two traps were found on real rows and are guarded explicitly:

| status | meaning |
|---|---|
| `dated` | the words entered **this** provision on `introduced_date`, confirmed by `provision_history` as a change the record credits to a law (`kind == "law"`). **Only this status excludes earlier cases.** |
| `dated_edition` | the words first appear in a Code *edition* ("2022 edition of the US Code") or in the CFR's uncredited publisher text ("Office of the Federal Register") — an upper bound, not a date. Kept in `detail`, not used for filtering. |
| `present_at_start` | already present in the provision's first recorded text (for the CFR that means before **2015-12-18**), so the entry date is unknown |
| `phrase_elsewhere` | the words changed only in other provisions — says nothing about this one |
| `words_not_found` | no change anywhere holds those words (often a fault whose `words` were paraphrased) |
| `no_words` | the fault records no `words` to search for |
| `unsupported_corpus` | global-law holds no corpus for `pl`, `fr`, `pres`, `scotus`, `const` faults |
| `not_found` / `error` | no path could be built / the call failed (safe to re-run) |

Coverage, from a live `list_jurisdictions` on 2026-12-10: **USC** 55,502 provision files, record
from 1925-12-07; **CFR** 229,822 files, record from **2015-12-18**; IRS guidance from 1995.
There is no `stat`/`pres`/`scotus`/`const` corpus.

## 4b. What counts as a showcase example

`--showcase` (and the "Showcase examples only" checkbox in the app) keeps a lead only when all
four hold, which is what makes one safe to publish:

1. the court **noticed** the defect (`noticed_defect = 1`) — it engaged with the words;
2. at least one evidence quote is **verified verbatim** against the opinion text;
3. `fault_looks_real = 1` — the model itself thinks the defect survives the dataset's caution;
4. `materiality` is **possible** or **likely**.

Anything failing those stays in the normal list but is not presented as an example: a lead where
the court never touched the wording (materiality `none`) is a legitimate *negative* result, and
reporting it as a defect that mattered would misrepresent the corpus.

## 5. Cost and quota

- **Claude**: `config/prices.json` holds the rate card with its `as_of` date (verified against
  anthropic.com/pricing on 2026-12-10). Rates are per million tokens; batch is 50%; Haiku 5.5's
  long-context rates apply over 100K prompt tokens. Every response's `usage` is written to the
  `usage` table, which is what the always-visible sidebar panel and `report` read.
  Before any tier 1/tier 2 run an estimate is printed and confirmation is required (`--yes` skips).
  A soft-warning threshold lives in `config/settings.json` (`cost.soft_warning_usd`); there is no cap.
- **global-law**: 60 calls/min, 10,000/day per IP, one call at a time, ≤95 s per answer. Cached in
  `law_cache`; re-runs cost nothing. `Retry-After` on 429/503 is honoured.
- **CourtListener**: 5 requests/min, 50/hour, **125/day** on the free tier (confirmed from
  `/api/rest/v4/api-usage/`). The client keeps a persisted bucket, honours `Retry-After`, and
  stops cleanly rather than hammering. `find-cases` records progress per fault so the next run
  resumes; `--budget N` caps a run at N requests.

**Measured on real faults** (this is why the stages are split): 5 Medicare provisions cost
**11 requests and zero text fetches** in `--snippets` mode, against **19 requests** in
full-text mode. But snippets confirm loosely — when the surviving 4 candidates were hydrated,
**3 of 4 died** on the full text. So the order is: cheap search first, full text only for what
tier 1 keeps.

At 125 requests/day that puts a 200-fault pilot at roughly **2 quota days** (≈1 search per
fault + ≈0.3 opinion fetches per candidate), not the 4 days a naive `max-opinions 5` would need.

### If you outgrow the free tier: which source for what

Checked against the live bucket (`com-courtlistener-storage`), 2026-12-10:

| file | size | what it actually contains | use it for |
|---|---|---|---|
| `opinions-YYYY-MM-DD.csv.bz2` | **55 GB** bz2 | text of every opinion | the only bulk file that can find **statute** cites — grep locally, zero quota |
| `opinion-clusters-*.csv.bz2` | 2.5 GB | case name, court, date, docket | join metadata to the text you keep |
| `courts-*.csv.bz2` | tiny | court table | jurisdiction / level |
| `citations-*.csv.bz2`, `citation-map-*.csv.bz2` | 0.13 / 0.21 GB | `id,volume,reporter,page,type,cluster_id` | **reporter cites only** — no statute cites, so this does *not* solve our join |
| `bulk-data/eyecite/` | tests only | not a citation corpus | nothing |

Bulk ingestion is deliberately **not** bundled or required: the project ships with the API path,
and anyone who wants full-corpus recall downloads the dump themselves (a token is required by
CourtListener's S3, and 55 GB compressed needs ~250 GB of scratch to expand per-file). Document
it as an opt-in step rather than a dependency.

Disk matters: the reference machine has **39 GiB free**, so the 55 GB dump cannot be stored. It can be
**streamed** — `curl … | bzip2 -dc | grep` — keeping only the opinions that match, at zero API
quota and one long download. Use `--limit`/`--budget` on the API path in the meantime, or point
`data/` at an external disk if you want the dump on hand.

**GovInfo `USCOURTS`** (free api.data.gov key, ~40 req/min) is the right third leg: official
federal opinion text, verified live (`collection:USCOURTS "1395y"` → 743 hits), good for the
opinions CourtListener has no text for, and for citing an official source. Federal only.

So the intended mix at scale is: **bulk text for recall → CourtListener API for the long tail and
for anything recent → GovInfo for official text and gap-fill.** Harvard's Caselaw Access Project
covers historical state and federal cases if you ever need pre-2020 state coverage. A Free Law
Project membership raises the limits and funds the service; it is not required for a pilot.

## 6. Which model, and what it costs

`config/settings.json -> llm.presets` holds one preset per vendor; `LEXIFINA_LLM` picks it.

| provider | tier 1 | tier 2 | structured output | batches |
|---|---|---|---|---|
| `deepseek` (default) | `deepseek-flash` | `deepseek-v4-pro` | prompted JSON + pydantic validation | no |
| `anthropic` | `claude-haiku-5-5` | `claude-sonnet-5-5` | native (`messages.parse`) | yes (50% off) |

Verified live on 2026-12-10: DeepSeek's endpoint accepts `messages.create` and returns usage
normally, but **silently ignores `output_format`** — `parsed_output` is `None`. The client
therefore prompts for the exact JSON shape and validates it, retrying once. Asking for
`--batch` on DeepSeek prints a note and runs inline instead of failing.

Rates in `config/prices.json` (USD per 1M tokens, with `as_of`): DeepSeek Flash $0.30 in /
$1.20 out at peak, exactly half off-peak; V4 Pro $1.32 / $3.96 (half off-peak); peak is
01:00-04:00 and 06:00-10:00 UTC Monday-Friday. Anthropic: Haiku 5.5 $0.10 / $0.50,
Sonnet 5.5 $2 / $10, batch half price. The cost panel converts every response's `usage` at
these rates, so what you see is what was spent.

## 7. Local law-history backend (optional)

The default backend is the hosted MCP server. To use a local clone instead:

```sh
git clone --depth 1 https://github.com/lexifina/global-law
cd global-law && python3 tools/countries.py add united-states && cd -
echo 'LEXIFINA_LAW_BACKEND=local' >> .env
echo 'LEXIFINA_LAW_LOCAL_ROOT=/absolute/path/to/global-law' >> .env
.venv/bin/python -m lexifina doctor     # should report backend "local-stdio"
```

The local backend speaks the same tools over stdio to `tools/mcp_server.py` and shares the same
cache, so switching back and forth never re-runs a lookup.

## 8. Tests

```sh
.venv/bin/python -m pytest
```

Covers citation-variant generation, subsection matching (including the section-only vs
subsection distinction), quote verification, cost accounting (batch, long-context, per-stage
totals), and filter logic.

## 9. Output

`report` writes `out/leads-<stamp>.csv`, `out/leads-<stamp>.md` and `out/leads-latest.json`.
The app adds review marking (`reviewed` / `interesting` / `dismissed` + note) stored in the
`reviews` table and included in exports.

## 10. Data sources and licences

| source | what | terms |
|---|---|---|
| [lean-us-law](https://github.com/lexifina/lean-us-law) | the fault dataset (pinned commit) | **CC0-1.0** — public domain dedication; attribute anyway |
| [CourtListener](https://www.courtlistener.com) / Free Law Project | opinions, metadata, search | free API with a token; bulk data free; respect their terms and rate limits |
| [global-law](https://github.com/lexifina/global-law) | law-as-git history (dating the words) | hosted MCP, no key; local clone optional |

The code in this repository is **MIT licensed** — see [LICENSE](LICENSE). The dataset and
opinion text keep their own terms, listed above.

Opinion text and case metadata are quoted for research and review. This project does not
redistribute the opinions; it links to them at CourtListener and stores text for the leads it
processes. If you publish examples, quote briefly and link to the source.

## 11. Layout

```
lexifina/            package
  config.py db.py models.py filters.py corpus.py views.py verify.py classify.py
  ratelimit.py courtlistener.py claude.py cost.py
  lawhistory/        base.py mcp_http.py local.py
  stages/            doctor ingest enrich find_cases triage reverse report
app.py               Streamlit UI
config/              prices.json settings.json
tests/
data/                leads.sqlite, cache, downloaded dataset (git-ignored)
```
