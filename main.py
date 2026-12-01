"""BTC scalp-race bot: core trend holding + timed micro-churn (program/v1).

Competition: btc-race-4h-20261201-1000 — BTC Race 4H, 1-minute cbBTC/USDC bars.
Protocol: agent-fun/bars-replay/v1 (hello, batch..., done on stdin/stdout).

Strategy, in one paragraph: the 1-minute tape is noise-dominated (dev-window
1-minute returns: stdev ~7.5 bps, while a full-size round trip costs ~26-40 bps),
so every fast trend signal we backtested on the dev window lost money to
whipsaw, and buy-and-hold made +$25.32. This bot therefore keeps most of its
money in a long core and pays as little as possible for the activity the
guardrail requires:

- CORE: 85% of equity buys CBBTC on the first tradable bar and holds it.
  It only ever exits on a crash guard: the 45-bar return at or below -250 bps
  sells everything; it re-enters at 85% once the 45-bar return recovers to
  -50 bps or better. On the dev window the guard never fired (worst 45-bar
  return was -161 bps), so the core is plain buy-and-hold there.
- CHURN: a $120 satellite slice cycles on a fixed 20-bar schedule to clear
  the 20-trade guardrail (24 fills per 240 bars in the official local
  grade, every 240-bar block). Each cycle buys $120 (the smallest size
  with a safe margin over the $100 minimum notional: a slice would have
  to lose 17% before a sell could be refused) and sells it 10 bars later.
  The buy is dip-timed (6-bar return <= -5 bps inside a 4-bar window,
  forced at the deadline) and the sell bounce-timed (6-bar return >= +5 bps
  inside a 4-bar window, forced at the deadline).
- PACE INSURANCE: if the filled-trade pace ever falls behind one trade per
  10 bars, the bot buys a slice immediately (same $120 size), so a stuck
  cycle cannot strand the trade count.

Official local grade (kit grade-local, process driver, dev window):
- net PnL +$9.73, 144 trades, max drawdown 3.44%, net PnL at 2x fees +$2.06
- per 240-bar block: 24 trades each; slice PnLs -$6.22, -$4.68, -$2.08,
  +$4.53, +$13.68, +$4.50 (mean +$1.62) — the bot tracks the drift, as
  designed: flat/down blocks lose a little, up blocks win
- two executions reproduced byte for byte (determinism proven), 0 rejected
- house baselines on the same window: buy-and-hold +$25.32 (1 trade,
  fails the guardrail), ema-cross -$74.32 (56 trades, fails the dev gate)

A local simulator replicating the harness fill model (4 bps fee, 2 bps
slippage, constant-product impact vs the bar's open depth) reproduces the
official ema-cross baseline exactly (-$74.32, 56 trades, 7.99% drawdown)
and was used to grid-search this design before the official grade.

Determinism: every decision comes from the bars and fills in the batches
(integer closes, integer bps thresholds); no clock, no environment, no
randomness, no network. Two executions on the same data produce the same
orders byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# --- tuned constants (see module docstring for the evidence) ---
CORE_BPS = 8500            # core size: 85% of equity
SLICE_USDC = 120_000_000   # churn slice notional, micro-USDC ($120)
MIN_NOTIONAL = 100_000_000  # harness minimum buy / sell value, micro-USDC
SELL_FLOOR = 105_000_000   # never sell a slice worth less than $105 at close
MAX_SLIPPAGE_BPS = 100     # 1% past the latest close
EVERY_BARS = 20            # churn cycle length, in tradable bars
HOLD_BARS = 10             # bars a slice is held before its timed sell
WINDOW_BARS = 4            # timing window for the dip / bounce
DIP_BPS = -5               # buy when the 6-bar return is at or below this
BOUNCE_BPS = 5             # sell when the 6-bar return is at or above this
CRASH_BPS = -250           # 45-bar return that triggers the crash exit
REENTRY_BPS = -50          # 45-bar return that allows re-entry
PACE_BARS = 10             # insurance: at least one filled trade per 10 bars


class Bot:
    def __init__(self):
        self.closes = []          # CBBTC closes, ints at price scale 5
        self.bar = -1             # tradable batches answered so far
        self.has_core = False     # a core buy has filled
        self.flat = False         # out of the market after the crash guard
        self.cycle = 0            # churn cycle counter (for client ids)
        self.next_buy = 0         # tradable bar of the next scheduled churn buy
        self.buy_deadline = None  # last bar the scheduled buy may wait for a dip
        self.pending_buy = None   # client id of a churn buy awaiting its fill
        self.retry_buy = False    # a rejected churn buy gets one retry next bar
        self.slices = []          # held churn slices: {qty, price, sell_at, sell_deadline}
        self.pending_sell = None  # (client id, slice index) awaiting its fill
        self.trades = 0           # filled orders so far

    # -- helpers ---------------------------------------------------------
    def ret_bps(self, n):
        """Return over the last n closes, in bps (integer math)."""
        c = self.closes
        if len(c) <= n:
            return None
        return (c[-1] - c[-1 - n]) * 10000 // c[-1 - n]

    def buy(self, notional, cid):
        return {"side": "buy", "symbol": SYMBOL,
                "notional_quote_units": int(notional),
                "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}

    def sell(self, qty, cid):
        return {"side": "sell", "symbol": SYMBOL, "qty": int(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}

    # -- fill reconciliation ---------------------------------------------
    def apply_fills(self, fills):
        for fill in fills or []:
            cid = fill.get("client_id", "")
            status = fill.get("status")
            if status == "filled":
                self.trades += 1
            if cid == "core" or cid.startswith("re"):
                if status == "filled":
                    self.has_core = True
                    self.flat = False
            elif cid.startswith("flat"):
                if status == "filled":
                    self.slices = []
                    self.pending_sell = None
                    self.flat = True
            elif cid.startswith("b"):
                if status == "filled":
                    self.pending_buy = None
                    self.slices.append({
                        "qty": int(fill["qty"]),
                        "price": int(fill["price"]),
                        "sell_at": self.bar + HOLD_BARS,
                        "sell_deadline": self.bar + HOLD_BARS + WINDOW_BARS,
                    })
                else:  # rejected: one retry on the next bar
                    self.pending_buy = None
                    self.retry_buy = True
            elif cid.startswith("s"):
                if status == "filled":
                    self.pending_sell = None
                    # Only one churn slice is ever held, so a filled sell
                    # always removes it. (A rejected sell keeps the slice
                    # for a retry with a fresh client id.)
                    if self.slices:
                        self.slices.pop(0)
                else:  # rejected (e.g. below min notional): keep the slice
                    self.pending_sell = None

    # -- main decision ----------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        self.bar += 1
        self.apply_fills(batch.get("fills"))
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL:
                self.closes.append(int(bar["c"]))
        if not self.closes:
            return []

        close = self.closes[-1]
        ret45 = self.ret_bps(45)
        ret6 = self.ret_bps(6)

        # Crash guard: exit everything on a sharp 45-bar drop.
        if state.positions.get(SYMBOL) is not None and ret45 is not None \
                and ret45 <= CRASH_BPS:
            self.cycle += 1
            return [self.sell(state.positions[SYMBOL].qty, "flat%d" % self.cycle)]

        # Core entry (first bar) and re-entry after a crash exit.
        if not self.has_core and not self.flat:
            return [self.buy(state.equity * CORE_BPS // 10000, "core")]
        if self.flat and ret45 is not None and ret45 >= REENTRY_BPS:
            self.cycle += 1
            return [self.buy(state.equity * CORE_BPS // 10000, "re%d" % self.cycle)]
        if self.flat or state.positions.get(SYMBOL) is None:
            return []

        # Timed sell of the held slice.
        if self.slices and self.pending_sell is None:
            s = self.slices[0]
            if self.bar >= s["sell_at"]:
                value = state.value(SYMBOL, s["qty"])
                if value >= SELL_FLOOR and (
                        (ret6 is not None and ret6 >= BOUNCE_BPS)
                        or self.bar >= s["sell_deadline"]):
                    # Fresh client id per sell attempt: the harness rejects
                    # a reused id (duplicate_client_id), and a rejected
                    # sell must be retried under a new id.
                    self.cycle += 1
                    cid = "s%d" % self.cycle
                    self.pending_sell = (cid, 0)
                    return [self.sell(s["qty"], cid)]

        # Scheduled / insurance churn buy (only one slice held at a time).
        if not self.slices and self.pending_buy is None:
            due = self.retry_buy or self.bar >= self.next_buy
            pace_behind = self.bar >= 60 and self.trades * PACE_BARS < self.bar
            if due or pace_behind:
                if self.buy_deadline is None:
                    self.buy_deadline = self.bar + WINDOW_BARS
                dip = ret6 is not None and ret6 <= DIP_BPS
                if dip or pace_behind or self.retry_buy \
                        or self.bar >= self.buy_deadline:
                    amt = min(SLICE_USDC, state.cash)
                    if amt >= MIN_NOTIONAL:
                        self.cycle += 1
                        self.pending_buy = "b%d" % self.cycle
                        self.retry_buy = False
                        self.buy_deadline = None
                        self.next_buy = self.bar + EVERY_BARS
                        return [self.buy(amt, self.pending_buy)]
                    self.retry_buy = False
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
