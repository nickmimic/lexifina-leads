"""Run the whole lead queue in order, resuming across CourtListener quota windows.

Start it and walk away: one process, so a second CourtListener client can never race the same
token bucket. Each stage is retried after a pause when it reports a quota stop, and the run stops
cleanly when the day's budget is gone — the queue is resumable, so re-running costs nothing.

    python scripts/queue.py            # today's budget
    python scripts/queue.py --limit 20 # a smaller bite

Requires a slice file (see `lexifina sample`); falls back to the first faults in the database.
"""
from __future__ import annotations

import json
import pathlib
import sqlite3
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
PY = sys.executable
DB = ROOT / "data" / "leads.sqlite"
SLICE = ROOT / "data" / "slice-targeted.txt"


def stage(args: list[str], *, tries: int = 3, pause: int = 200) -> dict:
    """Run one CLI stage, retrying while it reports a quota stop or crashes."""
    out: dict = {}
    for attempt in range(1, tries + 1):
        log = subprocess.run([PY, "-m", "lexifina", *args], cwd=ROOT,
                             capture_output=True, text=True, check=False)
        text = log.stdout + log.stderr
        try:  # the stages print their JSON summary as the last block
            out = json.loads(text[text.rindex("{\n"):])
        except (ValueError, json.JSONDecodeError):
            out = {"stdout": text[-800:]}
        brief = {k: v for k, v in out.items() if not k.startswith("estimate_")}
        print(f"[{time.strftime('%H:%M:%S')}] {' '.join(args[:2])} "
              f"attempt {attempt}: {json.dumps(brief)[:300]}", flush=True)
        crashed = log.returncode not in (0, None) and not out.get("quota_stop")
        if not out.get("quota_stop") and not crashed:
            return out
        if crashed:
            print(f"    stage crashed (exit {log.returncode}); pausing {pause}s", flush=True)
        if attempt < tries:
            print(f"    quota stop; waiting {pause}s", flush=True)
            time.sleep(pause)
    return out


def requests_left() -> int | None:
    """The day's remaining CourtListener requests, from the persisted bucket."""
    try:
        conn = sqlite3.connect(DB)
        row = conn.execute("SELECT day_count FROM buckets WHERE name='courtlistener'").fetchone()
        conn.close()
        return None if row is None else max(0, 125 - row[0])
    except (sqlite3.Error, OSError):
        return None


def main() -> int:
    started = time.time()
    summary: dict = {"steps": []}

    # 1. finish anything already waiting for full text, then the strong tier
    summary["steps"].append({"hydrate": stage(["hydrate", "--limit", "20"])})
    summary["steps"].append({"tier2": stage(["triage", "--tier", "2", "--yes"])})

    # 2. spend what is left of the day finding new candidates
    ids = SLICE.read_text().strip() if SLICE.exists() else ""
    left = requests_left()
    print(f"requests left today: {left}", flush=True)
    if ids and (left is None or left > 3):
        summary["steps"].append({"find": stage(
            ["find-cases", "--filter", f"fault_id={ids}", "--snippets",
             "--limit", "60", "--budget", str(min(left or 60, 60))], tries=2)})
        # 3. confirm on full text, then screen, then judge
        summary["steps"].append({"hydrate2": stage(["hydrate", "--limit", "40"])})
        summary["steps"].append({"tier1": stage(["triage", "--tier", "1", "--yes"])})
        summary["steps"].append({"hydrate3": stage(["hydrate", "--limit", "40"])})
        summary["steps"].append({"tier2b": stage(["triage", "--tier", "2", "--yes"])})

    # 4. export the ranked list and the defensible examples separately
    summary["steps"].append({"report": stage(["report"])})
    summary["steps"].append({"showcase": stage(["report", "--showcase"])})
    summary["elapsed_min"] = round((time.time() - started) / 60, 1)
    print("SUMMARY " + json.dumps(summary)[:1500], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
