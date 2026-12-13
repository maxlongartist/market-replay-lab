from __future__ import annotations

from collections import deque
from dataclasses import dataclass, fields
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json
import math

D = Decimal


def position_for_market(rows, market_id):
    if isinstance(rows, dict):
        row = rows.get(str(market_id))
        if row is not None and not isinstance(row, dict):
            raise RuntimeError("Invalid position map row")
        return row
    if isinstance(rows, list):
        if any(not isinstance(r, dict) or "marketId" not in r for r in rows):
            raise RuntimeError(
                "Invalid position delta collection: rows must identify marketId"
            )
        matches = [r for r in rows if int(r["marketId"]) == market_id]
        if len(matches) > 1:
            raise RuntimeError("Duplicate market in position update")
        return matches[0] if matches else None
    raise RuntimeError("Invalid position collection: expected map or row list")


@dataclass
class Config:
    market: str = "BTC-USD"
    paper_capital_usd: float = 1000
    order_notional_usd: float = 25
    max_inventory_usd: float = 150
    max_session_loss_usd: float = 20
    max_drawdown_usd: float = 25
    min_free_collateral_usd: float = 100
    target_volume_per_hour_usd: float = 2000
    quote_interval_ms: float = 100
    reprice_bps: float = 1
    max_quote_age_seconds: float = 3
    stale_seconds: float = 2
    warmup_seconds: float = 30
    fast_ema_seconds: float = 3
    slow_ema_seconds: float = 20
    trend_gain: float = 0.6
    max_trend_shift_bps: float = 5
    strong_trend_bps: float = 8
    shock_bps: float = 30
    inventory_skew_bps: float = 12
    base_half_spread_bps: float = 4
    profit_buffer_bps: float = 0.5
    adverse_selection_bps: float = 1
    funding_buffer_bps: float = 0.5
    volatility_multiplier: float = 2
    paper_latency_ms: float = 75
    deadman_seconds: float = 15
    max_order_actions_per_second: float = 6
    max_total_inventory_usd: float = 200
    off_hours_spread_multiplier: float = 2
    off_hours_size_multiplier: float = 0.5
    margin_budget_usd: float = 0
    target_leverage: int = 0
    max_session_seconds: float = 0

    def __post_init__(self):
        for f in fields(self):
            if f.name != "market":
                value = getattr(self, f.name)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (float, int))
                    or not math.isfinite(value)
                    or value < 0
                ):
                    raise ValueError(f"Invalid {f.name}")
        for name in (
            "paper_capital_usd",
            "order_notional_usd",
            "max_inventory_usd",
            "max_session_loss_usd",
            "max_drawdown_usd",
            "quote_interval_ms",
            "stale_seconds",
            "fast_ema_seconds",
            "slow_ema_seconds",
            "strong_trend_bps",
            "max_order_actions_per_second",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if (
            not 5 <= self.deadman_seconds <= 300
            or self.fast_ema_seconds >= self.slow_ema_seconds
        ):
            raise ValueError("Invalid deadman or EMA horizons")
        if self.order_notional_usd > self.max_inventory_usd:
            raise ValueError("Order exceeds inventory budget")
        if (
            self.max_total_inventory_usd <= 0
            or self.off_hours_spread_multiplier < 1
            or not 0 < self.off_hours_size_multiplier <= 1
        ):
            raise ValueError("Invalid portfolio/off-hours limits")
        if (
            isinstance(self.target_leverage, bool)
            or not isinstance(self.target_leverage, int)
            or not 0 <= self.target_leverage <= 20
        ):
            raise ValueError(
                "Target leverage must be an integer from 0 (preserve) to 20"
            )
        if self.margin_budget_usd and (
            self.target_leverage < 1
            or self.max_total_inventory_usd
            > self.margin_budget_usd * self.target_leverage
        ):
            raise ValueError(
                "Margin budget requires leverage and a compatible exposure cap"
            )
        if self.target_leverage and not self.margin_budget_usd:
            raise ValueError("Explicit leverage requires an explicit margin budget")

    @classmethod
    def load(cls, path):
        with open(path) as f:
            row = json.load(f)
            row.pop("markets", None)
            return cls(**row)


@dataclass
class Market:
    id: int
    name: str
    tick: D
    step: D
    min_size: D
    max_size: D
    min_notional: D
    tiers: list
    status: str = "ONLINE"
    lower: D | None = None
    upper: D | None = None
    is_outside_rth: bool = False
    has_trading_hours: bool = False
    initial_margin_fraction: float = 1
    off_hours_margin_fraction: float = 1
    mark_price: float = 0

    def __post_init__(self):
        for name in ("tick", "step", "min_size", "max_size"):
            value = getattr(self, name)
            if not value.is_finite() or value <= 0:
                raise ValueError("Invalid market " + name)
        if (
            self.max_size < self.min_size
            or not self.min_notional.is_finite()
            or self.min_notional < 0
        ):
            raise ValueError("Invalid market order limits")
        if any(
            v is not None and (not v.is_finite() or v < 0)
            for v in (self.lower, self.upper)
        ):
            raise ValueError("Invalid market price bounds")
        if (
            self.lower is not None
            and self.upper is not None
            and self.lower >= self.upper
        ):
            raise ValueError("Inverted market price bounds")
        for name in ("initial_margin_fraction", "off_hours_margin_fraction"):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 < value <= 1:
                raise ValueError("Invalid market " + name)
        if not math.isfinite(self.mark_price) or self.mark_price < 0:
            raise ValueError("Invalid market mark_price")
        for tier in self.tiers:
            if not D(tier["tick"]).is_finite() or D(tier["tick"]) <= 0:
                raise ValueError("Invalid tick tier")

    @classmethod
    def parse(cls, row):
        return cls(
            int(row["marketId"]),
            row["marketDisplayName"],
            D(row["tickSize"]),
            D(row["stepSize"]),
            D(row["minOrderSize"]),
            D(row["maxOrderSize"]),
            D(row["minOrderNotional"]),
            row.get("tickTiers", []),
            row["status"],
            D(row["lowerTradingBound"]) if row.get("lowerTradingBound") else None,
            D(row["upperTradingBound"]) if row.get("upperTradingBound") else None,
            bool(row.get("isOutsideRth", False)),
            row.get("regularTradingHours") is not None,
            float(row.get("initialMarginFraction", 1)),
            float(row.get("offHoursInitialMarginFraction", 1)),
            float(row.get("markPrice", 0)),
        )

    def tick_at(self, price):
        for tier in self.tiers:
            if "upToPrice" not in tier or price < D(tier["upToPrice"]):
                return D(tier["tick"])
        return self.tick

    def snap(self, price, side):
        rounding = ROUND_FLOOR if side == "BUY" else ROUND_CEILING
        # Rounding can cross into a coarser tier; re-evaluate at the rounded price.
        for _ in range(len(self.tiers) + 2):
            unit = self.tick_at(price)
            result = (price / unit).to_integral_value(rounding=rounding) * unit
            if self.tick_at(result) == unit:
                return result
            price = result
        raise ValueError("Unstable tick tier")


class Book:
    def __init__(self):
        self.bids = {}
        self.asks = {}
        self.seq = -1
        self.received = -math.inf
        self.delta_started = False

    def update(self, contents, now, snapshot=False):
        seq = int(contents["lastSequenceId"])
        if seq < self.seq or (seq == self.seq and not snapshot):
            return False
        if not snapshot and self.seq < 0:
            raise ValueError("Delta without snapshot")
        if not snapshot and self.delta_started and seq != self.seq + 1:
            raise ValueError("Order book sequence gap")
        if snapshot:
            self.bids, self.asks = {}, {}
            self.delta_started = False
        for key in ("bids", "asks"):
            levels = getattr(self, key)
            for price, size in contents.get(key, []):
                p, q = D(price), D(size)
                if not p.is_finite() or not q.is_finite() or p <= 0 or q < 0:
                    raise ValueError("Invalid book level")
                if q == 0:
                    levels.pop(p, None)
                else:
                    levels[p] = q
        self.seq, self.received = seq, now
        if not snapshot:
            self.delta_started = True
        if self.bids and self.asks and self.bid >= self.ask:
            raise ValueError("Crossed book")
        return True

    @property
    def bid(self):
        return max(self.bids)

    @property
    def ask(self):
        return min(self.asks)

    @property
    def mid(self):
        return float((self.bid + self.ask) / 2)

    @property
    def imbalance(self):
        b = sum(self.bids[p] for p in sorted(self.bids, reverse=True)[:5])
        a = sum(self.asks[p] for p in sorted(self.asks)[:5])
        return float((b - a) / (b + a)) if b + a else 0


class Features:
    def __init__(self, cfg):
        self.cfg = cfg
        self.start = self.last = None
        self.fast = self.slow = self.prev = 0.0
        self.variance = self.flow = 0.0
        self.flow_at = 0.0
        self.last_trade_price = None
        self.last_trade_sign = 0
        self.seen = set()
        self.ids = deque()
        self.shock_until = 0.0

    def book(self, book, now):
        mid = book.mid
        if self.start is None:
            self.start = self.last = now
            self.fast = self.slow = self.prev = mid
            return
        dt = max(0, now - self.last)
        ret = (mid / self.prev - 1) * 10000
        if abs(ret) >= self.cfg.shock_bps:
            self.shock_until = now + 5
        self.fast += (1 - math.exp(-dt / self.cfg.fast_ema_seconds)) * (mid - self.fast)
        self.slow += (1 - math.exp(-dt / self.cfg.slow_ema_seconds)) * (mid - self.slow)
        # Per-second variance avoids an update-frequency-dependent spread.
        if dt > 0:
            a = 1 - math.exp(-dt / 10)
            self.variance = (1 - a) * self.variance + a * ret * ret / max(dt, 0.05)
        self.last, self.prev = now, mid

    def trade(self, trade, book, now):
        tid = str(trade["tradeId"])
        if tid in self.seen:
            return None
        self.seen.add(tid)
        self.ids.append(tid)
        if len(self.ids) > 20000:
            self.seen.remove(self.ids.popleft())
        p, q = float(trade["price"]), float(trade["size"])
        if not math.isfinite(p) or not math.isfinite(q) or p <= 0 or q <= 0:
            raise ValueError("Invalid trade")
        # Arcus public trades omit aggressor side. Use quote/tick classification,
        # retain an explicit UNKNOWN at inception rather than inventing a side.
        sign = (
            1
            if book.asks and p >= float(book.ask)
            else -1
            if book.bids and p <= float(book.bid)
            else 0
        )
        if not sign and self.last_trade_price is not None:
            sign = (
                1
                if p > self.last_trade_price
                else -1
                if p < self.last_trade_price
                else self.last_trade_sign
            )
        self.flow *= math.exp(-max(0, now - self.flow_at) / 3)
        self.flow = max(-1, min(1, self.flow + sign * 0.15))
        self.flow_at = now
        self.last_trade_price, self.last_trade_sign = p, sign
        return sign

    @property
    def trend(self):
        return (self.fast / self.slow - 1) * 10000 if self.slow else 0


@dataclass(frozen=True)
class Quote:
    side: str
    price: D
    size: D
    reduce_only: bool = False


def quote_needs_replacement(cfg, old, new, age):
    if new is None:
        return True
    # Risk reductions and immutable reduce-only changes bypass price hysteresis.
    if (
        new.reduce_only != old.reduce_only
        or new.size < old.size
        or new.size > old.size * D("1.2")
    ):
        return True
    if cfg.base_half_spread_bps == 0:
        # Volume mode follows a changed best price without the buffered bps gate.
        # Keep a short dwell to avoid canceling on every 100ms feed update.
        # Unchanged orders keep queue priority; the separately refreshed DMS
        # and stale/risk gates bound their lifetime, rather than blind rotation.
        dwell = max(2.0, 8 / cfg.max_order_actions_per_second)
        return new.price != old.price and age >= dwell
    return (
        abs(float(new.price / old.price - 1)) * 10000 >= cfg.reprice_bps
        or age >= cfg.max_quote_age_seconds
    )


class Strategy:
    def __init__(self, cfg):
        self.cfg = cfg
        self.peak = self.baseline = None
        self.halted = None
        self.reason = "warming up"
        self.diagnostics = {}

    def quotes(
        self,
        market,
        book,
        features,
        now,
        inventory,
        equity,
        free_collateral,
        volume,
        elapsed,
        maker_bps,
        account_ready=True,
        inventory_limit=None,
    ):
        c = self.cfg
        limit = (
            c.max_inventory_usd
            if inventory_limit is None
            else max(0, min(c.max_inventory_usd, inventory_limit))
        )
        if self.baseline is None:
            self.baseline = self.peak = equity
        self.peak = max(self.peak, equity)
        if equity <= self.baseline - c.max_session_loss_usd:
            self.halted = "session loss limit"
        if equity <= self.peak - c.max_drawdown_usd:
            self.halted = "drawdown limit"
        reason = self.halted
        if not reason and (
            not account_ready or not math.isfinite(inventory + equity + free_collateral)
        ):
            reason = "account not ready"
        if not reason and market.status != "ONLINE":
            reason = "market offline"
        if not reason and (
            not book.bids or not book.asks or now - book.received > c.stale_seconds
        ):
            reason = "stale or empty book"
        if not reason and (
            features.start is None or now - features.start < c.warmup_seconds
        ):
            reason = "warming up"
        if not reason and now < features.shock_until:
            reason = "price shock cooldown"
        if not reason and free_collateral < c.min_free_collateral_usd:
            reason = "collateral floor"
        if reason:
            self.reason = reason
            return []
        mid = book.mid
        inv_usd = inventory * mid
        ratio = max(-1, min(1, inv_usd / max(limit, 1e-9)))
        trend = features.trend
        flow = features.flow * math.exp(-max(0, now - features.flow_at) / 3)
        shift = max(
            -c.max_trend_shift_bps,
            min(c.max_trend_shift_bps, c.trend_gain * trend + book.imbalance + flow),
        )
        center = mid * (1 + (shift - ratio * c.inventory_skew_bps) / 10000)
        # Floor PER SIDE: maker fee + adverse selection + funding allowance + profit.
        # Positive round-trip cost is twice the per-fill fee. Rebates never loosen it.
        floor = (
            max(0, maker_bps)
            + c.adverse_selection_bps
            + c.funding_buffer_bps
            + c.profit_buffer_bps
        )
        vol = c.volatility_multiplier * math.sqrt(features.variance)
        target = c.target_volume_per_hour_usd * max(elapsed, 1) / 3600
        urgency = max(0, min(1, (target - volume) / max(target, 1))) if target else 0
        half = max(floor, c.base_half_spread_bps * (1 - 0.35 * urgency) + vol)
        half += abs(ratio) * 2
        outside = market.has_trading_hours and market.is_outside_rth
        if outside:
            half *= c.off_hours_spread_multiplier
        # Bound the center shift by widening the vulnerable side: its edge remains
        # at least the cost floor relative to the observed mid.
        bid = min(center * (1 - half / 10000), mid * (1 - floor / 10000))
        ask = max(center * (1 + half / 10000), mid * (1 + floor / 10000))
        prices = {
            "BUY": min(
                market.snap(D(str(bid)), "BUY"),
                market.snap(book.ask - market.tick, "BUY"),
            ),
            "SELL": max(
                market.snap(D(str(ask)), "SELL"),
                market.snap(book.bid + market.tick, "SELL"),
            ),
        }
        # Explicit volume-first profile (zero buffered base spread): join the
        # visible best prices rather than enforcing an assumed profitable edge.
        # Inventory pressure widens only the accumulating side. All readiness,
        # trend, position, price-band and portfolio gates still apply.
        volume_first = c.base_half_spread_bps == 0
        if volume_first:
            off_hours_padding = (
                (book.ask - book.bid) / 2 * D(str(c.off_hours_spread_multiplier - 1))
                if outside
                else D(0)
            )
            buy_padding = (
                D(str(mid * max(0, ratio) * c.inventory_skew_bps / 10000))
                + off_hours_padding
            )
            sell_padding = (
                D(str(mid * max(0, -ratio) * c.inventory_skew_bps / 10000))
                + off_hours_padding
            )
            prices = {
                "BUY": market.snap(book.bid - buy_padding, "BUY"),
                "SELL": market.snap(book.ask + sell_padding, "SELL"),
            }
        result = []
        for side in ("BUY", "SELL"):
            # In strong momentum avoid accumulating inventory against the trend;
            # an existing opposing position may still be worked out passively.
            if trend >= c.strong_trend_bps and side == "SELL" and inventory <= 0:
                continue
            if trend <= -c.strong_trend_bps and side == "BUY" and inventory >= 0:
                continue
            sign = 1 if side == "BUY" else -1
            room = limit - sign * inv_usd
            size_mult = max(0.2, min(1.3, 1 - sign * ratio * 0.8 + sign * shift / 20))
            notional = min(c.order_notional_usd * size_mult, max(0, room))
            if outside:
                notional *= c.off_hours_size_multiplier
            p = prices[side]
            # Reserve inventory using mid (the risk valuation), not only order price.
            q = min(D(str(notional / max(mid, float(p)))), market.max_size)
            if abs(inv_usd) >= limit:
                # Once the shared budget is used, only work existing exposure out.
                if sign * inventory >= 0:
                    continue
                q = min(q, D(str(abs(inventory))))
            if trend >= c.strong_trend_bps and side == "SELL":
                q = min(q, D(str(max(0, inventory))))
            if trend <= -c.strong_trend_bps and side == "BUY":
                q = min(q, D(str(max(0, -inventory))))
            reduce_only = sign * inventory < 0
            if reduce_only:
                q = min(q, D(str(abs(inventory))))
            q = (q / market.step).to_integral_value(rounding=ROUND_FLOOR) * market.step
            if (
                p <= 0
                or q < market.min_size
                or (not reduce_only and p * q < market.min_notional)
            ):
                continue
            if (
                market.lower is not None
                and p <= market.lower
                or market.upper is not None
                and p >= market.upper
            ):
                continue
            result.append(Quote(side, p, q, reduce_only))
        self.reason = "quoting" if result else "risk or minimum size prevents quotes"
        self.diagnostics = dict(
            trend_bps=round(trend, 4),
            volatility_bps=round(math.sqrt(features.variance), 4),
            inventory_usd=round(inv_usd, 4),
            half_spread_bps=round(half, 4),
            cost_floor_bps=floor,
            volume_urgency=round(urgency, 4),
            quote_mode="volume_first" if volume_first else "buffered",
            bid_distance_bps=float((book.bid - prices["BUY"]) / D(str(mid)) * 10000),
            ask_distance_bps=float((prices["SELL"] - book.ask) / D(str(mid)) * 10000),
            estimated_bid_edge_bps=(mid - float(prices["BUY"])) / mid * 10000 - floor,
            estimated_ask_edge_bps=(float(prices["SELL"]) - mid) / mid * 10000 - floor,
            off_hours=outside,
            inventory_limit_usd=limit,
        )
        return result


@dataclass
class PaperOrder:
    quote: Quote
    placed: float
    ahead: D


class Paper:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cash = cfg.paper_capital_usd
        self.inventory = self.volume = self.fees = 0.0
        self.fills = 0
        self.orders = {}
        self.markouts = deque()
        self.markout_sum = 0.0
        self.markout_count = 0

    def equity(self, mid):
        return self.cash + self.inventory * mid

    def sync(self, quotes, book, now):
        wanted = {q.side: q for q in quotes}
        for side in list(self.orders):
            old = self.orders[side]
            q = wanted.get(side)
            if quote_needs_replacement(self.cfg, old.quote, q, now - old.placed):
                del self.orders[side]
        for side, q in wanted.items():
            if side not in self.orders:
                levels = book.bids if side == "BUY" else book.asks
                self.orders[side] = PaperOrder(q, now, levels.get(q.price, D(0)))

    def trade(self, trade, aggressor, now, maker_bps):
        if aggressor not in (-1, 1):
            return []
        side = "SELL" if aggressor == 1 else "BUY"
        order = self.orders.get(side)
        if not order or now < order.placed + self.cfg.paper_latency_ms / 1000:
            return []
        p, amount = D(trade["price"]), D(trade["size"])
        q = order.quote
        if side == "BUY" and p > q.price or side == "SELL" and p < q.price:
            return []
        # Print-through alone does not imply a fill: consume the estimated queue.
        used = min(amount, order.ahead)
        order.ahead -= used
        amount -= used
        fill = min(amount, q.size)
        sign = 1 if side == "BUY" else -1
        if q.reduce_only:
            if sign * self.inventory >= 0:
                del self.orders[side]
                return []
            fill = min(fill, D(str(abs(self.inventory))))
        if fill <= 0:
            return []
        sign = 1 if side == "BUY" else -1
        notional = float(fill * q.price)
        fee = notional * maker_bps / 10000
        self.inventory += sign * float(fill)
        self.cash -= sign * notional + fee
        self.volume += notional
        self.fees += fee
        self.fills += 1
        self.markouts.append((now + 5, sign, float(q.price)))
        if fill == q.size or q.reduce_only and abs(self.inventory) < 1e-12:
            del self.orders[side]
        else:
            order.quote = Quote(side, q.price, q.size - fill, q.reduce_only)
        return [dict(side=side, price=str(q.price), size=str(fill), fee=fee)]

    def mark(self, mid, now):
        while self.markouts and self.markouts[0][0] <= now:
            _, sign, price = self.markouts.popleft()
            self.markout_sum += sign * (mid / price - 1) * 10000
            self.markout_count += 1

    def report(self, mid):
        return dict(
            equity_usd=self.equity(mid),
            pnl_usd=self.equity(mid) - self.cfg.paper_capital_usd,
            inventory=self.inventory,
            volume_usd=self.volume,
            fees_usd=self.fees,
            fills=self.fills,
            mean_5s_markout_bps=self.markout_sum / self.markout_count
            if self.markout_count
            else None,
        )
