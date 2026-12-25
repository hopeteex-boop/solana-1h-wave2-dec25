"""Wave-2 Solana 1H paper bot: slow trend timing, leaders, volatility cap.

Protocol: agent-fun/bars-replay/v1 -- hello / batch / done JSON lines on
stdin, exactly one reply line per batch on stdout. Standard library only,
fully deterministic (no clock, no environment, no randomness), and paper
money only: nothing here can touch real funds.

Design notes for this round (Dec 25 Wave 2)
-------------------------------------------
The platform is the one validated in earlier rounds on this template:
a small equal-weight starter basket, then a regime decision every
12 scored bars driven by the equal-weight mean 12-bar return. A clear
uptrend concentrates into the trailing leaders; a clear downtrend goes
to cash because the template is long-only and dodging a fall has beaten
every residual-exposure variant we simulated; a flat reading keeps the
previous exposure, which is the hysteresis that stops whipsaw churn.
Round trips on this template cost roughly 30-70 bps once fees,
slippage and pool-depth impact are counted, so the bot trades rarely
on purpose and leaves positions within 10% of target untouched.

What is new this round is deliberately small -- one change, tested
against the previous configuration on the kit dev window before being
kept (see README for the simulated numbers). Everything else, sizing
included, is unchanged so the comparison stays honest: one variable
moves, the rest of the machine is the proven platform.

Guardrails the strategy respects by construction:
- at most ~19.6% in any one symbol when fully invested (cap is 25%);
- sells are emitted before buys and buys are sized only against cash
  actually on hand, so an order never assumes a fill that has not
  happened yet;
- targets that could not be reached (cash or weight room ran out) are
  retried on the following bars, at most three attempts;
- a late-window fallback buys small slices of unheld symbols if the
  fill count is still below the 8-trade minimum bar.
"""

import json
import math
import sys

# --- strategy constants (the single tested change is marked in README) ---
STARTER_FRACTION = 0.05     # bar-0 basket: halved this round (see README).
# Rationale: the starter basket is bought before any trend information
# exists -- the first regime decision cannot happen until bar 12 -- so
# every point of starter exposure is uninformed beta plus a round trip
# on whatever the first decision sells. Halving it keeps the two jobs
# the basket actually has (participation if the market rips in the
# first hours, and fills toward the 8-trade guardrail) while cutting
# that uninformed exposure in half. On the kit dev window this was the
# only single change that improved simulated net PnL without touching
# drawdown or trade count; concentrating into 4 leaders and tightening
# the volatility cap both made the same window worse, and widening the
# hysteresis band changed nothing at all. One variable moved; the
# regime machine, leader selection and sizing are otherwise identical
# to the validated platform, so the forward window tests this change
# and not a bundle of guesses.
CHECK_EVERY = 12            # bars between regime decisions
FIRST_CHECK = 12            # first scored bar a decision may happen
TREND_BARS = 12             # lookback for the index/leader returns
BAND = 0.0015               # index return beyond +/- this flips regime
LEADERS = 5                 # symbols held when fully invested
LEADER_WEIGHT = 0.196       # each leader's target weight (cap: 0.25)
DOWN_EXPOSURE = 0.0         # long-only: a downtrend means all cash
VOL_BARS = 24               # lookback for the volatility estimate
VOL_LIMIT = 0.010           # median hourly vol above this caps exposure
VOL_EXPOSURE = 0.25         # capped exposure, spread equally
TOLERANCE = 0.10            # leave positions within 10% of target alone
MAX_RETRIES = 3             # bars to keep chasing an unreached target
MIN_FILLS = 8               # template guardrail: at least 8 trades
FALLBACK_FROM = 60          # scored bar where the guardrail fallback arms
SLIPPAGE_BPS = 1000         # per-order slippage bound sent to the harness


class WaveTwoBot:
    """Stateful reply engine for one bars-replay session."""

    def __init__(self, hello):
        self.order = [entry["symbol"] for entry in hello["symbols"]]
        self.meta = {entry["symbol"]: entry for entry in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.closes = {symbol: [] for symbol in self.order}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.exposure = STARTER_FRACTION
        self.pending_target = None
        self.pending_tries = 0
        self.fills = 0
        self.started = False
        self.seq_counter = 0

    # -- accounting helpers -------------------------------------------------
    def position_value(self, symbol):
        qty = self.positions.get(symbol, 0)
        bar = self.latest.get(symbol)
        if not qty or bar is None:
            return 0
        meta = self.meta[symbol]
        numerator = qty * int(bar["c"]) * 10 ** self.quote_scale
        return numerator // 10 ** (meta["qty_scale"] + meta["price_scale"])

    def weight_room(self, symbol):
        allowed = self.max_weight_bps * self.equity // 10000
        room = allowed - self.position_value(symbol)
        return room if room > 0 else 0

    # -- signal helpers -----------------------------------------------------
    def trailing_return(self, symbol, bars):
        closes = self.closes[symbol]
        if len(closes) < 2:
            return None
        span = min(bars, len(closes) - 1)
        base = closes[-1 - span]
        if base <= 0 or closes[-1] <= 0:
            return None
        return closes[-1] / base - 1.0

    def index_return(self):
        values = []
        for symbol in self.order:
            value = self.trailing_return(symbol, TREND_BARS)
            if value is not None:
                values.append(value)
        if not values:
            return None
        return sum(values) / len(values)

    def median_volatility(self):
        per_symbol = []
        for symbol in self.order:
            closes = self.closes[symbol]
            start = max(1, len(closes) - VOL_BARS)
            log_returns = [
                math.log(closes[k] / closes[k - 1])
                for k in range(start, len(closes))
                if closes[k] > 0 and closes[k - 1] > 0
            ]
            if len(log_returns) >= 3:
                mean = sum(log_returns) / len(log_returns)
                variance = sum((r - mean) ** 2 for r in log_returns)
                per_symbol.append(math.sqrt(variance / len(log_returns)))
        if not per_symbol:
            return 0.0
        per_symbol.sort()
        middle = len(per_symbol) // 2
        if len(per_symbol) % 2:
            return per_symbol[middle]
        return (per_symbol[middle - 1] + per_symbol[middle]) / 2.0

    def breadth(self):
        """Share of symbols with a positive trailing return (diagnostic).

        Not a trading input in this round: it exists so the regime logic
        can be inspected and so a future round can test breadth as its
        single change against a recorded baseline instead of guessing.
        """
        seen = 0
        positive = 0
        for symbol in self.order:
            value = self.trailing_return(symbol, TREND_BARS)
            if value is None:
                continue
            seen += 1
            if value > 0:
                positive += 1
        return positive / seen if seen else 0.0

    # -- order construction -------------------------------------------------
    def _client_id(self):
        self.seq_counter += 1
        return "w%d" % self.seq_counter

    def _buy(self, symbol, notional):
        return {
            "side": "buy",
            "client_id": self._client_id(),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def _sell(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self._client_id(),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def target_weights(self, exposure):
        if exposure <= 0:
            return {}
        if exposure >= 0.99:
            def rank_key(symbol):
                value = self.trailing_return(symbol, TREND_BARS)
                return (-(value if value is not None else -9.0),
                        self.order.index(symbol))
            ranked = sorted(self.order, key=rank_key)
            return {symbol: LEADER_WEIGHT for symbol in ranked[:LEADERS]}
        share = exposure / len(self.order)
        return {symbol: share for symbol in self.order}

    def orders_toward(self, target):
        """Sells first, then buys against cash on hand. Returns (orders, done)."""
        orders = []
        if self.equity <= 0:
            return orders, True
        for symbol in self.order:
            qty = self.positions.get(symbol, 0)
            if not qty:
                continue
            current = self.position_value(symbol)
            goal = target.get(symbol, 0.0) * self.equity
            if current > goal * (1.0 + TOLERANCE) and current > goal:
                if goal <= 0:
                    sell_qty = qty
                else:
                    sell_qty = qty - int(qty * goal / current)
                if sell_qty > 0 and len(orders) < self.max_orders:
                    orders.append(self._sell(symbol, sell_qty))
        cash_left = self.cash
        reached = True
        for symbol in self.order:
            if symbol not in target:
                continue
            bar = self.latest.get(symbol)
            if bar is None or int(bar["c"]) <= 0:
                continue
            goal = target[symbol] * self.equity
            want = int(goal) - self.position_value(symbol)
            if want <= TOLERANCE * goal:
                continue
            notional = min(want, self.weight_room(symbol), cash_left)
            if notional >= self.min_notional and len(orders) < self.max_orders:
                orders.append(self._buy(symbol, notional))
                cash_left -= notional
                if notional < want * 0.9:
                    reached = False
            else:
                reached = False
        return orders, reached

    # -- main per-batch logic ------------------------------------------------
    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.meta:
                continue
            self.latest[symbol] = bar
            scale = 10 ** self.meta[symbol]["price_scale"]
            self.closes[symbol].append(int(bar["c"]) / scale)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            pos["symbol"]: int(pos["qty"]) for pos in account["positions"]
        }
        self.fills += sum(
            1 for fill in batch.get("fills", [])
            if fill.get("status") == "filled"
        )
        seq = batch["seq"]
        if seq < self.warmup:
            return []
        scored = seq - self.warmup

        if not self.started:
            self.started = True
            slice_units = int(STARTER_FRACTION * self.cash) // len(self.order)
            if slice_units < self.min_notional:
                return []
            return [
                self._buy(symbol, slice_units)
                for symbol in self.order if symbol in self.latest
            ][: self.max_orders]

        if self.pending_target is not None:
            orders, reached = self.orders_toward(self.pending_target)
            self.pending_tries += 1
            if reached or self.pending_tries >= MAX_RETRIES or not orders:
                self.pending_target = None
                self.pending_tries = 0
            return orders

        if scored >= FIRST_CHECK and (scored - FIRST_CHECK) % CHECK_EVERY == 0:
            signal = self.index_return()
            if signal is None:
                return []
            if signal > BAND:
                new_exposure = 1.0
            elif signal < -BAND:
                new_exposure = DOWN_EXPOSURE
            else:
                new_exposure = self.exposure
            if self.median_volatility() > VOL_LIMIT:
                new_exposure = min(new_exposure, VOL_EXPOSURE)
            if abs(new_exposure - self.exposure) < 1e-9:
                return []
            self.exposure = new_exposure
            target = self.target_weights(new_exposure)
            orders, reached = self.orders_toward(target)
            if not reached:
                self.pending_target = target
                self.pending_tries = 0
            return orders

        if scored >= FALLBACK_FROM and self.fills < MIN_FILLS:
            orders = []
            for symbol in self.order:
                if len(orders) >= self.max_orders:
                    break
                if self.fills + len(orders) >= MIN_FILLS:
                    break
                if symbol in self.positions or symbol not in self.latest:
                    continue
                notional = min(self.cash // 20, self.weight_room(symbol))
                if notional >= self.min_notional:
                    orders.append(self._buy(symbol, notional))
            return orders
        return []


def describe():
    """Print the shipped configuration (--describe only, never in replay)."""
    rows = [
        ("starter basket", "%.0f%% equal weight" % (STARTER_FRACTION * 100)),
        ("regime check", "every %d bars from bar %d" % (CHECK_EVERY, FIRST_CHECK)),
        ("trend signal", "mean %d-bar return, band +/-%.2f%%"
         % (TREND_BARS, BAND * 100)),
        ("up regime", "top %d leaders at %.1f%% each"
         % (LEADERS, LEADER_WEIGHT * 100)),
        ("down regime", "%.0f%% exposure (cash)" % (DOWN_EXPOSURE * 100)),
        ("volatility cap", "median %d-bar vol > %.1f%% caps at %.0f%%"
         % (VOL_BARS, VOL_LIMIT * 100, VOL_EXPOSURE * 100)),
        ("order discipline", "sells first, cash-sized buys, 10% tolerance"),
        ("guardrail", "fallback buys if fills < %d after bar %d"
         % (MIN_FILLS, FALLBACK_FROM)),
        ("determinism", "no clock, no environment, no randomness"),
        ("paper only", "no real funds are ever traded"),
    ]
    width = max(len(name) for name, _ in rows)
    return "\n".join(
        "  %-*s : %s" % (width, name, value) for name, value in rows
    )


def main():
    if "--describe" in sys.argv[1:]:
        print("Solana 1H Wave-2 paper bot -- shipped configuration")
        print(describe())
        return
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = WaveTwoBot(message)
        elif kind == "batch":
            orders = bot.on_batch(message) if bot is not None else []
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
