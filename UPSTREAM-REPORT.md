# Upstream report: `find_provision` returns a wrong provision for a CFR citation that carries a subsection

**Where:** `lexifina/global-law` — `tools/mcp_server.py`, `find_provision` (`t_find_provision`),
the "act's name and a provision's number" path (`unit_of_named_act`, answered with
`read_as: "act and number"`).
**Channel:** `CONTRIBUTING.md` says tool changes go as a pull request, and "if you are not sure,
open an issue". This is a small, self-contained parser bug with a clear test, so a PR with a
regression test is the better fit; the issue text below is also ready as-is.
**Verified against:** the hosted server `https://global-law.lexifina.com/mcp`, 2026-12-10.
**Affects everyone?** Yes — any caller that passes a CFR citation as published. `lean-us-law`'s
own `citation` column carries the subsection (`42 CFR 410.79(a)`), so a consumer doing the
obvious thing gets a wrong provision back with no warning.

---

## Title

`find_provision`: a CFR citation with a subsection suffix resolves to an unrelated provision

## Body

### What happens

`find_provision` returns a confidently wrong path when a CFR citation ends in a subsection
parenthetical. Removing the parenthetical gives the right answer, so the suffix is what breaks it.

| query | returned | correct? |
|---|---|---|
| `42 CFR 410.79(a)` | `united-states/california/statutes/ccp/42.md` | **no** (California Code of Civil Procedure) |
| `42 CFR 410.79` | `united-states/federal/cfr/title-42-part-0410/sec-0079.md` | yes |
| `40 CFR 202.10(g)` | `united-states/california/statutes/bpc/40.md` | **no** (California Business & Professions Code) |
| `40 CFR 202.10` | `united-states/federal/cfr/title-40-part-0202/sec-0010.md` | yes |
| `1 CFR 304.31(b)(5)` | `united-states/federal/cfr/title-14-part-other/sec-sec-0001-0005.md` | **no** |
| `1 CFR 304.31` | `united-states/federal/cfr/title-01-part-0304/sec-0031.md` | yes |
| `10 CFR 50.46(a)(1)` | `united-states/federal/cfr/title-17-part-0210/sec-0010-0001.md` | **no** |
| `10 CFR 50.46` | `united-states/federal/cfr/title-10-part-0050/sec-0046.md` | yes |
| `29 CFR 1910.132(a)(1)` | `united-states/federal/cfr/title-06-part-0029/sec-0001.md` | **no** |
| `29 CFR 1910.132` | `united-states/federal/cfr/title-29-part-1910/sec-0132.md` | yes |

US Code citations with a subsection are fine, so this is specific to the CFR shape:

| query | returned | correct? |
|---|---|---|
| `42 U.S.C. 1395y(a)` | `united-states/federal/usc/title-42/1395y.md` | yes |
| `18 U.S.C. 842(o)` | `united-states/federal/usc/title-18/842.md` | yes |

### Reproduction

```sh
curl -s https://global-law.lexifina.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{
        "name":"find_provision",
        "arguments":{"query":"42 CFR 410.79(a)","jurisdiction":"united-states"}}}'
```

Returns `united-states/california/statutes/ccp/42.md`. The same call with
`"query":"42 CFR 410.79"` returns the CFR file.

In Python:

```python
law.find_provision("42 CFR 410.79(a)")   # -> california/statutes/ccp/42.md
law.find_provision("42 CFR 410.79")      # -> federal/cfr/title-42-part-0410/sec-0079.md
```

### Why it matters

The answer is not flagged as doubtful: both the wrong and the right result come back as
`read_as: "act and number"` with `score: 100`, so a caller has no signal to distrust it. A
consumer that resolves `lean-us-law`'s `citation` values — which include the subsection — silently
reads, dates and cites the wrong law. In my case it dated a phrase against a California statute
before I noticed.

### Likely cause (a hypothesis, not confirmed)

Both queries take the act-and-number path (`read_as: "act and number"`), whose number groups are
built by `unit_of_named_act` / `unit_files` — the same machinery whose docstring names
`"45 CFR 164.502"` as a supported form. A trailing `(a)` or `(g)` appears to become an extra
number group rather than being treated as a subsection, so no file matches the groups and the
matcher falls through to a loose name/number match against another corpus.

### Suggested fix

1. Recognise `N CFR part.section(subsection)` — and `N CFR § part.section(...)` — before the
   act-and-number fallback, resolving it to the section file the way the USC form already is.
2. Failing that, when the query matches the CFR citation shape, prefer "no match" over an
   act-and-number match in another corpus; "nothing found" is cheaper for a caller than a wrong
   provision that looks certain.

### Regression test

```python
def test_find_provision_cfr_citation_with_subsection(self):
    r = self.call('find_provision', query='42 CFR 410.79(a)', jurisdiction='united-states')
    self.assertEqual('united-states/federal/cfr/title-42-part-0410/sec-0079.md',
                     r['structuredContent']['results'][0]['path'])
    r = self.call('find_provision', query='40 CFR 202.10(g)', jurisdiction='united-states')
    self.assertEqual('united-states/federal/cfr/title-40-part-0202/sec-0010.md',
                     r['structuredContent']['results'][0]['path'])
```

### Workaround (what I did)

I stopped calling `find_provision` for resolution and build the path from the provision id
instead, which is deterministic and agrees with `read_law` on every case I checked:

```
/us/cfr/t42/s410.79   -> united-states/federal/cfr/title-42-part-0410/sec-0079.md
/us/cfr/t26/s1.1250-2 -> united-states/federal/cfr/title-26-part-0001/sec-1250-0002.md
/us/usc/t42/s1395y    -> united-states/federal/usc/title-42/1395y.md
```

---

## Not a bug (so nobody reports it)

`phrase_history` does not include a change's `kind`. That is fine — `provision_history` does —
but it means a change credited to "2022 edition of the US Code" (`kind: printing`) or to
"Office of the Federal Register" (`kind: uncredited`, the CFR's compiled text) looks exactly like
an enactment. A one-line note in the tool description — "the `kind` is on `provision_history`" —
would save the next caller from dating words against a Code edition.
