"""Law-history interpretation, including the two traps found on real rows.

A stub stands in for global-law so the branching is tested without network calls.
"""
from __future__ import annotations

from lexifina.stages.enrich import candidate_dates, interpret, same_provision

USC = "united-states/federal/usc/title-42/1395y.md"
CFR = "united-states/federal/cfr/title-42-part-0410/sec-0079.md"


class FakeLaw:
    """Answers provision_history from a dict: path -> [change, ...]."""

    def __init__(self, history=None, fail=False):
        self.history = history or {}
        self.fail = fail
        self.calls = []

    def call(self, tool, **kw):
        self.calls.append((tool, kw))
        if tool != "provision_history":
            raise AssertionError(f"unexpected tool {tool}")
        if self.fail:
            from lexifina.lawhistory.base import LawHistoryError

            raise LawHistoryError("boom")
        return {"structured": {"changes": self.history.get(kw["path"], [])}}


def phrase(change_path, date="2019-01-14", effect="added"):
    return {"in_force": date, "path": change_path, "effect": effect,
            "corpus": "united-states/federal/usc", "law": "placeholder"}


def hist(change_path, date="2019-01-14", kind="law", law="Pub. L. 115-1"):
    return {"in_force": date, "kind": kind, "law": law, "commit": "abc"}


# ------------------------------------------------------------- path matching
def test_same_provision_is_exact_and_case_insensitive():
    assert same_provision(USC, USC)
    assert same_provision(USC.upper(), USC)
    assert not same_provision(USC, CFR)
    assert not same_provision(None, USC)
    assert not same_provision(USC, None)


def test_candidates_split_own_from_elsewhere():
    structured = {"changes": [phrase(CFR), phrase(USC), phrase(USC, "2020-01-01")]}
    c = candidate_dates(structured, USC)
    assert len(c["own"]) == 2
    assert len(c["elsewhere"]) == 1
    assert [x["in_force"] for x in c["added"]] == ["2019-01-14", "2020-01-01"]  # sorted


# ------------------------------------------------------------- the decisions
def test_dated_when_a_law_confirms_on_that_day():
    law = FakeLaw({USC: [hist(USC)]})
    date, status, detail = interpret(law, {"changes": [phrase(USC)]}, USC)
    assert (date, status) == ("2019-01-14", "dated")
    assert detail["law"] == "Pub. L. 115-1"
    assert detail["confirmation"]["is_law"] is True


def test_edition_is_an_upper_bound_not_a_date():
    """The trap: '2018 edition of the US Code' looks exactly like an addition."""
    law = FakeLaw({USC: [hist(USC, kind="printing", law="2018 edition of the US Code")]})
    date, status, detail = interpret(law, {"changes": [phrase(USC)]}, USC)
    assert date is None and status == "dated_edition"
    assert detail["upper_bound"] == "2019-01-14"
    assert "upper bound" in detail["note"]


def test_uncredited_publisher_text_is_not_a_law():
    law = FakeLaw({CFR: [hist(CFR, kind="uncredited", law="Office of the Federal Register")]})
    date, status, _ = interpret(law, {"changes": [phrase(CFR)]}, CFR)
    assert date is None and status == "dated_edition"


def test_words_in_other_provisions_only_are_not_dated():
    """The trap: phrase_history searches the whole jurisdiction."""
    law = FakeLaw({USC: []})
    date, status, detail = interpret(law, {"changes": [phrase(CFR)]}, USC)
    assert date is None and status == "phrase_elsewhere"
    assert "other provisions" in detail["note"]
    assert law.calls == []          # no confirmation call was needed


def test_present_at_start_wins_over_a_later_addition():
    law = FakeLaw({USC: [hist(USC)]})
    changes = [phrase(USC, "2019-01-14"), phrase(USC, "2015-01-01", effect="present_at_start")]
    date, status, _ = interpret(law, {"changes": changes}, USC)
    assert date is None and status == "present_at_start"


def test_no_changes_anywhere_means_words_not_found():
    law = FakeLaw({})
    date, status, _ = interpret(law, {"changes": []}, USC)
    assert date is None and status == "words_not_found"


def test_unconfirmed_candidate_becomes_an_upper_bound():
    law = FakeLaw({USC: []})        # provision_history has no change on that day
    date, status, detail = interpret(law, {"changes": [phrase(USC)]}, USC)
    assert date is None and status == "dated_edition"
    assert "did not confirm" in detail["note"]


def test_confirmation_failure_is_handled_not_guessed():
    law = FakeLaw(fail=True)
    date, status, _ = interpret(law, {"changes": [phrase(USC)]}, USC)
    assert date is None and status == "dated_edition"


def test_first_confirmable_candidate_wins_when_earlier_ones_do_not():
    law = FakeLaw({USC: [hist(USC, "2020-01-01")]})
    changes = [phrase(USC, "2019-01-14"), phrase(USC, "2020-01-01")]
    date, status, _ = interpret(law, {"changes": changes}, USC)
    assert (date, status) == ("2020-01-01", "dated")


def test_removals_alone_do_not_date():
    law = FakeLaw({USC: []})
    date, status, _ = interpret(
        law, {"changes": [phrase(USC, effect="removed")]}, USC)
    assert date is None and status == "phrase_elsewhere"
