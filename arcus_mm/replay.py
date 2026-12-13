"""Replay recorded public market data without network calls or order submission."""

import argparse
import json
from dataclasses import replace

from .core import Book, Config, Features, Market, Paper, Strategy
from .portfolio import MarketState, Portfolio, load_configs


def replay(path, cfg, configs=None):
    settings = {c.market: c for c in (configs or [cfg])}
    states = {}
    portfolio = Portfolio(cfg, states)
    maker_bps = None
    fee_at = 0
    now = 0
    next_quote = 0
    quoted = 0
    with open(path) as file:
        for line in file:
            row = json.loads(line)
            kind = row.get("event")
            if kind not in {"tape_metadata", "tape_book", "tape_trade", "tape_reset"}:
                continue
            t = float(row["elapsed"])
            if t < now:
                raise ValueError("Tape time must be monotonic")
            # Apply timers BEFORE the new event, using only prior known data. A
            # quote reacting to a print cannot fill retroactively on that print.
            while next_quote < t:
                names = list(states)
                if names:
                    offset = int(
                        round(next_quote * 1000 / cfg.quote_interval_ms)
                    ) % len(names)
                    names = names[offset:] + names[:offset]
                for name in names:
                    st = states[name]
                    quotes = portfolio.quotes(
                        name, next_quote, next_quote, maker_bps, fee_at
                    )
                    st.paper.sync(quotes, st.book, next_quote)
                    quoted += bool(quotes)
                next_quote += cfg.quote_interval_ms / 1000
            now = t
            if kind == "tape_metadata":
                market = Market.parse(row["market"])
                name = market.name
                if name not in settings:
                    raise ValueError("Tape market absent from configuration: " + name)
                if name not in states:
                    states[name] = MarketState.create(settings[name], market, now)
                else:
                    states[name].market = market
                    states[name].metadata_at = now
                maker_bps = float(row["maker_bps"])
                fee_at = now
            else:
                name = row.get("market")
                if name is None and len(states) == 1:
                    name = next(iter(states))
                if name not in states:
                    raise ValueError("Tape missing market identity or initial metadata")
                st = states[name]
                if kind == "tape_reset":
                    st.book = Book()
                    st.paper.orders.clear()
                elif kind == "tape_book":
                    if (
                        st.book.update(row["contents"], now, row.get("snapshot", True))
                        and st.book.bids
                        and st.book.asks
                    ):
                        st.features.book(st.book, now)
                        st.paper.mark(st.book.mid, now)
                else:
                    if not st.book.bids or not st.book.asks:
                        continue
                    trade = row["contents"]
                    direction = st.features.trade(trade, st.book, now)
                    if direction is not None:
                        st.paper.trade(trade, direction, now, maker_bps)
    if not states or not all(s.book.bids and s.book.asks for s in states.values()):
        raise ValueError("Tape needs market metadata and at least one complete book")
    result = portfolio.report()
    result.update(
        fills=sum(s.paper.fills for s in states.values()),
        fees_usd=sum(s.paper.fees for s in states.values()),
        elapsed_seconds=now,
        quoting_cycles=quoted,
        final_reason={n: s.strategy.reason for n, s in states.items()},
        funding_included=False,
        synthetic_fills=True,
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--out")
    args = parser.parse_args()
    cfg, configs = load_configs(args.config)
    result = replay(args.tape, cfg, configs)
    text = json.dumps(result, indent=2, allow_nan=False) + "\n"
    if args.out:
        with open(args.out, "w") as file:
            file.write(text)
    print(text)


if __name__ == "__main__":
    main()
