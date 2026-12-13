import math, random, statistics


def daily_interval(values, seed=41, samples=2000):
    """Circular seven-day block bootstrap of net daily paper PnL.

    Preserves within-week ordering locally. Limited/regime-biased history still
    invalidates broad forecasts even when an exploratory interval is positive.
    """
    if len(values) < 14:
        return None
    rng = random.Random(seed)
    estimates = []
    length = len(values)
    for _ in range(samples):
        resampled = []
        while len(resampled) < length:
            start = rng.randrange(length)
            resampled.extend(values[(start + i) % length] for i in range(7))
        estimates.append(statistics.mean(resampled[:length]))
    estimates.sort()
    return {
        "lower_95": estimates[int(samples * 0.025)],
        "upper_95": estimates[int(samples * 0.975)],
        "units": "net paper USD per UTC day",
        "block_days": 7,
        "samples": samples,
        "warning": "Exploratory interval; does not remove selection bias or establish future returns",
    }


def metrics(status, decisions):
    closed = [p for p in status["positions"] if p["status"] == "closed"]
    # status displays at most 100 closures; callers must supply all closed records.
    pnl = [p["realized_pnl"] for p in closed]
    wins = sum(v for v in pnl if v > 0)
    losses = -sum(v for v in pnl if v < 0)
    peak = status["config"]["paper_capital"]
    max_drawdown = 0.0
    unvalued = 0
    for d in decisions:
        equity = d["equity"]
        if equity is None:
            unvalued += 1
            continue
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak)
    first = decisions[0]["timestamp"] if decisions else None
    last = decisions[-1]["timestamp"] if decisions else None
    daily = []
    if first is not None:
        # Use complete UTC days only; partial boundary days bias daily estimates.
        for day in range(math.ceil(first / 86400), int(last // 86400)):
            daily.append(
                sum(
                    p["realized_pnl"]
                    for p in closed
                    if int(p["closed_at"] // 86400) == day
                )
            )
    return {
        "closed_trades": len(closed),
        "open_trades": status["totals"]["open_trades"],
        "net_realized_pnl": sum(pnl),
        "win_fraction": sum(v > 0 for v in pnl) / len(pnl) if pnl else None,
        "profit_factor": wins / losses if losses else None,
        "fees_paid": sum(p["entry_fee"] + p["exit_fee"] for p in closed),
        "max_observed_drawdown_fraction": max_drawdown,
        "unvalued_decisions": unvalued,
        "drawdown_complete": unvalued == 0,
        "last_equity": decisions[-1]["equity"] if decisions else None,
        "daily_pnl_interval": daily_interval(daily) if pnl else None,
        "warning": "Incomplete valuations make observed drawdown a lower bound. Zero losses do not imply infinite profit factor.",
    }
