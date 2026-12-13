from decimal import Decimal as D
from arcus_mm.core import Book, Config, Features, Market, Paper, Quote, Strategy


def setup(**overrides):
    cfg = Config(warmup_seconds=0, **overrides)
    market = Market(1, "BTC-USD", D("0.1"), D("0.00001"), D("0.0001"), D(100), D(5), [])
    book = Book()
    book.update(
        dict(bids=[["9999", "1"]], asks=[["10001", "1"]], lastSequenceId=1), 100, True
    )
    f = Features(cfg)
    f.book(book, 100)
    return cfg, market, book, f


def qs(strategy, market, book, features, **kw):
    args = dict(
        now=100,
        inventory=0,
        equity=1000,
        free_collateral=1000,
        volume=0,
        elapsed=100,
        maker_bps=1.5,
    )
    args.update(kw)
    return strategy.quotes(market, book, features, **args)
