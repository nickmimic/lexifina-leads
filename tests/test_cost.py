"""Cost accounting against the price table, including batch and long-context rates."""
from __future__ import annotations

import pytest

from lexifina import cost


def test_haiku_rates_match_the_published_table():
    r = cost.model_price("claude-haiku-5-5")
    assert (r["input"], r["output"]) == (0.10, 0.50)
    assert (r["cache_read"], r["cache_write"]) == (0.01, 0.125)


def test_sonnet_and_opus_rates():
    s = cost.model_price("claude-sonnet-5-5")
    assert (s["input"], s["output"]) == (2.00, 10.00)
    o = cost.model_price("claude-opus-5-5")
    assert (o["input"], o["output"]) == (4.00, 20.00)


def test_batch_is_half_price():
    std = cost.model_price("claude-sonnet-5-5")
    bat = cost.model_price("claude-sonnet-5-5", batch=True)
    assert bat["input"] == pytest.approx(std["input"] / 2)
    assert bat["output"] == pytest.approx(std["output"] / 2)


def test_long_context_rate_applies_over_the_threshold():
    small = cost.model_price("claude-haiku-5-5", input_tokens=50_000)
    big = cost.model_price("claude-haiku-5-5", input_tokens=150_000)
    assert small["input"] == 0.10
    assert big["input"] == 0.50


def test_cost_of_a_response():
    u = {"input_tokens": 1_000_000, "output_tokens": 0,
         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    # 1M input crosses Haiku's 100K long-context threshold, so the higher rate applies
    assert cost.cost_of(u, "claude-sonnet-5-5") == pytest.approx(2.00)
    assert cost.cost_of(u, "claude-haiku-5-5") == pytest.approx(0.50)
    u2 = {"input_tokens": 0, "output_tokens": 1_000_000}
    assert cost.cost_of(u2, "claude-haiku-5-5") == pytest.approx(0.50)


def test_cost_of_counts_cache_tokens_separately():
    u = {"input_tokens": 0, "output_tokens": 0,
         "cache_read_input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000}
    assert cost.cost_of(u, "claude-sonnet-5-5") == pytest.approx(0.10 + 2.50)


def test_normalise_usage_accepts_dicts_and_objects():
    class U:
        input_tokens = 10
        output_tokens = 5
        cache_read_input_tokens = None
        cache_creation_input_tokens = 3

    assert cost.normalise_usage(U()) == {
        "input_tokens": 10, "output_tokens": 5,
        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 3}
    assert cost.normalise_usage({"input_tokens": 1})["input_tokens"] == 1


def test_record_writes_one_usage_row(tmp_path, monkeypatch):
    from lexifina import db

    conn = db.connect(tmp_path / "t.sqlite")
    db.init_db(conn)
    uid, usd = cost.record("triage", "claude-haiku-5-5",
                           {"input_tokens": 2_000_000, "output_tokens": 0}, conn=conn)
    assert usd == pytest.approx(1.00)  # 2M input tokens at the long-context rate of $0.50/M
    row = conn.execute("SELECT * FROM usage WHERE id=?", (uid,)).fetchone()
    assert row["stage"] == "triage" and row["input_tokens"] == 2_000_000
    assert row["batch"] == 0
    conn.close()


def test_totals_split_by_stage_and_model(tmp_path):
    from lexifina import db

    conn = db.connect(tmp_path / "t.sqlite")
    db.init_db(conn)
    cost.record("triage", "claude-haiku-5-5", {"input_tokens": 100_000}, conn=conn)
    cost.record("triage", "claude-sonnet-5-5", {"input_tokens": 1_000_000}, conn=conn)
    cost.record("reverse", "claude-haiku-5-5", {"output_tokens": 1_000_000}, conn=conn)
    t = cost.totals(conn)
    # 0.01 (standard) + 2.00 + 0.50
    assert t["all_time"]["usd"] == pytest.approx(2.51)
    stages = {(r["stage"], r["model"]) for r in t["by_stage_model"]}
    assert ("triage", "claude-haiku-5-5") in stages
    assert len(t["by_stage_model"]) == 3
    conn.close()


def test_estimate_scales_with_calls_and_warns_over_threshold():
    e = cost.estimate("claude-sonnet-5-5", 100, input_chars=4_000_000, output_tokens=800)
    assert e["est_input_tokens"] == 100 * 1_000_000
    # 100M input tokens at $2/Mtok = $200, plus output
    assert e["est_usd"] > 200
    assert e["soft_warning"] is True
    assert e["prices_as_of"]


def test_estimate_small_run_is_cheap():
    e = cost.estimate("claude-haiku-5-5", 200, input_chars=1600, output_tokens=120)
    assert e["est_usd"] < 0.05
    assert e["soft_warning"] is False


def test_unknown_model_is_an_error():
    with pytest.raises(KeyError):
        cost.model_price("claude-made-up")
