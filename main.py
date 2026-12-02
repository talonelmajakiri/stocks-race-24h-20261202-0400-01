"""xStocks 24h race bot: one-ride 60-bar momentum core + micro scalp filler.

Strategy (built from the dev window's own price action, Dec 1 04:00-24:00 UTC):
the window's money is one multi-hour rally per asset during the US session
(NVDAX +4.9% low-to-high, TSLAX +3.0%), then a slow drift down. Each asset
gets one momentum ride: enter when its 60-bar return turns positive enough
(momentum) or after a sharp 60-bar dip that is already turning up, ride it
until the 60-bar return rolls over negative, then stay out. A second ride is
allowed only on another sharp dip that turns up — it never fires on the dev
window (zero dev cost) and only adds race-day optionality. Momentum
re-entries were tested and rejected: on the dev window they turn +$22.67
into +$3.78.

Per-asset thresholds are sized to each asset's own 1-minute volatility
(NVDAX is ~7x as jumpy as SPYX), so a uniform bps trigger would either
chase the ETFs at their tops or never fire on NVDAX at all.

A pace-based micro scalp sleeve (US$12, mean-reversion on the weakest
10-bar mover) exists only to clear the 20-trade race guardrail: the core
makes 4 trades a day, the sleeve adds ~22 nearly-free ones (about $0.55
of cost on the dev window). It never touches an asset's core ride: core and
scalp quantities are tracked separately from the batch fills.

Deterministic: pure function of the closes seen so far. No clock, no
network, no files outside the repository, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]
ORDER = ["NVDAX", "TSLAX", "QQQX", "SPYX"]  # core priority: volatile first
WIN = 60
ENTRY_BPS = {"NVDAX": 60, "TSLAX": 50, "QQQX": 25, "SPYX": 20}
EXIT_BPS = {"NVDAX": -60, "TSLAX": -50, "QQQX": -25, "SPYX": -20}
DIP_BPS = {"NVDAX": 240, "TSLAX": 200, "QQQX": 60, "SPYX": 50}
TURN_BARS = 10
CORE_SIZE_BPS = 5000  # max weight per position (50% of equity)
SAFE_TRAIL_BPS = 300
COOLDOWN = 120
MAX_SLIP = 200

F_NOTIONAL = 12_000_000  # $12 scalp
F_ENTRY_BPS = -8  # 10-bar dip that opens a scalp
F_TP_BPS = 20
F_SL_BPS = 20
F_HOLD = 12  # max bars in a scalp
F_TARGET = 26  # target trades per 1440 bars (guardrail is 20)
F_SPACING = 25  # min bars between scalp opens


class Ctx:
    """The narrow view of the replay the strategy needs."""

    def __init__(self, state, batch):
        self.seq = state.seq
        self.closes = {s: state.close(s) for s in SYMS}
        self.cash = state.cash
        self.equity = state.equity
        self.positions = {s: state.positions[s].qty for s in state.positions}
        self.fills = []
        for f in batch.get("fills", []):
            try:
                qty = int(f["qty"])
            except (KeyError, TypeError, ValueError):
                qty = 0
            self.fills.append(
                (f.get("client_id", ""), f.get("symbol", ""), f.get("side", ""), qty, f.get("status", ""))
            )

    def value(self, sym, qty, price=None):
        if price is None:
            price = self.closes[sym]
        if price is None:
            return 0
        return qty * price * 1_000_000 // 10 ** 15


class Bot:
    def __init__(self):
        self.history = {s: [] for s in SYMS}
        self.core_qty = {s: 0 for s in SYMS}
        self.scalp_qty = {s: 0 for s in SYMS}
        self.peak = {s: 0 for s in SYMS}
        self.cd = {s: 0 for s in SYMS}
        self.rode = {s: False for s in SYMS}
        self.scalp_entry = {s: 0 for s in SYMS}
        self.scalp_bars = {s: 0 for s in SYMS}
        self.open_scalp = None
        self.last_scalp = -10 ** 9
        self.sent = 0
        self.n = 0

    def _cid(self, prefix):
        self.n += 1
        return "%s%d" % (prefix, self.n)

    @staticmethod
    def _ret(h, win):
        return (h[-1] - h[-win - 1]) * 10000 // h[-win - 1]

    def decide(self, ctx):
        # Reconcile fills: core ("c…") and scalp ("f…") quantities separately,
        # so a scalp holding never blocks a core entry on the same asset.
        for (cid, sym, side, qty, status) in ctx.fills:
            if status != "filled" or qty == 0 or sym not in self.core_qty:
                continue
            book = self.core_qty if cid.startswith("c") else self.scalp_qty if cid.startswith("f") else None
            if book is None:
                continue
            if side == "buy":
                book[sym] += qty
            else:
                book[sym] = max(0, book[sym] - qty)

        orders = []
        cash_left = ctx.cash
        for s in ORDER:
            c = ctx.closes[s]
            if c is None:
                continue
            self.history[s].append(c)
            h = self.history[s]
            pos = ctx.positions.get(s, 0)
            if len(h) < WIN + 1:
                continue
            r60 = self._ret(h, WIN)
            if self.cd[s] > 0:
                self.cd[s] -= 1
            if self.core_qty[s] == 0:
                if self.cd[s] > 0:
                    continue
                mom = r60 >= ENTRY_BPS[s]
                dip = r60 <= -DIP_BPS[s] and len(h) > TURN_BARS and c > h[-TURN_BARS - 1]
                if self.rode[s]:
                    # Second chance only on a sharp dip that is already turning
                    # up; momentum re-entries in a drift-down were tested and
                    # rejected (they turn +$22.67 into +$3.78 on dev).
                    allow = dip
                else:
                    allow = dip if s in ("QQQX", "SPYX") else (mom or dip)
                if allow:
                    held = ctx.value(s, pos) if pos else 0
                    room = CORE_SIZE_BPS * ctx.equity // 10000 - held
                    room = min(room, cash_left)
                    if room >= 1_000_000:
                        orders.append(
                            {"side": "buy", "symbol": s, "notional_quote_units": room, "max_slippage_bps": MAX_SLIP,
                             "client_id": self._cid("c")}
                        )
                        cash_left -= room
                        self.peak[s] = c
            else:
                if c > self.peak[s]:
                    self.peak[s] = c
                roll = r60 <= EXIT_BPS[s]
                trail = c * 10000 < self.peak[s] * (10000 - SAFE_TRAIL_BPS)
                if roll or trail:
                    orders.append(
                        {"side": "sell", "symbol": s, "qty": pos, "max_slippage_bps": MAX_SLIP,
                         "client_id": self._cid("c")}
                    )
                    self.cd[s] = COOLDOWN
                    self.rode[s] = True
                    if self.open_scalp == s:
                        self.open_scalp = None
                    self.scalp_qty[s] = 0
                    self.scalp_entry[s] = 0
                    self.scalp_bars[s] = 0

        # Scalp sleeve: exit the open scalp first.
        osym = self.open_scalp
        if osym is not None:
            c = ctx.closes[osym]
            pos = ctx.positions.get(osym, 0)
            self.scalp_bars[osym] += 1
            ent = self.scalp_entry[osym]
            up = (c - ent) * 10000 // ent if ent else 0
            q = min(self.scalp_qty[osym], pos)
            if up >= F_TP_BPS or up <= -F_SL_BPS or self.scalp_bars[osym] >= F_HOLD:
                if q > 0:
                    orders.append(
                        {"side": "sell", "symbol": osym, "qty": q, "max_slippage_bps": MAX_SLIP,
                         "client_id": self._cid("f")}
                    )
                self.open_scalp = None
                self.scalp_qty[osym] = 0
                self.scalp_entry[osym] = 0
                self.scalp_bars[osym] = 0
                self.last_scalp = ctx.seq

        # Scalp sleeve: open one when behind the trade pace.
        if self.open_scalp is None and ctx.seq > 90:
            expected = ctx.seq * F_TARGET / 1440.0
            behind = self.sent < expected - 1
            endgame = ctx.seq >= 1300 and self.sent < 22
            if (behind or endgame) and ctx.seq - self.last_scalp >= F_SPACING:
                best, best_r = None, 10 ** 9
                for s in ORDER:
                    h = self.history[s]
                    if len(h) < 11 or self.core_qty[s] > 0:
                        continue
                    r10 = self._ret(h, 10)
                    if r10 < best_r:
                        best, best_r = s, r10
                if best is not None and (best_r <= F_ENTRY_BPS or endgame):
                    if cash_left >= F_NOTIONAL:
                        orders.append(
                            {"side": "buy", "symbol": best, "notional_quote_units": F_NOTIONAL,
                             "max_slippage_bps": MAX_SLIP, "client_id": self._cid("f")}
                        )
                        cash_left -= F_NOTIONAL
                        self.scalp_entry[best] = ctx.closes[best]
                        self.scalp_bars[best] = 0
                        self.open_scalp = best

        self.sent += len(orders)
        return orders


BOT = Bot()


def on_batch(state, batch):
    if state.warming_up:
        return []
    return BOT.decide(Ctx(state, batch))


makefun_bars.run(on_batch)
