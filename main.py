#!/usr/bin/env python3
"""Washout Turn Ensemble for hourly Solana bars (bars-replay/v1).

What this bot is trying to capture
----------------------------------
Hourly crypto moves are dominated by two very different kinds of
down-move. The first is the slow bleed: an orderly sequence of red
bars, each one modest, where buying early just funds the next leg
down. The second is capitulation: a fast, broad flush where several
percent disappear inside six hours, price ends up far below its
24-hour average, and short-term momentum indicators print extremes.
On the development window shipped with this competition's kit, the
second kind reliably bounced over the following 6-24 hours, and the
bounce was front-loaded: most of the recovery arrived in the first
day, after which the edge decayed into noise. This bot is built to
buy the flush, hold the snapback, and leave before the decay.

Entry logic (washout sleeve)
----------------------------
Three triggers compete for the same cash, ranked by strength so the
deepest dislocation is funded first when several symbols qualify on
the same bar:
  * Deviation: the close sits more than 3.5% under the 24h EMA and
    the latest bar has stopped closing down. Sized at 22% of equity.
  * RSI extreme: 14-bar RSI below 32 after a 6h fall over 2%, with
    the latest bar not still in free-fall. Sized at 17%.
  * Basket capitulation: the median symbol is down over 4.5% in six
    hours and this symbol is down over 4% in six hours, which flags
    market-wide liquidation before EMA deviation has stretched.
    Sized at 16%.
The stabilization condition matters: in local replay, buying the
first red bar of a flush underperformed waiting for one bar that
did not close lower, because the flush usually had a second leg.
If a held name nevertheless prints a second leg (6h return under
-7%) and then stabilizes, the bot scales in once toward 22% rather
than opening a shallower dip elsewhere; the deepest prints carried
the strongest bounce in every local variant that was tested.

Entry logic (gated trend sleeve)
--------------------------------
Prizes in this competition require beating buy-and-hold, so a pure
dip buyer loses every window that simply trends up. When the basket
median is up more than 2% over 24 hours, a symbol whose 6h EMA is
above its 24h EMA, with positive 12h momentum and RSI under 70,
earns a 16% trend position. Trend positions are tagged at entry and
managed on trend rules instead of bounce rules: a 9% take-profit
instead of 4%, a 3.2% trailing stop instead of 2.2%, no RSI exit,
and an exit if the EMA structure breaks while the trade is roughly
flat. Cutting a genuine trend at the bounce sleeve's +4% target was
the single biggest drag versus buy-and-hold in synthetic rally
windows, which is why the two sleeves exit differently.

Exits and risk limits
---------------------
Washout positions exit at +4% (take the front-loaded bounce), -6%
(the stop is deliberately wide: tighter stops were shaken out by
the second liquidation leg right before the turn), after 36 bars,
on a 2.2% trailing stop once up 2%, or into RSI-over-70 strength.
No symbol may exceed 24% of equity, inside the harness 25% weight
cap; buys spend at most 97% of cash, allocated in strength order,
and a sell's proceeds are never assumed to fund a same-bar buy.
Every order carries an 800 bps max-slippage bound, so a gap between
the decision close and the next open rejects the fill instead of
executing at a price the signal never saw. Round-trip cost (10 bps
fee, 5 bps slippage, pool impact on each side) is why the bot
trades dozens of times per window, not hundreds: hourly rebalancing
toward a target weight paid the spread so often that it erased the
bounce edge entirely in local tests.

Protocol, lookahead, determinism
--------------------------------
The bot speaks agent-fun/bars-replay/v1 on stdin/stdout: it reads the
hello message, then answers every batch message with exactly one
reply line of orders for that batch's seq. Decisions use only bars
already delivered, the account snapshot in the same batch, and
local state (entry bar, entry sleeve, peak close) accumulated from
earlier batches, so there is no lookahead: an order decided on bar
k is priced by the harness at bar k+1's open. Warm-up batches only
extend history and emit no orders. Nothing reads the clock, the
environment, files, the network, or a random source; ties in
candidate ranking break by symbol name. Two runs over the same bars
therefore produce byte-identical order flow. Lookbacks degrade
gracefully before a full day of history exists (returns use the
longest window available, EMAs seed at the first close, RSI
shortens), so the bot can act from about the seventh bar. If a
quiet window has produced almost no orders by bar 44, a small trend
core is allowed so the minimum-trade guardrail is not missed.
"""

import json
import sys

CAP_WEIGHT = 0.24
DEV_TRIGGER = 0.035
DEV_SIZE = 0.22
RSI_TRIGGER = 32.0
RSI_SIZE = 0.17
BASKET_FLUSH = -0.045
FLUSH_SIZE = 0.16
TREND_SIZE = 0.16
BOUNCE_TP = 0.04
TREND_TP = 0.09
STOP = 0.06
HOLD_LIMIT = 36
BOUNCE_TRAIL = 0.022
TREND_TRAIL = 0.032
SLIP_BPS = 800


def ema_of(values, span):
    weight = 2.0 / (span + 1.0)
    level = float(values[0])
    for v in values[1:]:
        level += weight * (v - level)
    return level


def rsi_of(values, period=14):
    if len(values) < 3:
        return 50.0
    period = min(period, len(values) - 1)
    up = 0.0
    down = 0.0
    for i in range(len(values) - period, len(values)):
        change = values[i] - values[i - 1]
        if change > 0:
            up += change
        else:
            down -= change
    if down == 0.0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + up / down)


def pct_change(values, hours):
    if len(values) < 2:
        return 0.0
    back = min(hours, len(values) - 1)
    return values[-1] / values[-1 - back] - 1.0


def median_of(vals):
    ordered = sorted(vals)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    return ordered[mid] if n % 2 else 0.5 * (ordered[mid - 1] + ordered[mid])


class WashoutBot:
    def __init__(self, hello):
        self.symbols = [entry["symbol"] for entry in hello["symbols"]]
        self.meta = {entry["symbol"]: entry for entry in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.history = {sym: [] for sym in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.held = {}
        self.since = {}
        self.sleeve = {}
        self.peak = {}
        self.sent = 0
        self.seq = -1

    def position_value(self, sym, qty):
        closes = self.history[sym]
        if not closes or qty == 0:
            return 0
        meta = self.meta[sym]
        scale = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return qty * closes[-1] * 10 ** self.quote_scale // scale

    def snapshot(self, sym):
        closes = self.history[sym]
        slow = ema_of(closes, 24)
        return {
            "r1": pct_change(closes, 1),
            "r6": pct_change(closes, 6),
            "r12": pct_change(closes, 12),
            "r24": pct_change(closes, 24),
            "dev": closes[-1] / slow - 1.0,
            "fast": ema_of(closes, 6),
            "slow": slow,
            "rsi": rsi_of(closes),
        }

    def decide(self, batch):
        self.seq = int(batch["seq"])
        for bar in batch["bars"]:
            if bar["symbol"] in self.history:
                self.history[bar["symbol"]].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.held = {}
        for pos in account["positions"]:
            sym = pos["symbol"]
            self.held[sym] = (int(pos["qty"]), int(pos["cost_quote_units"]))
            if sym not in self.since:
                self.since[sym] = self.seq
                self.sleeve.setdefault(sym, "wash")
                self.peak[sym] = self.history[sym][-1] if self.history[sym] else 0
        for sym in list(self.since):
            if sym not in self.held:
                del self.since[sym]
                self.sleeve.pop(sym, None)
                self.peak.pop(sym, None)
        for sym in self.held:
            if self.history[sym]:
                self.peak[sym] = max(self.peak.get(sym, 0), self.history[sym][-1])
        if self.seq < self.warmup or self.equity <= 0:
            return []
        ready = [s for s in self.symbols if len(self.history[s]) >= 2]
        if not ready:
            return []
        view = {s: self.snapshot(s) for s in ready}
        basket6 = median_of([view[s]["r6"] for s in ready])
        basket24 = median_of([view[s]["r24"] for s in ready])
        orders = []
        leaving = set()
        for sym in ready:
            if sym not in self.held:
                continue
            qty, cost = self.held[sym]
            if qty <= 0 or cost <= 0:
                continue
            f = view[sym]
            pnl = self.position_value(sym, qty) / cost - 1.0
            age = self.seq - self.since.get(sym, self.seq)
            peak = self.peak.get(sym, 0)
            draw = self.history[sym][-1] / peak - 1.0 if peak else 0.0
            trending = self.sleeve.get(sym) == "trend"
            target = TREND_TP if trending else BOUNCE_TP
            trail = TREND_TRAIL if trending else BOUNCE_TRAIL
            broken = trending and f["fast"] < f["slow"] and pnl > -0.01
            if (pnl > target or pnl < -STOP or age > HOLD_LIMIT
                    or (pnl > 0.02 and draw < -trail)
                    or (f["rsi"] > 70.0 and pnl > 0.008 and not trending)
                    or broken):
                orders.append(("sell", sym, qty))
                leaving.add(sym)
        if max(len(self.history[s]) for s in ready) < 7:
            self.sent += len(orders)
            return orders
        picks = []
        for sym in ready:
            if sym in leaving or sym in self.held:
                continue
            f = view[sym]
            size = 0.0
            strength = 0.0
            sleeve = None
            if f["dev"] < -DEV_TRIGGER and f["r1"] >= 0.0:
                size, strength, sleeve = DEV_SIZE, -f["dev"], "wash"
            if f["rsi"] < RSI_TRIGGER and f["r6"] < -0.02 and f["r1"] > -0.004:
                if RSI_SIZE > size:
                    size, sleeve = RSI_SIZE, "wash"
                strength = max(strength, (RSI_TRIGGER - f["rsi"]) / 100.0)
            if basket6 < BASKET_FLUSH and f["r6"] < -0.04 and f["r1"] > -0.008:
                if FLUSH_SIZE > size:
                    size, sleeve = FLUSH_SIZE, "wash"
                strength = max(strength, -f["r6"])
            # Trend gate needs a real 24h basket read, not a cold-start
            # partial window, or the first day can fake a rally signal.
            if (basket24 > 0.02 and len(self.history[sym]) >= 25
                    and f["fast"] > f["slow"]
                    and f["r12"] > 0.01 and f["rsi"] < 70.0):
                if TREND_SIZE > size:
                    size, sleeve = TREND_SIZE, "trend"
                strength = max(strength, 0.015)
            if size > 0.0:
                picks.append((strength, sym, min(CAP_WEIGHT, size), sleeve))
        if self.seq >= 44 and self.sent + len(orders) < 8 and not picks:
            for sym in ready:
                if sym in leaving or sym in self.held:
                    continue
                f = view[sym]
                if f["fast"] > f["slow"] or f["r12"] > -0.01:
                    picks.append((0.001, sym, 0.10, "trend"))
        cash_left = self.cash
        floor = 5 * 10 ** self.quote_scale
        for strength, sym, size, sleeve in sorted(picks, key=lambda p: (-p[0], p[1])):
            held_qty = self.held.get(sym, (0, 0))[0]
            room = int(CAP_WEIGHT * self.equity) - self.position_value(sym, held_qty)
            amount = min(int(size * self.equity), int(cash_left * 0.97), room)
            if amount >= floor:
                orders.append(("buy", sym, amount))
                cash_left -= amount
                self.sleeve[sym] = sleeve
        for sym in ready:
            if sym in self.held and sym not in leaving \
                    and self.sleeve.get(sym) != "trend":
                f = view[sym]
                qty, _ = self.held[sym]
                weight_now = self.position_value(sym, qty) / self.equity
                if weight_now < 0.15 and f["r6"] < -0.07 and f["r1"] >= 0.0:
                    room = int(CAP_WEIGHT * self.equity) - self.position_value(sym, qty)
                    amount = min(int((0.22 - weight_now) * self.equity),
                                 int(cash_left * 0.97), room)
                    if amount >= floor:
                        orders.append(("buy", sym, amount))
                        cash_left -= amount
        self.sent += len(orders)
        return orders[:16]


def main():
    bot = None
    counter = 0
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "hello":
            bot = WashoutBot(msg)
        elif kind == "batch" and bot is not None:
            wire = []
            for side, sym, amount in bot.decide(msg):
                counter += 1
                item = {"side": side, "client_id": "o%d" % counter, "symbol": sym}
                if side == "buy":
                    item["notional_quote_units"] = str(amount)
                else:
                    item["qty"] = str(amount)
                item["max_slippage_bps"] = SLIP_BPS
                wire.append(item)
            reply = {"type": "reply", "seq": msg["seq"], "orders": wire}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
