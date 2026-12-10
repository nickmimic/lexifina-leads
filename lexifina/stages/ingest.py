"""Stage 1 — ingest: download the pinned dataset and load every fault into SQLite."""
from __future__ import annotations

import csv
import hashlib
import sqlite3
import subprocess
import time
from pathlib import Path

from .. import config, db
from ..corpus import parse_provision

COLUMNS = [
    "id", "family", "kind", "basis", "citation", "provision_id", "official_url", "words",
    "target_citation", "target_id", "explanation", "severity", "source", "where", "cause",
    "shape", "in_force", "lean_decl", "lean_file", "screen_note", "featured",
]


def _raw_url(commit: str, name: str) -> str:
    s = config.load_settings()["dataset"]
    return f"{s['raw_base']}/lexifina/lean-us-law/{commit}/results/{name}"


def _download(name: str, dest: Path, commit: str, *, force: bool = False) -> Path:
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not force:
        return dest
    url = _raw_url(commit, name)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=300) as r:
        if r.status_code == 404:
            raise FileNotFoundError(f"{url} -> 404")
        r.raise_for_status()
        with open(tmp, "wb") as fh:
            fh.writelines(r.iter_bytes(1 << 16))
    tmp.replace(dest)
    return dest


def fetch_dataset(commit: str, *, force: bool = False) -> tuple[Path, str]:
    """Prefer faults.sqlite; fall back to faults.csv; last resort a shallow clone."""
    d = config.DATASET_DIR / commit[:12]
    d.mkdir(parents=True, exist_ok=True)

    for name in ("faults.sqlite",):
        try:
            p = _download(name, d / name, commit, force=force)
            if p.stat().st_size > 1_000_000:
                # a real sqlite file, not an LFS pointer
                with open(p, "rb") as fh:
                    head = fh.read(16)
                if head.startswith(b"SQLite format 3"):
                    return p, "sqlite"
        except Exception as exc:  # noqa: BLE001 - any failure means: try the next source
            print(f"  faults.sqlite unavailable ({exc}); trying faults.csv")

    for name in ("faults.csv",):
        try:
            p = _download(name, d / name, commit, force=force)
            if p.stat().st_size > 10_000 and b"version https://git-lfs" not in p.read_bytes()[:200]:
                return p, "csv"
        except Exception as exc:  # noqa: BLE001
            print(f"  faults.csv unavailable ({exc}); trying a shallow clone")

    target = d / "repo"
    if not target.exists():
        subprocess.run(
            ["git", "clone", "--depth", "1", "https://github.com/lexifina/lean-us-law", str(target)],
            check=True,
        )
    subprocess.run(["git", "-C", str(target), "fetch", "--depth", "1", "origin", commit], check=True)
    subprocess.run(["git", "-C", str(target), "checkout", commit], check=True)
    return target / "results" / "faults.csv", "csv"


def _iter_rows_from_sqlite(path: Path) -> list[dict]:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("SELECT * FROM faults")]
    conn.close()
    return rows


def _iter_rows_from_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _coerce(row: dict) -> dict:
    def b(v):
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, int):
            return v
        s = str(v).strip().lower()
        return 1 if s in ("true", "1", "t", "yes") else 0

    return {
        "id": row.get("id"),
        "family": row.get("family"),
        "kind": row.get("kind"),
        "basis": row.get("basis"),
        "citation": row.get("citation"),
        "provision_id": row.get("provision_id"),
        "official_url": row.get("official_url"),
        "words": row.get("words"),
        "target_citation": row.get("target_citation"),
        "target_id": row.get("target_id"),
        "explanation": row.get("explanation"),
        "severity": row.get("severity") or None,
        "source": row.get("source"),
        "where_": row.get("where") or None,
        "cause": row.get("cause") or None,
        "shape": row.get("shape") or None,
        "in_force": b(row.get("in_force")),
        "lean_decl": row.get("lean_decl"),
        "lean_file": row.get("lean_file"),
        "screen_note": row.get("screen_note") or None,
        "featured": b(row.get("featured")),
    }


def run(commit: str | None = None, *, force: bool = False) -> dict:
    commit = commit or config.dataset_commit()
    settings = config.load_settings()
    corpus_map = settings["corpus_map"]

    print(f"dataset commit: {commit}")
    path, kind = fetch_dataset(commit, force=force)
    size = path.stat().st_size
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    print(f"source: {path.name} ({kind}, {size:,} bytes, sha256:{digest})")

    rows = _iter_rows_from_sqlite(path) if kind == "sqlite" else _iter_rows_from_csv(path)
    print(f"rows read: {len(rows):,}")

    conn = db.connect()
    db.init_db(conn)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    payload = []
    for r in rows:
        c = _coerce(r)
        prov = parse_provision(c["provision_id"], corpus_map)
        payload.append((
            c["id"], c["family"], c["kind"], c["basis"], c["citation"], c["provision_id"],
            c["official_url"], c["words"], c["target_citation"], c["target_id"],
            c["explanation"], c["severity"], c["source"], c["where_"], c["cause"], c["shape"],
            c["in_force"], c["lean_decl"], c["lean_file"], c["screen_note"], c["featured"],
            prov.corpus, commit, now,
        ))

    conn.execute("BEGIN")
    conn.executemany(
        """INSERT OR REPLACE INTO faults
           (id, family, kind, basis, citation, provision_id, official_url, words,
            target_citation, target_id, explanation, severity, source, where_, cause, shape,
            in_force, lean_decl, lean_file, screen_note, featured, corpus, dataset_commit, ingested_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        payload,
    )
    conn.execute("COMMIT")
    db.set_meta(conn, "dataset_commit", commit)
    db.set_meta(conn, "dataset_source", f"{path.name}:{digest}")
    db.set_meta(conn, "dataset_rows", len(payload))
    db.set_meta(conn, "ingested_at", now)

    stats = {
        "rows": len(payload),
        "commit": commit,
        "source": kind,
        "by_corpus": {r["corpus"]: r["n"] for r in conn.execute(
            "SELECT corpus, COUNT(*) n FROM faults GROUP BY corpus ORDER BY n DESC")},
        "by_basis": {r["basis"]: r["n"] for r in conn.execute(
            "SELECT basis, COUNT(*) n FROM faults GROUP BY basis ORDER BY n DESC")},
        "by_family": {r["family"]: r["n"] for r in conn.execute(
            "SELECT family, COUNT(*) n FROM faults GROUP BY family ORDER BY n DESC")},
        "in_force": dict(conn.execute(
            "SELECT in_force, COUNT(*) FROM faults GROUP BY in_force").fetchall()),
        "distinct_provisions": conn.execute(
            "SELECT COUNT(DISTINCT provision_id) FROM faults").fetchone()[0],
    }
    conn.close()
    return stats
