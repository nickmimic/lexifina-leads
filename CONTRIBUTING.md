# Contributing

The useful contribution here is a **lead someone can check**, not a claim. Before you send
anything, read the guardrails in [README.md](README.md) §1 and [PLAN.md](PLAN.md) — every row is
a `lead for review`, never a conclusion that a case was wrongly decided.

## Ground rules

- **No legal conclusions.** An issue or PR that says a verdict was wrong will be closed. The
  output is evidence for a human reviewer.
- **Facts come from the record.** Court, date, citation, parties and holding are copied from the
  CourtListener response and stored in SQLite. A model never supplies a case fact.
- **Unknown is a value.** Dates carry a status (`dated`, `dated_edition`, `present_at_start`,
  `phrase_elsewhere`, `words_not_found`, `no_words`, `unsupported_corpus`). Do not turn an
  unknown into a guess to make a filter or a chart look better.
- **Be frugal and polite.** CourtListener's free tier is 125 requests/day and 50/hour. Every paid
  or rate-limited call is cached in SQLite keyed by the request; a re-run must cost nothing.
- **Never commit keys.** `.env` is git-ignored; `.env.example` carries the names only.

## Tests

The suite is offline: no network, no API keys, no dataset download.

```sh
.venv/bin/python -m pytest     # all tests
.venv/bin/ruff check .         # lint
```

Anything touching citation matching, quote verification, cost accounting or filter logic needs a
test — those are the places a plausible-looking change silently corrupts leads. Two rules that
already have tests and must keep them:

1. a sibling subsection never satisfies a fault (`(a)(1)(A)` must not confirm `(a)(1)(B)`);
2. a citation under the wrong title never counts (`26 U.S.C. 9032` must not confirm `15 U.S.C. 9032`).

## Reporting a bad lead

Include the fault id, the cluster id, and why you think the join is wrong — ideally the passage
that shows it. If the fault looks doubtful, say so; `screen_note` exists for exactly that.

## Upstream problems

Bugs in the fault dataset belong at
[lexifina/lean-us-law](https://github.com/lexifina/lean-us-law); bugs in the law-history service
belong at [lexifina/global-law](https://github.com/lexifina/global-law). `UPSTREAM-REPORT.md` is
an example of a report that was accepted as filed.
