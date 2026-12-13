"""Shared balance and reservations across independent market strategies."""

from dataclasses import asdict, dataclass
import json
import math
from decimal import Decimal, ROUND_FLOOR

from .core import Book, Config, Features, Market, Paper, Strategy, Quote


def load_configs(path):
    with open(path) as f:
        raw = json.load(f)
    markets = raw.pop("markets", None)
    base = Config(**raw)
    if markets is None:
        return base, [base]
    if not isinstance(markets, list) or not markets:
        raise ValueError("markets must be a nonempty list")
    shared = {
        "paper_capital_usd",
        "max_session_loss_usd",
        "max_drawdown_usd",
        "min_free_collateral_usd",
        "max_total_inventory_usd",
        "max_order_actions_per_second",
        "quote_interval_ms",
        "deadman_seconds",
        "margin_budget_usd",
        "target_leverage",
        "max_session_seconds",
    }
    result = []
    for overrides in markets:
        if not isinstance(overrides, dict) or not isinstance(
            overrides.get("market"), str
        ):
            raise ValueError("Each market entry must name its market")
        if shared.intersection(overrides):
            raise ValueError("Shared account settings must be set at the top level")
        result.append(Config(**(asdict(base) | overrides)))
    if len({c.market for c in result}) != len(result):
        raise ValueError("Duplicate market")
    return base, result


@dataclass
class MarketState:
    cfg: Config
    market: Market
    book: Book
    features: Features
    strategy: Strategy
    paper: Paper
    live: object = None
    metadata_at: float = 0
    feed: str = "l2Orderbook"
    recover_feed: bool = False

    @classmethod
    def create(cls, cfg, market, now):
        paper = Paper(cfg)
        paper.cash = 0  # market sleeve contains cash deltas; capital exists ONCE
        return cls(
            cfg, market, Book(), Features(cfg), Strategy(cfg), paper, metadata_at=now
        )

    @property
    def inventory(self):
        return self.live.inventory if self.live else self.paper.inventory

    @property
    def orders(self):
        return self.live.orders if self.live else self.paper.orders

    @property
    def mid(self):
        return (
            self.book.mid
            if self.book.bids and self.book.asks
            else self.market.mark_price
        )

    def exposure(self):
        buys = sells = 0.0
        for order in self.orders.values():
            if self.live and order.state in self.live.TERMINAL:
                continue
            if order.quote.side == "BUY":
                buys += float(order.quote.size)
            else:
                sells += float(order.quote.size)
        inv = self.inventory
        # Every combination of outstanding fills: both sides do not net across
        # different assets, and a PENDING order consumes budget immediately.
        worst = max(
            abs(inv), abs(inv + buys), abs(inv - sells), abs(inv + buys - sells)
        )
        return worst * self.mid

    def capital_reserved(self):
        # Reserve positions and both quote sides at the configured margin factor.
        # Legacy profiles fully collateralize; opposite orders never net.
        return (
            abs(self.inventory) * self.mid
            + sum(
                float(o.quote.size) * max(float(o.quote.price), self.mid)
                for o in self.orders.values()
                if not self.live or o.state not in self.live.TERMINAL
            )
        ) * self.margin_factor

    @property
    def margin_factor(self):
        if not self.cfg.margin_budget_usd:
            return 1.0
        venue = (
            self.market.off_hours_margin_fraction
            if self.market.is_outside_rth
            else self.market.initial_margin_fraction
        )
        return max(1 / self.cfg.target_leverage, venue)


class Portfolio:
    def __init__(self, cfg, states):
        self.cfg, self.states = cfg, states
        self.baseline = self.peak = None
        self.account_baseline = None
        self.halted = None

    @property
    def equity(self):
        lives = [s.live for s in self.states.values() if s.live]
        if lives:
            # The same account snapshot reaches every market; choose the newest,
            # never sum duplicated equity/free collateral.
            return max(lives, key=lambda l: l.account_at).equity
        return self.cfg.paper_capital_usd + sum(
            s.paper.cash + s.inventory * s.mid for s in self.states.values()
        )

    @property
    def gross_reserved(self):
        return sum(s.exposure() for s in self.states.values())

    @property
    def capital_reserved(self):
        return sum(s.capital_reserved() for s in self.states.values())

    @property
    def capital_budget(self):
        return self.cfg.margin_budget_usd or self.cfg.max_total_inventory_usd

    @property
    def free(self):
        lives = [s.live for s in self.states.values() if s.live]
        if lives:
            actual = max(lives, key=lambda l: l.account_at).free
            # Reserve collateral for unfilled orders before shared account state
            # catches up. Conservatively count both sides rather than netting.
            reserved = 0.0
            for s in self.states.values():
                fraction = s.margin_factor
                for order in s.orders.values():
                    if order.state not in s.live.TERMINAL:
                        reserved += (
                            float(order.quote.size * order.quote.price) * fraction
                        )
            return max(0, actual - reserved)
        # Unlevered paper collateral reservation is intentionally conservative.
        return max(0, self.equity - self.gross_reserved)

    def check_risk(self):
        equity = self.risk_equity
        if not math.isfinite(equity):
            self.halted = "invalid shared equity"
            return
        if self.baseline is None:
            self.baseline = self.peak = equity
            self.account_baseline = self.equity
        self.peak = max(self.peak, equity)
        if equity <= self.baseline - self.cfg.max_session_loss_usd:
            self.halted = "shared session loss limit"
        if equity <= self.peak - self.cfg.max_drawdown_usd:
            self.halted = "shared drawdown limit"
        for s in self.states.values():
            if s.live and s.live.halt:
                self.halted = s.live.halt

    @property
    def bot_pnl(self):
        lives = [s for s in self.states.values() if s.live]
        if not lives:
            return self.equity - self.cfg.paper_capital_usd
        if not all(hasattr(s.live, "session_pnl") for s in lives):
            return None
        values = [s.live.session_pnl(s.mid) for s in lives]
        return sum(values) if all(v is not None for v in values) else None

    @property
    def risk_equity(self):
        pnl = self.bot_pnl
        return (
            self.capital_budget + pnl
            if pnl is not None and any(s.live for s in self.states.values())
            else self.equity
        )

    def quotes(self, name, now, elapsed, maker_bps, fee_at):
        self.check_risk()
        s = self.states[name]
        other = sum(v.exposure() for k, v in self.states.items() if k != name)
        budget = max(0, self.cfg.max_total_inventory_usd - other)
        account_ready = all(v.live.ready(now) for v in self.states.values() if v.live)
        ready = (
            not self.halted
            and account_ready
            and now - s.metadata_at < 15
            and now - fee_at < 60
        )
        planned = s.strategy.quotes(
            s.market,
            s.book,
            s.features,
            now,
            s.inventory,
            self.risk_equity,
            self.free,
            s.live.volume if s.live else s.paper.volume,
            elapsed,
            maker_bps,
            ready,
            budget,
        )
        sides = {q.side for q in planned}
        committed = sum(
            v.capital_reserved() for k, v in self.states.items() if k != name
        )
        sleeve_committed = abs(s.inventory) * s.mid * s.margin_factor
        sleeve_committed += sum(
            float(o.quote.size) * max(float(o.quote.price), s.mid) * s.margin_factor
            for side, o in s.orders.items()
            if side not in sides and (not s.live or o.state not in s.live.TERMINAL)
        )
        committed += sleeve_committed
        available = max(0, self.capital_budget - committed)
        if self.cfg.margin_budget_usd:
            available = min(
                available,
                max(0, self.capital_budget / len(self.states) - sleeve_committed),
            )
        result = []
        for q in planned:
            unit_price = max(float(q.price), s.mid) * s.margin_factor
            existing = s.orders.get(q.side)
            size = q.size
            # Keep queue priority through small target-size changes. Reapply all
            # hard caps below; reduced risk room always overrides retention.
            if (
                existing
                and (not s.live or existing.state not in s.live.TERMINAL)
                and existing.quote.reduce_only == q.reduce_only
            ):
                old = existing.quote.size
                if old * Decimal("0.8") <= size <= old * Decimal("1.2"):
                    size = old
            sign = 1 if q.side == "BUY" else -1
            room = max(
                0, min(s.cfg.max_inventory_usd, budget) - sign * s.inventory * s.mid
            )
            size = min(
                size,
                s.market.max_size,
                Decimal(str(room / s.mid)),
                Decimal(str(available / unit_price)),
            )
            if q.reduce_only:
                size = min(size, Decimal(str(abs(s.inventory))))
            size = (size / s.market.step).to_integral_value(
                rounding=ROUND_FLOOR
            ) * s.market.step
            if size < s.market.min_size or (
                not q.reduce_only and size * q.price < s.market.min_notional
            ):
                continue
            result.append(Quote(q.side, q.price, size, q.reduce_only))
            old_cost = (
                float(existing.quote.size)
                * max(float(existing.quote.price), s.mid)
                * s.margin_factor
                if existing and (not s.live or existing.state not in s.live.TERMINAL)
                else 0
            )
            available = max(0, available - max(float(size) * unit_price, old_cost))
        if planned and not result:
            s.strategy.reason = "combined capital budget exhausted"
        return result

    def report(self):
        lives = [s.live for s in self.states.values() if s.live]
        balances_ready = not lives or all(
            math.isfinite(getattr(l, "account_at", -math.inf)) for l in lives
        )
        equity = self.equity if balances_ready else None
        baseline = (
            self.account_baseline
            if self.account_baseline is not None
            else (equity if lives else self.cfg.paper_capital_usd)
        )
        per_market = {}
        for name, s in self.states.items():
            position_verified = not s.live or (
                getattr(s.live, "positions_ready", True)
                and getattr(s.live, "position_seq", -1)
                >= getattr(s.live, "fill_seq", -1)
            )
            per_market[name] = dict(
                inventory=s.inventory if position_verified else None,
                inventory_usd=s.inventory * s.mid if position_verified else None,
                position_state_verified=position_verified,
                mid_price=s.mid,
                reserved_usd=s.exposure(),
                volume_usd=s.live.volume if s.live else s.paper.volume,
                reason=s.strategy.reason,
                quotes=[
                    dict(
                        side=o.quote.side,
                        price=str(o.quote.price),
                        size=str(o.quote.size),
                        reduce_only=o.quote.reduce_only,
                    )
                    for o in s.orders.values()
                    if not s.live or o.state not in s.live.TERMINAL
                ],
                off_hours=s.market.is_outside_rth,
                **{
                    k: v
                    for k, v in s.strategy.diagnostics.items()
                    if k not in {"inventory_usd", "off_hours"}
                },
            )
            # Existing distance fields describe strategy targets, not actual orders.
            resting = {
                o.quote.side: o
                for o in s.orders.values()
                if not s.live or o.state not in s.live.TERMINAL
            }
            bid = resting.get("BUY")
            ask = resting.get("SELL")
            per_market[name].update(
                resting_bid_distance_bps=float(
                    (s.book.bid - bid.quote.price) / Decimal(str(s.mid)) * 10000
                )
                if bid and s.mid and s.book.bids
                else None,
                resting_ask_distance_bps=float(
                    (ask.quote.price - s.book.ask) / Decimal(str(s.mid)) * 10000
                )
                if ask and s.mid and s.book.asks
                else None,
                quote_reprice_dwell_seconds=max(
                    2.0, 8 / s.cfg.max_order_actions_per_second
                )
                if s.cfg.base_half_spread_bps == 0
                else None,
            )
            if not s.live:
                per_market[name].update(
                    pnl_usd=s.paper.cash + s.inventory * s.mid,
                    fees_usd=s.paper.fees,
                    fills=s.paper.fills,
                )
            elif hasattr(s.live, "activity"):
                per_market[name]["order_activity"] = dict(s.live.activity)
                per_market[name].update(
                    bot_pnl_usd=s.live.session_pnl(s.mid),
                    fees_usd=float(s.live.fees),
                    funding_usd=float(s.live.funding),
                )
        return dict(
            equity_usd=equity,
            pnl_usd=equity - baseline if equity is not None else None,
            bot_pnl_usd=self.bot_pnl,
            loss_limit_scope="BTC/SPY fills, fees and funding"
            if self.bot_pnl is not None and lives
            else "account equity",
            gross_reserved_usd=self.gross_reserved,
            capital_reserved_usd=self.capital_reserved,
            capital_budget_usd=self.capital_budget,
            target_leverage=self.cfg.target_leverage,
            free_collateral_usd=self.free if balances_ready else None,
            volume_usd=sum(r["volume_usd"] for r in per_market.values()),
            markets=per_market,
            halt=self.halted,
        )
