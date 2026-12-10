"""Stage 0b — sample: cut a reproducible slice of faults worth spending case-law quota on.

A uniform random slice is mostly obscure CFR provisions no court has ever cited: measured yield
was 1 tier-1 pass per 23 faults. `targeted` prefers the faults most likely to matter in court —
substantive defect kinds, code provisions rather than agency detail, proved bases, real
cross-references — and pushes down anything the dataset itself flags as doubtful.

Sampling is stratified by `kind` and weighted by how substantive the kind is, so the slice is not
sixty copies of the highest-scoring kind. The slice file plus its manifest make a multi-day run
resume against exactly the same set.
"""
from __future__ import annotations

import json
import random
import time
from collections import defaultdict

from .. import config, db

# Kinds where the defect is a substantive wording problem a court could reason about, rather
# than a formatting or staleness artefact.
KIND_WEIGHT = {
    "wrongWord": 5, "contradiction": 5, "impossibleRule": 5, "missingWord": 4,
    "invertedRule": 4, "conflictingDefinition": 4, "heldUnconstitutional": 3, "figureSlip": 3,
    "wrongReference": 2, "expired": 2, "duplicateDesignation": 2, "circular": 2,
    "designationGap": 2, "danglingRef": 1, "refToInactive": 1, "staleName": 1, "gap": 1,
    "extraWord": 1, "punctuation": 0,
}

POOL_SQL = """
  SELECT id, citation, kind, basis, corpus, family,
         (CASE corpus WHEN 'usc' THEN 3 WHEN 'cfr' THEN 1 ELSE 0 END)
       + (CASE basis WHEN 'proved' THEN 2 WHEN 'mechanical' THEN 1 ELSE 0 END)
       + (CASE WHEN COALESCE(target_citation,'') <> '' THEN 1 ELSE 0 END)
       - (CASE WHEN COALESCE(screen_note,'') <> '' THEN 4 ELSE 0 END) AS prio
  FROM faults
  WHERE in_force = 1 AND kind = ? AND corpus IN ({corpora}) {extra}
  ORDER BY prio DESC, RANDOM()
  LIMIT ?
"""

RANDOM_SQL = """
  SELECT id, citation, kind, basis, corpus, family, 0 AS prio
  FROM faults
  WHERE in_force = 1 AND corpus IN ({corpora}) {extra}
  ORDER BY RANDOM()
  LIMIT ?
"""


def _allocate(n: int, kinds: list[str]) -> dict[str, int]:
    """Slots per kind: proportional to weight, at least 2 each, then filled in weight order."""
    weight = {k: max(KIND_WEIGHT.get(k, 1), 1) for k in kinds}
    total = sum(weight.values()) or 1
    slots = {k: max(2, round(n * w / total)) for k, w in weight.items()}
    while sum(slots.values()) > n:
        biggest = max(slots, key=lambda k: (slots[k], weight[k]))
        if slots[biggest] <= 2:
            break
        slots[biggest] -= 1
    rest = sorted(kinds, key=lambda k: (-weight[k], k))
    i = 0
    while sum(slots.values()) < n and rest:
        slots[rest[i % len(rest)]] += 1
        i += 1
    return slots


def run(n: int = 60, *, strategy: str = "targeted", out: str = "data/slice.txt",
        corpora: tuple[str, ...] = ("usc", "cfr"), exclude: str = "has_screen_note=true",
        only_kinds: tuple[str, ...] = (), seed: int | None = None,
        verbose: bool = True) -> dict:
    conn = db.connect()
    db.init_db(conn)
    corpora = tuple(corpora) or ("usc", "cfr")
    corpora_sql = ",".join("?" * len(corpora))
    extra = " AND COALESCE(screen_note,'') = ''" if exclude else ""
    seed = seed if seed is not None else random.randrange(1 << 30)
    rng = random.Random(seed)

    if strategy == "random":
        sql = RANDOM_SQL.format(corpora=corpora_sql, extra=extra)
        rows = [dict(r) for r in conn.execute(sql, list(corpora) + [int(n)])]
    else:
        if only_kinds:
            kinds = list(only_kinds)
        else:
            kinds = [r[0] for r in conn.execute(
                f"SELECT DISTINCT kind FROM faults WHERE in_force=1 AND corpus IN ({corpora_sql})"
                + extra, list(corpora)) if r[0]]
        kinds.sort(key=lambda k: (-KIND_WEIGHT.get(k, 1), k))
        slots = _allocate(n, kinds)

        buckets: dict[str, list[dict]] = defaultdict(list)
        sql = POOL_SQL.format(corpora=corpora_sql, extra=extra)
        for k in kinds:
            pool = [dict(r) for r in conn.execute(sql, [k] + list(corpora) + [400])]
            rng.shuffle(pool)                    # random inside a priority tier,
            pool.sort(key=lambda r: -r["prio"])  # then the best tier first
            buckets[k] = pool

        rows = []
        for k in kinds:
            rows.extend(buckets[k][: slots[k]])
        if len(rows) < n:                        # short supply: top up from the rest
            left = [r for k in kinds for r in buckets[k][slots[k]:]]
            left.sort(key=lambda r: (-r["prio"], r["id"]))
            rows.extend(left[: n - len(rows)])
        rows.sort(key=lambda r: (-r["prio"], r["kind"], r["id"]))

    ids = [r["id"] for r in rows]
    with open(out, "w") as fh:
        fh.write(",".join(ids))

    by_kind: dict[str, int] = {}
    by_corpus: dict[str, int] = {}
    by_basis: dict[str, int] = {}
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
        by_corpus[r["corpus"]] = by_corpus.get(r["corpus"], 0) + 1
        by_basis[r["basis"]] = by_basis.get(r["basis"], 0) + 1

    manifest = {"strategy": strategy, "n": len(ids), "out": out, "seed": seed,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "dataset_commit": config.load_settings().get("dataset", {}).get("commit"),
                "by_kind": dict(sorted(by_kind.items(), key=lambda kv: -kv[1])),
                "by_corpus": by_corpus, "by_basis": by_basis,
                "filter": "in_force=true" + (";no screen_note" if exclude else "")}
    with open(out + ".manifest.json", "w") as fh:
        json.dump(manifest, fh, indent=2)
    conn.close()
    if verbose:
        print(json.dumps(manifest, indent=2))
    return manifest
