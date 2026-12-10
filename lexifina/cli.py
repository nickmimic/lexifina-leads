"""CLI: python -m lexifina <stage> [--filter ...] [--limit ...]"""
from __future__ import annotations

import argparse
import json
import sys

from . import db
from .filters import FilterError, FilterSpec, build_fault_where, count_sql


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_doctor(args) -> None:
    from .stages import doctor

    out = doctor.run(live=not args.offline)
    doctor.print_report(out)
    sys.exit(0 if out["ok"] else 1)


def cmd_ingest(args) -> None:
    from .stages import ingest

    stats = ingest.run(args.commit, force=args.force)
    _print(stats)


def cmd_enrich(args) -> None:
    from .stages import enrich

    _print(enrich.run(args.filter, limit=args.limit, refresh=args.refresh,
                      order=args.order, verbose=not args.quiet))


def cmd_find_cases(args) -> None:
    from .stages import find_cases

    _print(find_cases.run(args.filter, limit=args.limit, refresh=args.refresh,
                          max_variants=args.max_variants,
                          max_opinions=args.max_opinions,
                          budget=args.budget, snippets=args.snippets,
                          verbose=not args.quiet))


def cmd_sample(args) -> None:
    from .stages import sample

    _print(sample.run(args.n, strategy=args.strategy, out=args.out,
                      corpora=tuple(args.corpora), exclude=args.exclude,
                      only_kinds=tuple(args.kinds), seed=args.seed,
                      verbose=not args.quiet))


def cmd_hydrate(args) -> None:
    from .stages import hydrate

    _print(hydrate.run(args.filter, limit=args.limit, budget=args.budget,
                       refresh=args.refresh, only_passed=args.passed_only,
                       verbose=not args.quiet))


def cmd_triage(args) -> None:
    from .stages import triage

    _print(triage.run(args.filter, limit=args.limit, tier=args.tier, yes=args.yes,
                      batch=args.batch, verbose=not args.quiet))


def cmd_reverse(args) -> None:
    from .stages import reverse

    _print(reverse.run(limit=args.limit, max_queries=args.max_queries,
                       refresh=args.refresh, verbose=not args.quiet))


def cmd_report(args) -> None:
    from .stages import report

    _print(report.run(outdir=args.outdir, spec=args.filter, limit=args.limit,
                      min_materiality=args.min_materiality, showcase=args.showcase))


def cmd_count(args) -> None:
    where, params = build_fault_where(FilterSpec.parse(args.filter))
    conn = db.connect()
    db.init_db(conn)
    n = conn.execute(count_sql(where), params).fetchone()["n"]
    by = conn.execute(
        "SELECT f.family, f.basis, COUNT(*) n FROM faults f "
        f"LEFT JOIN fault_history h ON h.fault_id=f.id WHERE {where} GROUP BY 1,2 ORDER BY 3 DESC",
        params).fetchall()
    conn.close()
    print(f"{n:,} faults match")
    for r in by[:20]:
        print(f"  {r['family']:<12} {r['basis']:<10} {r['n']:>7,}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lexifina", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)

    d = sub.add_parser("doctor", help="check env, data and services")
    d.add_argument("--offline", action="store_true", help="skip live service checks")
    d.set_defaults(func=cmd_doctor)

    i = sub.add_parser("ingest", help="download + load the fault dataset")
    i.add_argument("--commit", default=None)
    i.add_argument("--force", action="store_true", help="re-download")
    i.set_defaults(func=cmd_ingest)

    for name, fn, helptext in (
        ("enrich", cmd_enrich, "date faults' words via global-law"),
        ("find-cases", cmd_find_cases, "search CourtListener for opinions citing the provision"),
        ("triage", cmd_triage, "Claude tier 1 + tier 2 on candidate leads"),
    ):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--filter", default=None, help='e.g. "in_force=true;corpus=usc,cfr"')
        sp.add_argument("--limit", type=int, default=200)
        sp.add_argument("--quiet", action="store_true")
        if name == "find-cases":
            sp.add_argument("--snippets", action="store_true",
                            help="use highlight snippets as the window: 1 request per fault, "
                                 "no opinion text (then run hydrate after tier 1)")
        if name == "enrich":
            sp.add_argument("--refresh", action="store_true")
            sp.add_argument("--order", default="f.id")
            sp.set_defaults(func=fn)
        elif name == "find-cases":
            sp.add_argument("--refresh", action="store_true")
            sp.add_argument("--max-variants", type=int, default=3)
            sp.add_argument("--max-opinions", type=int, default=5,
                            help="results considered per fault (each opinion text is one call)")
            sp.add_argument("--budget", type=int, default=None,
                            help="hard stop after this many CourtListener calls")
            sp.set_defaults(func=fn)
        else:
            sp.add_argument("--tier", choices=["1", "2", "both"], default="both")
            sp.add_argument("--allow-snippets", action="store_true",
                            help="screen on search snippets when no opinion text is stored "
                                 "(over-confirms; hydrate first for real quality)")
            sp.add_argument("--yes", action="store_true", help="skip the cost confirmation")
            sp.add_argument("--batch", action="store_true",
                            help="use the Message Batches API for tier 2 (50% cheaper, slower)")
            sp.set_defaults(func=fn)

    r = sub.add_parser("reverse", help="validate: do courts wrestle with defects we list?")
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--max-queries", type=int, default=10)
    r.add_argument("--refresh", action="store_true")
    r.add_argument("--quiet", action="store_true")
    r.set_defaults(func=cmd_reverse)

    sa = sub.add_parser("sample", help="cut a reproducible slice of faults to spend quota on")
    sa.add_argument("--n", type=int, default=60)
    sa.add_argument("--strategy", choices=["targeted", "random"], default="targeted")
    sa.add_argument("--out", default="data/slice.txt")
    sa.add_argument("--corpora", nargs="+", default=["usc", "cfr"])
    sa.add_argument("--kinds", nargs="*", default=[])
    sa.add_argument("--exclude", default="has_screen_note=true",
                    help="pass '' to keep faults the dataset flags as doubtful")
    sa.add_argument("--seed", type=int, default=None, help="reproduce a previous slice")
    sa.add_argument("--quiet", action="store_true")
    sa.set_defaults(func=cmd_sample)

    h = sub.add_parser("hydrate", help="fetch full opinion text for leads that passed tier 1")
    h.add_argument("--filter", default=None)
    h.add_argument("--limit", type=int, default=None, help="max opinions to fetch")
    h.add_argument("--budget", type=int, default=None)
    h.add_argument("--passed-only", action="store_true",
                   help="only hydrate candidates tier 1 already passed (default: every "
                        "candidate tier 1 has not dropped — screening needs the text first)")
    h.add_argument("--refresh", action="store_true")
    h.add_argument("--quiet", action="store_true")
    h.set_defaults(func=cmd_hydrate)

    rep = sub.add_parser("report", help="export ranked leads to CSV + Markdown")
    rep.add_argument("--outdir", default="out")
    rep.add_argument("--filter", default=None)
    rep.add_argument("--showcase", action="store_true",
                     help="only defensible examples: court noticed the defect, quote verified, "
                          "materiality possible or likely")
    rep.add_argument("--limit", type=int, default=None)
    rep.add_argument("--min-materiality", default="possible",
                     choices=["none", "unlikely", "possible", "likely"])
    rep.set_defaults(func=cmd_report)

    c = sub.add_parser("count", help="count faults matching a filter spec")
    c.add_argument("--filter", default=None)
    c.set_defaults(func=cmd_count)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except FilterError as exc:
        print(f"filter error: {exc}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
