"""Filter-spec parsing and the SQL it produces."""
from __future__ import annotations

import pytest

from lexifina import db
from lexifina.filters import FilterError, FilterSpec, build_fault_where, count_sql, select_sql
from lexifina.views import build_case_where, court_level


@pytest.fixture()
def conn(tmp_path):
    c = db.connect(tmp_path / "t.sqlite")
    db.init_db(c)
    rows = [
        ("a1", "reference", "danglingRef", "proved", "high", "usc", 1, "", "42 U.S.C. 1"),
        ("a2", "wording", "wrongWord", "reading", "", "cfr", 1, "", "1 CFR 1.1"),
        ("a3", "logic", "contradiction", "reading", "low", "usc", 0, "doubtful", "42 U.S.C. 2"),
    ]
    for fid, fam, kind, basis, sev, corpus, force, note, cit in rows:
        c.execute(
            "INSERT INTO faults(id, family, kind, basis, severity, corpus, in_force,"
            " screen_note, citation, words, explanation, provision_id, dataset_commit)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, fam, kind, basis, sev, corpus, force, note, cit, "words here",
             "explanation text", "/us/x", "c0ffee"))
    c.execute("INSERT INTO fault_history(fault_id, history_status, introduced_date)"
              " VALUES ('a1','dated','2001-01-01')")
    yield c
    c.close()


def ids(conn, spec):
    where, params = build_fault_where(FilterSpec.parse(spec))
    return sorted(r["id"] for r in conn.execute(select_sql(where, limit=-1), params))


def test_empty_filter_matches_everything(conn):
    assert ids(conn, None) == ["a1", "a2", "a3"]
    where, params = build_fault_where(FilterSpec.parse(""))
    assert count_sql(where) and conn.execute(count_sql(where), params).fetchone()["n"] == 3


def test_single_and_list_values(conn):
    assert ids(conn, "corpus=usc") == ["a1", "a3"]
    assert ids(conn, "corpus=usc,cfr") == ["a1", "a2", "a3"]
    assert ids(conn, "family=wording") == ["a2"]


def test_boolean_filters(conn):
    assert ids(conn, "in_force=true") == ["a1", "a2"]
    assert ids(conn, "in_force=false") == ["a3"]


def test_has_screen_note(conn):
    assert ids(conn, "has_screen_note=true") == ["a3"]
    assert ids(conn, "has_screen_note=false") == ["a1", "a2"]


def test_free_text_searches_words_and_explanation(conn):
    assert ids(conn, "q=words") == ["a1", "a2", "a3"]
    assert ids(conn, "q=nothing-matches") == []


def test_history_status_join(conn):
    assert ids(conn, "history_status=dated") == ["a1"]
    assert ids(conn, "history_status=null") == ["a2", "a3"]


def test_combined_spec_is_anded(conn):
    assert ids(conn, "in_force=true;corpus=usc") == ["a1"]
    assert ids(conn, "in_force=true;corpus=usc;basis=proved") == ["a1"]
    assert ids(conn, "in_force=true;corpus=cfr;basis=proved") == []


def test_unknown_key_and_bad_boolean_raise():
    with pytest.raises(FilterError):
        FilterSpec.parse("nonsense=1")
    with pytest.raises(FilterError):
        build_fault_where(FilterSpec.parse("in_force=maybe"))
    with pytest.raises(FilterError):
        FilterSpec.parse("no_equals_sign")


def test_case_where_composes_fault_and_case_filters():
    where, params = build_case_where("family=wording", materialities=["possible"],
                                     noticed_defect=True, date_from="2000-01-01")
    assert "f.family IN (?)" in where
    assert "l.materiality IN (?)" in where
    assert "l.noticed_defect = ?" in where
    assert "c.date_filed >= ?" in where
    assert sorted(map(str, params)) == sorted(["wording", "possible", "1", "2000-01-01"])


def test_court_level_mapping():
    assert court_level("scotus") == "supreme"
    assert court_level("ca9") == "appellate"
    assert court_level("cadc") == "appellate"
    assert court_level("nysd") == "other"      # a district court id without a hint
    assert court_level("ca5-district") == "district"
    assert court_level("bap9") == "bankruptcy"
    assert court_level("tax") == "special"
    assert court_level(None, "United States Court of Appeals for the Ninth Circuit") == "appellate"
    assert court_level("xyz", "Some District Court") == "district"


def test_showcase_filter_is_defensible_only():
    """The showcase clause demands the court engaged, a verified quote, and possible+ materiality."""
    where, params = build_case_where(None, showcase=True)
    assert "l.noticed_defect = 1" in where
    assert "COALESCE(l.quotes_verified,0) >= 1" in where
    assert "'possible','likely'" in where
    assert "l.fault_looks_real = 1" in where
    assert params == []


def test_showcase_and_materiality_filters_compose():
    where, params = build_case_where(None, showcase=True, materialities=["likely"])
    assert "l.noticed_defect = 1" in where and "l.materiality IN (?)" in where
    assert params == ["likely"]
