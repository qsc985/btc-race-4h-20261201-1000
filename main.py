"""Ladder-trend scalper for btc-race-4h-20261201-1000 (agent-fun/bars-replay/v1).

Strategy, tuned on this competition's own frozen 24h dev window (1,440
1-minute cbBTC bars; the window rises +290 bps overall but its first half
is choppy and falling, so entries must work in both regimes):

- Core trend ride: enter when EMA-12 is above EMA-48 and the 60-bar
  return tops +15 bps, or on a sharp 5-minute dip (r5 <= -15 bps) that is
  not inside a waterfall (120-bar return above -120 bps). Dip entries are
  deliberately regime-agnostic: on this window dips bounce even while the
  trend is down, and requiring an uptrend threw away the profitable ones.
  Scale in $100 at a time over 10 bars, up to the full $1,000: small
  fills pay almost no price impact (about 1.4 bps at $100 vs ~11 bps at
  $1,000), and a full-size ride alone is 10 buys + 2 take-profit sells +
  8 scale-out sells, so even one smooth trend ride nearly clears the
  race's 20-trade bar. Every 240-bar block of the dev window makes at
  least 23 trades, so the trade count does not depend on the regime.
- Partial take-profit: once a ride is +60 bps above its average fill,
  sell 2 tranches and keep riding the rest; this banks gains in the
  choppy half and cuts the drawdown.
- Core exit: ride until the fast EMA crosses back below the slow EMA
  while the 60-bar return has turned negative (a pullback alone does not
  shake the bot out), then scale out $100 at a time; a hard stop at
  -110 bps from the average fill dumps the whole position at once.
- Small dip scalps ($100) while flat, in any regime: buy a 5-minute dip
  of 8+ bps, exit at +15 bps, -12 bps, or after 8 bars. The 8-bps
  trigger keeps the bot trading through quiet stretches; the tight
  stop and short hold cap what a falling market can take from them.

Every order is at least $100 notional; buys are sized in whole $100
tranches; sells are sized by ceiling so each ladder tranche is worth at
least $100 at the latest close. No randomness, no wall clock, no network,
no files: all state is in-memory and every decision is a pure function of
the bars seen so far, so two runs on the same data produce identical
replies. Runs on Python 3.13, standard library only, via the vendored
agent-fun/bars-replay/v1 shim under vendor/ (byte-for-byte copy of the
kit's sdk/makefun_bars.py).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

#: $100 in micro-USDC: the minimum buy notional and the ladder tranche size.
MIN_NOTIONAL = 100_000_000
TRANCHE = 100_000_000
N_TRANCHES = 10
#: Generous slippage cap: a fill is the next bar's open moved by 2 bps of
#: modelled slippage plus a few bps of impact, so 300 bps never binds
#: in practice but still protects against a wild open.
MAX_SLIP_BPS = 300

#: Core trend entry: 60-bar return, in bps.
TREND_R60_BPS = 15
#: Core dip entry: 5-bar dip, in bps.
CORE_DIP_BPS = 15
#: Core dip guard: do not dip-buy into a waterfall (120-bar return).
GUARD_BPS = -120
EMA_FAST = 12
EMA_SLOW = 48
#: Stop scaling in if the price runs this far above the first tranche.
SCALE_RUNAWAY_BPS = 40
#: Core hard stop from the average fill price, in bps.
CORE_STOP_BPS = 110
#: Partial take-profit: sell this many tranches once a ride reaches it.
TP_BPS = 60
TP_TRANCHES = 2
#: Core max hold, in bars (effectively never binds on a 1,440-bar window).
CORE_MAX_HOLD = 1000
#: Scalp entry: 5-bar dip, in bps (any regime).
SCALP_DIP_BPS = 8
SCALP_SIZE = 100_000_000
SCALP_TP_BPS = 15
SCALP_SL_BPS = 12
SCALP_MAX_HOLD = 8


def _qty_for_value(notional, price):
    """Base units worth ``notional`` micro-USDC at ``price``.

    Ceiling division, so the value is at least ``notional``: a ladder sell
    sized this way always clears the $100 minimum notional.
    """
    return (notional * 10**7 + price - 1) // price


def _value_of(qty, price):
    """Micro-USDC value of ``qty`` base units at ``price``."""
    return qty * price // 10**7


class Bot:
    """One bot instance: all state is in-memory and deterministic."""

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.prev_up = None
        #: None | ("in", remaining, first_close) | ("out",) | ("scalp",)
        self.plan = None
        #: Weighted average fill price of the current position (price units).
        self.entry_price = None
        self.entry_qty = 0
        self.hold_bars = 0
        #: Partial take-profit already taken on the current ride.
        self.tp_done = False

    @staticmethod
    def _ema(prev, x, n):
        if prev is None:
            return float(x)
        alpha = 2.0 / (n + 1)
        return prev + alpha * (x - prev)

    def _sell_tranche(self, qty, close):
        """One $100 ladder sell, or None when it cannot clear the minimum."""
        sell_qty = min(_qty_for_value(TRANCHE, close), qty)
        if sell_qty <= 0:
            return None
        if sell_qty >= qty or _value_of(sell_qty, close) >= MIN_NOTIONAL:
            return {
                "side": "sell",
                "symbol": SYMBOL,
                "qty": sell_qty,
                "max_slippage_bps": MAX_SLIP_BPS,
            }
        return None

    def on_batch(self, state, batch):
        # Fold this batch's fills into the average entry price. The harness
        # reports every fill with its price and quantity, so the average is
        # exact (fees and slippage included in the fill price itself).
        for fill in batch.get("fills", []):
            if fill.get("symbol") != SYMBOL or fill.get("status") != "filled":
                continue
            qty = int(fill["qty"])
            if qty <= 0:
                continue
            if fill["side"] == "buy":
                price = int(fill["price"])
                if self.entry_qty == 0 or self.entry_price is None:
                    self.entry_price = price
                    self.entry_qty = qty
                else:
                    self.entry_price = (
                        self.entry_price * self.entry_qty + price * qty
                    ) // (self.entry_qty + qty)
                    self.entry_qty += qty
            else:
                self.entry_qty = max(0, self.entry_qty - qty)
                if self.entry_qty == 0:
                    self.entry_price = None
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding else 0
        if qty == 0:
            self.entry_price = None
            self.entry_qty = 0
            self.plan = None
            self.hold_bars = 0
            self.tp_done = False
        # This batch's bar (absent on gap minutes: no new information, and
        # no orders are decided without a fresh close).
        bar = None
        for candidate in batch.get("bars", []):
            if candidate.get("symbol") == SYMBOL:
                bar = candidate
                break
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        self.ema_fast = self._ema(self.ema_fast, close, EMA_FAST)
        self.ema_slow = self._ema(self.ema_slow, close, EMA_SLOW)
        if state.warming_up:
            return []
        if qty > 0:
            self.hold_bars += 1
        n = len(self.closes)
        r5 = (close - self.closes[-6]) / self.closes[-6] * 10000 if n >= 6 else 0.0
        r60 = (close - self.closes[-61]) / self.closes[-61] * 10000 if n >= 61 else 0.0
        r120 = (close - self.closes[-121]) / self.closes[-121] * 10000 if n >= 121 else 0.0
        up = self.ema_fast > self.ema_slow
        crossed_down = (not up) and self.prev_up is True
        self.prev_up = up
        pnl_bps = (
            (close - self.entry_price) / self.entry_price * 10000
            if self.entry_price
            else 0.0
        )
        orders = []
        plan = self.plan
        # Scale-out in progress: one $100 tranche per bar until flat, unless
        # the hard stop is hit mid-exit, in which case the rest goes at once
        # instead of bleeding out over the next bars.
        if plan is not None and plan[0] == "out":
            if pnl_bps <= -CORE_STOP_BPS:
                orders.append(
                    {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": qty,
                        "max_slippage_bps": MAX_SLIP_BPS,
                    }
                )
                self.plan = None
                return orders
            order = self._sell_tranche(qty, close)
            if order is not None:
                orders.append(order)
            sold = sum(o["qty"] for o in orders if o["side"] == "sell")
            if qty - sold <= 0:
                self.plan = None
            return orders
        # Flat: entries.
        if qty == 0:
            core_dip = r5 <= -CORE_DIP_BPS and r120 > GUARD_BPS
            core_trend = up and r60 > TREND_R60_BPS
            if core_dip or core_trend:
                if state.cash >= TRANCHE:
                    orders.append(
                        {
                            "side": "buy",
                            "symbol": SYMBOL,
                            "notional_quote_units": TRANCHE,
                            "max_slippage_bps": MAX_SLIP_BPS,
                        }
                    )
                    self.plan = ("in", N_TRANCHES - 1, close)
                    self.tp_done = False
            elif r5 <= -SCALP_DIP_BPS:
                if state.cash >= SCALP_SIZE:
                    orders.append(
                        {
                            "side": "buy",
                            "symbol": SYMBOL,
                            "notional_quote_units": SCALP_SIZE,
                            "max_slippage_bps": MAX_SLIP_BPS,
                        }
                    )
                    self.plan = ("scalp",)
            return orders
        # Scale-in in progress: one $100 tranche per bar while the entry
        # still looks good (stop if the price ran away from the first fill).
        if plan is not None and plan[0] == "in":
            remaining, first_close = plan[1], plan[2]
            runaway = (close - first_close) / first_close * 10000 > SCALE_RUNAWAY_BPS
            if remaining > 0 and not runaway and state.cash >= TRANCHE:
                orders.append(
                    {
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": TRANCHE,
                        "max_slippage_bps": MAX_SLIP_BPS,
                    }
                )
                self.plan = (
                    ("in", remaining - 1, first_close) if remaining - 1 > 0 else None
                )
            else:
                self.plan = None
        is_scalp = plan is not None and plan[0] == "scalp"
        if qty == 0:
            return orders
        # Scalp exit: quick take-profit, tight stop, or time out.
        if is_scalp:
            if (
                pnl_bps >= SCALP_TP_BPS
                or pnl_bps <= -SCALP_SL_BPS
                or self.hold_bars >= SCALP_MAX_HOLD
            ):
                orders.append(
                    {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": qty,
                        "max_slippage_bps": MAX_SLIP_BPS,
                    }
                )
                self.plan = None
            return orders
        # Core exits: the hard stop and the max hold dump everything at
        # once; a partial take-profit banks two tranches at +60 bps and the
        # ride continues; a confirmed trend break scales out $100 at a time.
        if pnl_bps <= -CORE_STOP_BPS or self.hold_bars >= CORE_MAX_HOLD:
            orders.append(
                {
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": qty,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }
            )
            self.plan = None
        elif (
            not self.tp_done
            and self.plan is None
            and pnl_bps >= TP_BPS
        ):
            remaining_qty = qty
            for _ in range(TP_TRANCHES):
                order = self._sell_tranche(remaining_qty, close)
                if order is None:
                    break
                orders.append(order)
                remaining_qty -= order["qty"]
            self.tp_done = True
        elif crossed_down and r60 < 0:
            order = self._sell_tranche(qty, close)
            if order is not None:
                orders.append(order)
                if qty - order["qty"] > 0:
                    self.plan = ("out",)
        return orders


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
