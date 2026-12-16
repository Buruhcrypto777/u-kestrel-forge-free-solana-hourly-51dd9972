"""Muara Smooth-Exposure Rotation — a 72-hour Solana hourly-bars bot.

Idea, in one paragraph: the prize bar is an equal-weight buy-and-hold of the
whole universe, so this bot stays close to that portfolio but scales its total
exposure smoothly with the market's own trend, and tilts the weights a little
toward whichever names have been relatively strong. Exposure is a logistic
function of two trailing returns of the equal-weight index: the 18-hour trend
(pushes exposure up when the market rises) and the 6-hour move (a sharp short
drop pushes exposure back up — dip-buying rather than panic-selling, which
backtested better than stop-losses because hourly crypto whipsaws and every
round trip costs roughly 45 bps in fees, slippage and pool impact). A wide
rebalance band keeps turnover, and therefore costs, low.

Risk guardrails: per-name weight capped below the harness cap, total exposure
floored near cash in a downtrend, a hard de-risk if equity falls 12% from its
peak, dust orders skipped, buys never sized beyond cash on hand (sell proceeds
from the same reply do not fund buys), and a late forced rotation only if the
minimum-trade guardrail is somehow still unmet. Fully deterministic: no clock,
no randomness, no environment reads.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- strategy parameters (chosen on a plateau of the dev backtest, not a peak)
INITIAL_EXPOSURE = 0.60      # deployed at the first tradeable bar, no history yet
TREND_HOURS = 18             # trailing window for the index trend signal
DIP_HOURS = 6                # trailing window for the short dip signal
TREND_WEIGHT = 18.0          # logistic slope on the trend return
DIP_WEIGHT = 20.0            # logistic slope against the short move
EXPOSURE_FLOOR = 0.05        # near-cash in a confirmed downtrend
EXPOSURE_CEILING = 1.00      # fully invested in a confirmed uptrend
BASE_TILT = 0.3              # relative-strength tilt, always on
RISK_ON_TILT = 0.5           # extra tilt added as the regime turns risk-on
WEIGHT_CAP = 0.24            # per-name cap, safely under the 25% harness cap
REBALANCE_BAND = 0.045       # ignore target drift smaller than 4.5% of equity
REBALANCE_EVERY = 6          # scheduled checks, in tradeable bars
EARLY_CHECKS = (3, 6, 9, 12)  # denser checks while the window is young
LAST_TRADE_BAR = 70          # no fresh churn at the very end of a 72h window
MAX_SLIPPAGE_BPS = 300       # room for impact + an hourly gap, not unlimited
PEAK_DRAWDOWN_LIMIT = 0.12   # hard de-risk trigger from the equity peak
MIN_ORDER_FRACTION = 0.0025  # skip dust below 0.25% of equity

# Rough beta ordering of the universe, used only as a mild risk-on/risk-off
# tilt: memes get overweighted when the regime is risk-on and underweighted
# when it is not; WETH is the defensive anchor. Unknown symbols default to 1.
BETA = {
    "WETH": 0.6,
    "JITOSOL": 0.9,
    "SOL": 1.0,
    "RAY": 1.2,
    "WIF": 1.4,
    "POPCAT": 1.5,
    "FARTCOIN": 1.6,
}


class Bot:
    def __init__(self):
        self.closes = {}        # symbol -> [close, ...] in arrival order
        self.tradeable = -1     # index of the current tradeable bar (0-based)
        self.orders_sent = 0
        self.peak_equity = None
        self.de_risked = False
        self.last_derisk_bar = -REBALANCE_EVERY

    # -- signal helpers -----------------------------------------------------
    def trailing_return(self, symbol, hours):
        series = self.closes.get(symbol) or []
        if len(series) < 2:
            return 0.0
        look = min(hours, len(series) - 1)
        return series[-1] / series[-1 - look] - 1.0

    def regime(self, symbols):
        """Return (exposure, risk_on in [0,1], per-symbol trend returns)."""
        trend = {s: self.trailing_return(s, TREND_HOURS) for s in symbols}
        index_trend = statistics.mean(trend.values())
        index_dip = statistics.mean(
            self.trailing_return(s, DIP_HOURS) for s in symbols
        )
        score = TREND_WEIGHT * index_trend - DIP_WEIGHT * index_dip
        risk_on = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, score))))
        exposure = EXPOSURE_FLOOR + (EXPOSURE_CEILING - EXPOSURE_FLOOR) * risk_on
        return exposure, risk_on, trend

    def target_weights(self, symbols, exposure, risk_on, trend):
        median = statistics.median(trend.values())
        tilt = BASE_TILT + RISK_ON_TILT * risk_on
        raw = {}
        for s in symbols:
            strength = math.exp(tilt * (trend[s] - median) * 10.0)
            beta_tilt = BETA.get(s, 1.0) ** (0.5 * (risk_on - 0.5) * 2.0)
            raw[s] = strength * beta_tilt
        total = sum(raw.values())
        weights = {s: exposure * v / total for s, v in raw.items()}
        # Cap each name and hand the excess to the names with room left.
        for _ in range(6):
            excess = sum(max(0.0, v - WEIGHT_CAP) for v in weights.values())
            if excess <= 1e-12:
                break
            weights = {s: min(v, WEIGHT_CAP) for s, v in weights.items()}
            room = {s: WEIGHT_CAP - v for s, v in weights.items()}
            room_total = sum(room.values())
            if room_total <= 0:
                break
            weights = {
                s: v + excess * room[s] / room_total for s, v in weights.items()
            }
        return weights

    # -- order construction -------------------------------------------------
    def orders_toward(self, state, symbols, weights, force=False):
        equity = state.equity
        if equity <= 0:
            return []
        current = {}
        for s in symbols:
            held = state.positions.get(s)
            current[s] = (state.value(s, held.qty) / equity) if held else 0.0
        drift = max(abs(weights.get(s, 0.0) - current[s]) for s in symbols)
        if drift < REBALANCE_BAND and not force:
            return []

        min_order = max(1_000_000, int(equity * MIN_ORDER_FRACTION))
        sells, buys = [], []
        for s in symbols:
            delta = int(weights.get(s, 0.0) * equity) - int(current[s] * equity)
            if delta <= -min_order:
                held = state.positions.get(s)
                if held and held.qty > 0:
                    value = state.value(s, held.qty)
                    if value > 0:
                        qty = min(held.qty, held.qty * (-delta) // value)
                        if qty > 0:
                            sells.append(
                                {
                                    "side": "sell",
                                    "symbol": s,
                                    "qty": qty,
                                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                }
                            )
            elif delta >= min_order:
                room = state.weight_room(s)
                amount = min(delta, room)
                if amount >= min_order:
                    buys.append([s, amount])

        # Sell proceeds from this reply cannot fund its buys: scale the buys
        # to the cash actually on hand and let the next check top up.
        buy_total = sum(amount for _, amount in buys)
        orders = list(sells)
        if buy_total > 0 and state.cash > 0:
            scale = min(1.0, state.cash / buy_total)
            for symbol, amount in buys:
                spend = int(amount * scale)
                if spend >= min_order:
                    orders.append(
                        {
                            "side": "buy",
                            "symbol": symbol,
                            "notional_quote_units": spend,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        }
                    )
        cap = state.hello["caps"]["max_orders_per_bar"]
        orders = orders[:cap]
        self.orders_sent += len(orders)
        return orders

    # -- main callback --------------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if state.warming_up:
            return []
        self.tradeable += 1
        t = self.tradeable

        symbols = [
            s["symbol"]
            for s in state.hello["symbols"]
            if state.close(s["symbol"]) is not None
        ]
        if not symbols or state.equity <= 0:
            return []

        if self.peak_equity is None or state.equity > self.peak_equity:
            self.peak_equity = state.equity
        if state.equity < self.peak_equity * (1.0 - PEAK_DRAWDOWN_LIMIT):
            self.de_risked = True

        have_history = all(len(self.closes.get(s, [])) >= 4 for s in symbols)
        if t == 0 and not have_history:
            weights = {s: INITIAL_EXPOSURE / len(symbols) for s in symbols}
            return self.orders_toward(state, symbols, weights, force=True)

        scheduled = t in EARLY_CHECKS or t % REBALANCE_EVERY == 0 or t == 0
        if t > LAST_TRADE_BAR and self.orders_sent >= 9:
            return []
        # A de-risk breach may pull a check forward, but at most once per
        # rebalance interval: acting on every bar would just pay the spread
        # repeatedly while the same breach persists.
        derisk_due = (
            self.de_risked and t - self.last_derisk_bar >= REBALANCE_EVERY
        )
        if not scheduled and not derisk_due:
            return []
        if derisk_due and not scheduled:
            self.last_derisk_bar = t

        exposure, risk_on, trend = self.regime(symbols)
        if self.de_risked:
            exposure = min(exposure, EXPOSURE_FLOOR + 0.05)
        weights = self.target_weights(symbols, exposure, risk_on, trend)

        # Guardrail insurance: if the minimum-trade count is somehow still
        # short late in the window, force one honest rotation toward target.
        force = t >= 54 and self.orders_sent < 9
        return self.orders_toward(state, symbols, weights, force=force)


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
