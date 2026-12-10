"""Stage 4 — triage: two tiers of Claude review over the confirmed candidates.

Tier 1 (cheap) drops cases where the faulty subdivision is not really in play.
Tier 2 (strong) rates how material the defect could have been to the holding and must
quote the opinion, with every quote checked verbatim against the stored text.

Nothing here decides a case was wrongly decided. The output is a ranked lead.
"""
from __future__ import annotations

import json
import time

from .. import config, cost, db
from ..claude import SYSTEM_L1, SYSTEM_L2, ClaudeClient
from ..filters import FilterSpec, build_fault_where
from ..models import TriageL1, TriageL2, score_lead
from ..verify import verify_quotes

MAX_WINDOWS = 3


def _fault_block(fault: dict) -> str:
    prov = fault.get("citation") or fault.get("provision_id")
    lines = [
        f"Provision: {prov}",
        f"Fault family/kind: {fault.get('family')} / {fault.get('kind')}",
        f"Basis (how the fault is known): {fault.get('basis')}",
    ]
    if fault.get("severity"):
        lines.append(f"Severity as recorded: {fault['severity']}")
    lines.append(f"Official text is quoted on: {fault.get('official_url')}")
    lines.append(f"The words the fault rests on: «{fault.get('words') or ''}»")
    if fault.get("target_citation"):
        lines.append(f"It points at: {fault['target_citation']}")
    lines.append(f"What is reported wrong: {fault.get('explanation') or ''}")
    if fault.get("cause"):
        lines.append(f"Cause recorded: {fault['cause']}")
    if fault.get("screen_note"):
        lines.append(
            f"IMPORTANT caution recorded about this fault (it may be doubtful): "
            f"{fault['screen_note']}")
    status = fault.get("history_status")
    lines.append(f"Law-history status of these words: {status or 'not looked up'}")
    if fault.get("introduced_date"):
        lines.append(f"Words entered the law on: {fault['introduced_date']}")
    return "\n".join(lines)


def prompt_l1(fault: dict, windows: list[dict]) -> str:
    excerpts = "\n\n".join(
        f"[excerpt {i+1}, matching cite: {w.get('cite')}]\n{w.get('snippet','')[:2500]}"
        for i, w in enumerate(windows[:MAX_WINDOWS])
    )
    return (
        "Screen one statutory-defect lead for a human lawyer. This is a screening step, not a "
        "legal conclusion.\n\n"
        "FAULT UNDER REVIEW\n" + _fault_block(fault) + "\n\n"
        "PASSAGE(S) FROM ONE COURT OPINION THAT CITE THIS PROVISION\n" + excerpts + "\n\n"
        "Answer in the structured fields:\n"
        "1. cite_matches_defect: does the citation reach the EXACT subdivision named above — "
        "not merely the section, and not a neighbouring subsection?\n"
        "2. quotes_defect: does the passage quote or paraphrase the faulty words themselves "
        "(the words in guillemets above, or the wrong cross-reference they point at)?\n"
        "3. applies: is that subdivision actually applied, quoted or discussed, so that the "
        "defect is genuinely in play? Citing the section as a whole is not in play.\n"
        "reason: one line, quoting the citing phrase verbatim."
    )


def prompt_l2(fault: dict, opinion_text: str, case_bits: dict) -> str:
    limit = config.llm_settings()["max_opinion_chars"]
    body = opinion_text if len(opinion_text) <= limit else (
        opinion_text[: limit // 2] + "\n\n[... opinion text truncated in the middle ...]\n\n"
        + opinion_text[-(limit // 2):])
    meta = (f"Case as recorded by CourtListener: {case_bits.get('case_name')} | "
            f"{case_bits.get('court')} | filed {case_bits.get('date_filed')}")
    return (
        "FAULT UNDER REVIEW\n" + _fault_block(fault) + "\n\n"
        + meta + "\n\n"
        "FULL OPINION TEXT\n" + body + "\n\n"
        "Questions to answer in the structured fields:\n"
        "1. noticed_defect: did the court notice any problem with this provision's wording "
        "(typo, wrong cross-reference, impossible condition, expired text, contradiction)?\n"
        "2. how_court_handled: ignored | worked_around | resolved_by_interpretation | "
        "decided_on_defect | n/a.\n"
        "3. was_flawed_language_material_to_holding, with a reason.\n"
        "4. outcome: who won, or what happened to the party, in one line.\n"
        "5. materiality: none | unlikely | possible | likely. Consider savings clauses, "
        "scrivener's-error and absurdity doctrines, lenity, and fair notice.\n"
        "6. evidence_quotes: up to 3 quotes, each ONE continuous span copied word for word from "
        "the opinion, under 25 words, no ellipses, no paraphrase, no ellipsis-joined fragments. "
        "A quote is checked character-by-character against the opinion and discarded if it does "
        "not appear.\n"
        "7. confidence: low | med | high.\n"
        "8. fault_looks_real, given the text and any caution recorded above, with a comment. "
        "If the basis recorded above is 'reading', the fault was found by machine reading and is "
        "NOT proved — say so plainly if it looks doubtful.\n"
        "If the court did not engage with the wording at all, say so: a lead with materiality "
        "'none' is a useful negative result, not a failure."
    )


def _candidates(conn, spec: FilterSpec, limit: int | None) -> list[dict]:
    where, params = build_fault_where(spec)
    lim = "" if limit is None else f" LIMIT {int(limit)}"
    sql = f"""
      SELECT fc.fault_id, fc.cluster_id, fc.opinion_id, fc.windows, fc.version_verified,
             f.citation, f.provision_id, f.family, f.kind, f.basis, f.severity,
             f.words, f.explanation, f.screen_note, f.cause, f.official_url,
             f.target_citation, h.introduced_date, h.history_status,
             c.case_name, c.court, c.court_id, c.date_filed, c.citation AS case_cite,
             o.plain_text
      FROM fault_cases fc
      JOIN faults f ON f.id = fc.fault_id
      LEFT JOIN fault_history h ON h.fault_id = f.id
      JOIN cases c ON c.cluster_id = fc.cluster_id
      JOIN opinions o ON o.opinion_id = fc.opinion_id
      LEFT JOIN leads l ON l.fault_id = fc.fault_id AND l.cluster_id = fc.cluster_id
      WHERE fc.subsection_hit = 1 AND fc.excluded_reason IS NULL
        AND ({where})
      ORDER BY f.id{lim}
    """
    return [dict(r) for r in conn.execute(sql, params)]


def run(spec: str | None = None, *, limit: int | None = None, tier: str = "both",
        yes: bool = False, batch: bool = False, allow_snippets: bool = False,
        verbose: bool = True) -> dict:
    llm = config.llm_settings()
    s_l1, s_l2 = llm["tier1_model"], llm["tier2_model"]
    conn = db.connect()
    db.init_db(conn)
    rows = _candidates(conn, FilterSpec.parse(spec), limit)
    if not rows:
        conn.close()
        return {"selected": 0, "note": "no confirmed candidates match"}

    # what still needs doing: a lead row created by find-cases is not a judgement, so only a
    # non-null l1_ok counts as done
    def _judged(row: dict) -> bool:
        got = conn.execute(
            "SELECT l1_ok FROM leads WHERE fault_id=? AND cluster_id=?",
            (row["fault_id"], row["cluster_id"])).fetchone()
        return got is not None and got["l1_ok"] is not None

    todo_l1 = [r for r in rows if not _judged(r)]
    needs_text = [r for r in todo_l1 if not r.get("plain_text")]
    if needs_text and not allow_snippets:
        # screening on a 120-char search snippet over-confirms: measured 3 of 4 died on the
        # full text. Require the opinion before spending anything on it.
        todo_l1 = [r for r in todo_l1 if r.get("plain_text")]
    todo_l2 = [r for r in todo_l1 if r.get("plain_text")]

    est_l1 = cost.estimate(s_l1, len(todo_l1),
                           sum(len(prompt_l1(r, json.loads(r["windows"] or "[]"))) + 400
                               for r in todo_l1) if todo_l1 else 0, 120)
    est_l2 = cost.estimate(s_l2, len(todo_l2),
                           sum(min(len(r["plain_text"]), llm["max_opinion_chars"]) + 1200
                               for r in todo_l2) if todo_l2 else 0, 800, batch=batch)

    plan = {"candidates": len(rows), "tier1_todo": len(todo_l1), "tier2_todo": len(todo_l2),
            "needs_hydrate": len(needs_text) if not allow_snippets else 0,
            "estimate_tier1": est_l1, "estimate_tier2": est_l2,
            "estimate_total_usd": round(est_l1["est_usd"] + est_l2["est_usd"], 4)}
    print(json.dumps(plan, indent=2))
    if plan.get("needs_hydrate"):
        print(f"  {plan['needs_hydrate']} candidate(s) have no opinion text yet — "
              f"run `lexifina hydrate` first (or pass --allow-snippets to screen on snippets)")
    if not yes:
        ans = input(f"Spend about ${plan['estimate_total_usd']:.2f}? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            conn.close()
            return {"aborted": True, "plan": plan}

    cl = ClaudeClient(stage="triage", verbose=verbose)
    if batch and not cl.supports_batch:
        print(f"  note: {cl.provider} has no Message Batches API; running tier 2 inline")
        batch = False
    plan["provider"] = cl.provider
    stats = {"tier1_run": 0, "tier1_pass": 0, "tier1_drop": 0, "tier2_run": 0,
             "quotes_verified": 0, "leads_kept": 0, "errors": 0, "spent_usd": 0.0}

    # ---------------- tier 1
    if tier in ("1", "both"):
        for r in todo_l1:
            windows = json.loads(r["windows"] or "[]")
            parsed, info = cl.structured(s_l1, SYSTEM_L1, prompt_l1(r, windows), TriageL1)
            stats["tier1_run"] += 1
            if parsed is None:
                stats["errors"] += 1
                continue
            ok = bool(parsed.applies)
            stats["tier1_pass" if ok else "tier1_drop"] += 1
            stats.setdefault("tier1_touch_defect", 0)
            if parsed.quotes_defect:
                stats["tier1_touch_defect"] += 1
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            conn.execute(
                """INSERT INTO leads(fault_id, cluster_id, l1_ok, l1_reason, l1_model,
                                     l1_usage_id, l1_json, status, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(fault_id, cluster_id) DO UPDATE SET
                     l1_ok=excluded.l1_ok, l1_reason=excluded.l1_reason,
                     l1_model=excluded.l1_model, l1_usage_id=excluded.l1_usage_id,
                     l1_json=excluded.l1_json,
                     status=excluded.status, updated_at=excluded.updated_at""",
                (r["fault_id"], r["cluster_id"], int(ok), parsed.reason, s_l1,
                 info.get("usage_id"), parsed.model_dump_json(),
                 "tier1_pass" if ok else "tier1_drop", now, now))
            if verbose and stats["tier1_run"] % 10 == 0:
                print(f"  tier1 {stats['tier1_run']}/{len(todo_l1)}  pass={stats['tier1_pass']}")

    # ---------------- tier 2
    if tier in ("2", "both"):
        passed = conn.execute(
            """SELECT l.fault_id, l.cluster_id FROM leads l WHERE l.l1_ok=1
               AND l.l2_json IS NULL AND l.status='tier1_pass'""").fetchall()
        keys = {(r["fault_id"], r["cluster_id"]) for r in passed}
        targets = [r for r in rows if (r["fault_id"], r["cluster_id"]) in keys and r.get("plain_text")]

        if batch and targets:
            items = [{"custom_id": f"{r['fault_id']}:{r['cluster_id']}",
                      "system": SYSTEM_L2,
                      "user": prompt_l2(r, r["plain_text"],
                                        {"case_name": r["case_name"], "court": r["court"],
                                         "date_filed": r["date_filed"]})}
                     for r in targets]
            bid = cl.batch_submit(s_l2, items, TriageL2)
            res = cl.batch_wait(bid)
            results = cl.batch_results(bid, TriageL2) if res.get("status") == "ended" else {}
            by_id = {f"{r['fault_id']}:{r['cluster_id']}": r for r in targets}
            for cid, out in results.items():
                if "parsed" not in out:
                    stats["errors"] += 1
                    continue
                _store_l2(conn, by_id[cid], out["parsed"], out["usage_id"], s_l2, stats)
        else:
            for r in targets:
                parsed, info = cl.structured(s_l2, SYSTEM_L2,
                                             prompt_l2(r, r["plain_text"],
                                                       {"case_name": r["case_name"],
                                                        "court": r["court"],
                                                        "date_filed": r["date_filed"]}),
                                             TriageL2)
                if parsed is None:
                    stats["errors"] += 1
                    continue
                _store_l2(conn, r, parsed, info.get("usage_id"), s_l2, stats)
                if verbose and stats["tier2_run"] % 5 == 0:
                    print(f"  tier2 {stats['tier2_run']}/{len(targets)} "
                          f"kept={stats['leads_kept']}")

    stats["spent_usd"] = round(cl.spent_usd, 4)
    stats["calls"] = cl.calls
    stats["totals"] = cost.totals(conn)["all_time"]
    conn.close()
    return stats


def _store_l2(conn, r: dict, l2: TriageL2, usage_id, model: str, stats: dict) -> None:
    text = r.get("plain_text") or ""
    results, n_verified = verify_quotes(text, l2.evidence_quotes)
    score = score_lead(l2, n_verified)
    keep = l2.materiality != "none" and n_verified > 0
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute(
        """UPDATE leads SET noticed_defect=?, how_court_handled=?, material_to_holding=?,
             material_reason=?, outcome=?, materiality=?, materiality_reason=?,
             evidence_quotes=?, quotes_verified=?, quotes_total=?, confidence=?,
             fault_looks_real=?, fault_real_reason=?, l2_model=?, l2_json=?, l2_usage_id=?,
             score=?, status=?, updated_at=?
           WHERE fault_id=? AND cluster_id=?""",
        (int(l2.noticed_defect), l2.how_court_handled,
         int(l2.was_flawed_language_material_to_holding), l2.material_reason, l2.outcome,
         l2.materiality, l2.materiality_reasoning,
         json.dumps(results, ensure_ascii=False), n_verified, len(results or []),
         l2.confidence, l2.fault_looks_real, l2.fault_comment, model,
         l2.model_dump_json(), usage_id, score, "tier2_done" if keep else "tier2_low",
         now, r["fault_id"], r["cluster_id"]))
    stats["tier2_run"] += 1
    stats["quotes_verified"] += n_verified
    if keep:
        stats["leads_kept"] += 1
