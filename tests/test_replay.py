from decimal import Decimal as D
import json

import pytest

from arcus_mm.core import Config, Features, Strategy
from arcus_mm.replay import replay
from test_safety import setup, qs


def test_trend_reverses_after_new_prices_and_shock_pauses():
    cfg, m, b, f = setup(shock_bps=1000)
    for i in range(1, 80):
        mid = 10000 + i * 2
        b.update(
            dict(
                bids=[[str(mid - 1), "1"]],
                asks=[[str(mid + 1), "1"]],
                lastSequenceId=i + 1,
            ),
            100 + i,
            True,
        )
        f.book(b, 100 + i)
    assert f.trend > cfg.strong_trend_bps
    for i in range(80, 180):
        mid = 10160 - (i - 80) * 3
        b.update(
            dict(
                bids=[[str(mid - 1), "1"]],
                asks=[[str(mid + 1), "1"]],
                lastSequenceId=i + 1,
            ),
            100 + i,
            True,
        )
        f.book(b, 100 + i)
    assert f.trend < -cfg.strong_trend_bps
    assert [q.side for q in qs(Strategy(cfg), m, b, f, now=279)] == ["SELL"]
    f.shock_until = 285
    assert not qs(Strategy(cfg), m, b, f, now=279)


def test_trading_bounds_and_size_minima():
    cfg, m, b, f = setup()
    m.lower, m.upper = D(9999), D(10001)
    assert not qs(Strategy(cfg), m, b, f)
    m.lower = m.upper = None
    m.min_size = D(1)
    assert not qs(Strategy(cfg), m, b, f)


def test_replay_is_deterministic_and_never_fills_on_the_quote_creation_print(tmp_path):
    tape = tmp_path / "tape.jsonl"
    market = dict(
        marketId=1,
        marketDisplayName="BTC-USD",
        tickSize="0.1",
        stepSize="0.00001",
        minOrderSize="0.0001",
        maxOrderSize="100",
        minOrderNotional="5",
        status="ONLINE",
    )
    rows = [
        dict(event="tape_metadata", elapsed=0, market=market, maker_bps=1.5),
        dict(
            event="tape_book",
            elapsed=0,
            contents=dict(
                bids=[["9999", "1"]], asks=[["10001", "1"]], lastSequenceId=1
            ),
        ),
        dict(
            event="tape_trade",
            elapsed=0,
            contents=dict(tradeId="a", price="9990", size="10"),
        ),
        dict(
            event="tape_trade",
            elapsed=0.01,
            contents=dict(tradeId="b", price="9990", size="10"),
        ),
        dict(
            event="tape_book",
            elapsed=1,
            contents=dict(
                bids=[["9999", "1"]], asks=[["10001", "1"]], lastSequenceId=2
            ),
        ),
    ]
    tape.write_text("\n".join(json.dumps(r) for r in rows))
    cfg = Config(warmup_seconds=0)
    result = replay(tape, cfg)
    assert result == replay(tape, cfg)
    assert result["fills"] == 0  # at creation/within simulated 75ms latency
    rows[3]["elapsed"] = 0.2
    tape.write_text("\n".join(json.dumps(r) for r in rows))
    assert replay(tape, cfg)["fills"] == 1


def test_replay_rejects_out_of_order_time(tmp_path):
    tape = tmp_path / "tape.jsonl"
    tape.write_text(
        json.dumps(dict(event="tape_trade", elapsed=-1, contents={})) + "\n"
    )
    with pytest.raises(ValueError, match="monotonic"):
        replay(tape, Config())
