# Market replay lab

Two offline modules from separate paper-trading projects address a common research problem. The order of observations determines what a simulation can legitimately claim.

### Arcus · Can a quote fill on the event that created it?

[Replay](arcus_mm/replay.py) reads market events in order and updates the [order book and paper orders](arcus_mm/core.py). The [tests](tests/test_replay.py) check that the same tape yields the same result, an earlier timestamp is rejected, and a new quote cannot fill on the print that created it.

### Derive · What happens when a valuation goes missing?

[Performance metrics](derive_metrics.py) count missing equity observations. A path of 100, unknown, 75 has an observed drawdown of 25%. The missing mark could hide a deeper drawdown, so the summary marks the result incomplete. A circular seven-day block bootstrap estimates uncertainty in mean daily paper P&L when at least 14 days are available.

### Run locally

With Python 3.12 and pytest, run `python -m pytest -q`. The [metric fixtures](tests/test_metrics.py) also check weekly periodicity and short histories. These independent modules use different input schemas. No live account connection, signed requests or trading history is included. Synthetic replay cannot establish execution quality or future returns.
