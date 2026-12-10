"""Stage 0 — doctor: prove the environment before spending anything."""
from __future__ import annotations

import json
import platform
import sys

from .. import config, db
from ..lawhistory import get_law
from ..lawhistory.base import LawHistoryError


def _mask(v: str | None) -> str:
    if not v:
        return "missing"
    return f"set ({v[:6]}…{len(v)} chars)"


def run(*, live: bool = True) -> dict:
    out: dict = {"checks": [], "ok": True}

    def check(name: str, ok: bool, detail: str, fatal: bool = False) -> None:
        out["checks"].append({"name": name, "ok": ok, "detail": detail, "fatal": fatal})
        if not ok and fatal:
            out["ok"] = False

    # environment
    check("python", sys.version_info >= (3, 11), sys.version.split()[0], fatal=True)
    check("platform", True, f"{platform.system()} {platform.machine()} {platform.release()}")
    check("ANTHROPIC_API_KEY", bool(config.anthropic_key()), _mask(config.anthropic_key()))
    check("COURTLISTENER_TOKEN", bool(config.courtlistener_token()), _mask(config.courtlistener_token()))

    # dataset / database
    conn = db.connect()
    db.init_db(conn)
    commit = db.get_meta(conn, "dataset_commit")
    rows = conn.execute("SELECT COUNT(*) FROM faults").fetchone()[0]
    check("dataset ingested", rows > 0,
          f"{rows:,} faults, commit {(commit or 'none')[:12]}" if rows else "run `ingest` first")
    if rows:
        by_corpus = dict(conn.execute(
            "SELECT corpus, COUNT(*) FROM faults GROUP BY corpus ORDER BY 2 DESC").fetchall())
        out["faults_by_corpus"] = by_corpus
        hist = dict(conn.execute(
            "SELECT COALESCE(h.history_status,'(not enriched)'), COUNT(*) FROM faults f "
            "LEFT JOIN fault_history h ON h.fault_id=f.id GROUP BY 1").fetchall())
        out["history_status"] = hist
    out["prices_as_of"] = config.load_prices().get("as_of")
    _llm = config.llm_settings()
    out["model_ids"] = {"provider": _llm["provider"], "tier1": _llm["tier1_model"],
                        "tier2": _llm["tier2_model"]}
    out["spend_to_date_usd"] = round(conn.execute(
        "SELECT COALESCE(SUM(cost_usd),0) FROM usage").fetchone()[0], 4)
    conn.close()

    # law history
    if live:
        try:
            law = get_law(verbose=False)
            tools = law.tools()
            names = sorted(t["name"] for t in tools)
            check("global-law reachable", True,
                  f"{len(tools)} tools via {law.name}: {', '.join(names[:6])}…")
            j = law.list_jurisdictions("united-states")
            text = j.get("text", "")
            fed = [ln.strip("- ").split(":")[0] for ln in text.splitlines()
                   if "united-states/federal/" in ln]
            detail = ", ".join(fed) if fed else "no federal corpora named"
            check("US coverage", bool(fed), detail)
            out["us_coverage_text"] = text[:4000]
            out["law_bucket"] = law.stats()
            law.close()
        except (LawHistoryError, Exception) as exc:  # noqa: BLE001
            check("global-law reachable", False, str(exc)[:300])

        # CourtListener
        from ..courtlistener import CLQuotaExhausted, CourtListener

        try:
            cl = CourtListener(verbose=False)
            if cl.token:
                usage = cl.usage()
                out["courtlistener_usage"] = usage
                check("CourtListener auth", True, "token accepted, limits read from /api-usage/")
            else:
                check("CourtListener auth", False, "no token: search will be anonymous and very limited")
            out["cl_bucket"] = cl.stats()
            cl.close()
        except CLQuotaExhausted as exc:
            check("CourtListener auth", False, str(exc)[:300])
        except Exception as exc:  # noqa: BLE001
            check("CourtListener", False, str(exc)[:300])

        # Anthropic
        if config.anthropic_key():
            try:
                import anthropic

                llm = config.llm_settings()
                client = anthropic.Anthropic(api_key=config.anthropic_key(),
                                             base_url=llm.get("base_url") or None)
                if llm["provider"] == "anthropic":
                    ids = [m.id for m in client.models.list(limit=100).data]
                    want = [llm["tier1_model"], llm["tier2_model"]]
                    present = {w: any(w in i for i in ids) for w in want}
                    check("LLM auth", True, f"anthropic, {len(ids)} models visible")
                    check("model ids visible", all(present.values()),
                          f"{present} — sample: {', '.join(ids[:8])}")
                    out["llm_models"] = ids[:60]
                else:
                    # vendors that mimic the Anthropic API have no /v1/models; prove auth
                    # with the smallest possible real call
                    m = client.messages.create(
                        model=llm["tier1_model"], max_tokens=8,
                        messages=[{"role": "user", "content": "reply with the word ok"}])
                    check("LLM auth", True,
                          f"{llm['provider']} at {llm.get('base_url')} — model {m.model}, "
                          f"{m.usage.input_tokens}+{m.usage.output_tokens} tokens")
                    check("structured mode", True,
                          f"{llm['structured_mode']} (batch tier: "
                          f"{'yes' if llm.get('supports_batch') else 'no'})")
                    out["llm_models"] = [llm["tier1_model"], llm["tier2_model"]]
            except Exception as exc:  # noqa: BLE001
                check("LLM auth", False, str(exc)[:300])
        else:
            check("LLM auth", False, "ANTHROPIC_API_KEY not set")

    return out


def print_report(out: dict) -> None:
    print("=" * 78)
    print("DOCTOR")
    print("=" * 78)
    for c in out["checks"]:
        mark = "ok  " if c["ok"] else ("FAIL" if c["fatal"] else "warn")
        print(f"[{mark}] {c['name']:<24} {c['detail']}")
    for key in ("faults_by_corpus", "history_status", "model_ids", "prices_as_of",
                "spend_to_date_usd", "law_bucket", "cl_bucket"):
        if key in out:
            print(f"\n{key}: {json.dumps(out[key], ensure_ascii=False)}")
    if out.get("courtlistener_usage"):
        print("\nCourtListener /api-usage/ (live):")
        print(json.dumps(out["courtlistener_usage"], indent=2)[:2500])
