from derive_metrics import daily_interval, metrics


def test_short_history():
    assert daily_interval([5] * 13) is None


def test_weekly_periodicity():
    result = daily_interval([1, 2, 3, 4, 5, 6, 7] * 3)
    assert result["lower_95"] == result["upper_95"] == 4


def test_missing_mark():
    status = {
        "positions": [],
        "config": {"paper_capital": 100},
        "totals": {"open_trades": 1},
    }
    points = [{"timestamp": i, "equity": e} for i, e in enumerate([100, None, 75])]
    result = metrics(status, points)
    assert result["max_observed_drawdown_fraction"] == 0.25
    assert not result["drawdown_complete"]
    assert result["profit_factor"] is None
