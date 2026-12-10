"""SQLite schema and access helpers.

Everything that costs money or quota is cached here, keyed by a hash of the request,
so a re-run never repeats a paid call.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from .config import db_path

SCHEMA_VERSION = 1

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS faults (
  id TEXT PRIMARY KEY,
  family TEXT, kind TEXT, basis TEXT, citation TEXT,
  provision_id TEXT, official_url TEXT, words TEXT,
  target_citation TEXT, target_id TEXT, explanation TEXT,
  severity TEXT, source TEXT, where_ TEXT, cause TEXT, shape TEXT,
  in_force INTEGER, lean_decl TEXT, lean_file TEXT, screen_note TEXT,
  featured INTEGER,
  corpus TEXT, dataset_commit TEXT, ingested_at TEXT
);
CREATE INDEX IF NOT EXISTS f_family ON faults(family);
CREATE INDEX IF NOT EXISTS f_kind ON faults(kind);
CREATE INDEX IF NOT EXISTS f_basis ON faults(basis);
CREATE INDEX IF NOT EXISTS f_corpus ON faults(corpus);
CREATE INDEX IF NOT EXISTS f_prov ON faults(provision_id);
CREATE INDEX IF NOT EXISTS f_force ON faults(in_force);

-- Law-history result per fault. history_status is never a guess:
--   dated | present_at_start_before_record | unsupported_corpus | not_found | error
CREATE TABLE IF NOT EXISTS fault_history (
  fault_id TEXT PRIMARY KEY,
  provision_path TEXT,
  introduced_date TEXT,
  history_status TEXT NOT NULL,
  method TEXT,
  detail TEXT,
  looked_up_at TEXT
);

-- Raw cache of global-law MCP calls.
CREATE TABLE IF NOT EXISTS law_cache (
  k TEXT PRIMARY KEY,
  tool TEXT NOT NULL,
  args TEXT NOT NULL,
  response TEXT,
  status TEXT NOT NULL,
  http_status INTEGER,
  elapsed_ms INTEGER,
  fetched_at TEXT NOT NULL
);

-- Raw cache of CourtListener HTTP GETs (search + object endpoints).
CREATE TABLE IF NOT EXISTS cl_cache (
  k TEXT PRIMARY KEY,
  url TEXT NOT NULL,
  status TEXT NOT NULL,
  http_status INTEGER,
  body TEXT,
  fetched_at TEXT NOT NULL
);

-- One row per (fault, variant) search so recall can be measured per variant.
CREATE TABLE IF NOT EXISTS searches (
  fault_id TEXT NOT NULL,
  variant TEXT NOT NULL,
  query TEXT NOT NULL,
  cache_key TEXT,
  result_count INTEGER,
  status TEXT,
  ran_at TEXT,
  PRIMARY KEY (fault_id, variant)
);

CREATE TABLE IF NOT EXISTS cases (
  cluster_id INTEGER PRIMARY KEY,
  case_name TEXT, case_name_full TEXT, court TEXT, court_id TEXT,
  date_filed TEXT, citation TEXT, absolute_url TEXT, docket_number TEXT,
  status TEXT, suit_nature TEXT, raw TEXT, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS c_date ON cases(date_filed);
CREATE INDEX IF NOT EXISTS c_court ON cases(court_id);

CREATE TABLE IF NOT EXISTS opinions (
  opinion_id INTEGER PRIMARY KEY,
  cluster_id INTEGER,
  kind TEXT, author TEXT,
  plain_text TEXT, char_count INTEGER, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS o_cluster ON opinions(cluster_id);

-- Fault x opinion join, after the subsection check and the date filter.
CREATE TABLE IF NOT EXISTS fault_cases (
  fault_id TEXT NOT NULL,
  cluster_id INTEGER NOT NULL,
  opinion_id INTEGER NOT NULL,
  variant TEXT,
  subsection_hit INTEGER NOT NULL DEFAULT 0,
  matched_cite TEXT,
  windows TEXT,
  case_type TEXT,
  excluded_reason TEXT,
  version_verified INTEGER NOT NULL DEFAULT 0,
  created_at TEXT,
  PRIMARY KEY (fault_id, opinion_id)
);
CREATE INDEX IF NOT EXISTS fc_fault ON fault_cases(fault_id);
CREATE INDEX IF NOT EXISTS fc_cluster ON fault_cases(cluster_id);

CREATE TABLE IF NOT EXISTS leads (
  fault_id TEXT NOT NULL,
  cluster_id INTEGER NOT NULL,
  l1_ok INTEGER, l1_reason TEXT, l1_model TEXT, l1_usage_id INTEGER, l1_json TEXT,
  noticed_defect INTEGER, how_court_handled TEXT, material_to_holding INTEGER,
  material_reason TEXT, outcome TEXT, materiality TEXT, materiality_reason TEXT,
  evidence_quotes TEXT, quotes_verified INTEGER, quotes_total INTEGER,
  confidence TEXT, fault_looks_real TEXT, fault_real_reason TEXT,
  l2_model TEXT, l2_json TEXT, l2_usage_id INTEGER,
  score REAL, status TEXT NOT NULL DEFAULT 'new',
  created_at TEXT, updated_at TEXT,
  PRIMARY KEY (fault_id, cluster_id)
);
CREATE INDEX IF NOT EXISTS l_materiality ON leads(materiality);
CREATE INDEX IF NOT EXISTS l_conf ON leads(confidence);

-- Every paid API response lands here: the cost panel reads only this table.
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  stage TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0,
  cache_read_tokens INTEGER DEFAULT 0,
  cache_write_tokens INTEGER DEFAULT 0,
  batch INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  request_id TEXT,
  run_id TEXT,
  meta TEXT
);
CREATE INDEX IF NOT EXISTS u_stage ON usage(stage);
CREATE INDEX IF NOT EXISTS u_ts ON usage(ts);

CREATE TABLE IF NOT EXISTS reviews (
  fault_id TEXT NOT NULL,
  cluster_id INTEGER NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  updated_at TEXT,
  PRIMARY KEY (fault_id, cluster_id)
);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  stage TEXT NOT NULL,
  spec TEXT,
  started TEXT,
  finished TEXT,
  stats TEXT,
  status TEXT
);

-- Persisted token buckets so a restart cannot burst a service's quota.
CREATE TABLE IF NOT EXISTS buckets (
  name TEXT PRIMARY KEY,
  events TEXT NOT NULL,
  day TEXT,
  day_count INTEGER NOT NULL DEFAULT 0
);
"""


def connect(path=None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or db_path()), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def cursor() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    # additive migrations for databases created by earlier builds
    _ensure_column(conn, "fault_cases", "case_type", "TEXT")
    _ensure_column(conn, "leads", "l1_json", "TEXT")
    _ensure_column(conn, "faults", "corpus", "TEXT")
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )


def get_meta(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))
