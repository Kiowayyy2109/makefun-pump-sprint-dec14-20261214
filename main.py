"""Indigo Dip Sprint: hybrid dip-buy bot for pumpfun-replay/v2.

Main engine is dip-buying, not chasing: a coin must have real reserve
behind it, have pulled back hard from its rolling 15-minute high
(rolling aggregates over 5/15/30-minute windows, sampled every ~25
slots), then print two consecutive upticks while its fast EMA sits
above its slow EMA. A smaller trend leg buys a fresh rolling-high
breakout with the same EMA filter. Exits are take-profit, stop-loss,
a trailing stop once a trade is well green, and time stops, so a
position never rides a dead curve to the flatten.

Guardrails the strategy is built around: at least 20 distinct coins
round-tripped at >= 0.01 SOL, drawdown far under the 50% cap. If the
distinct-coin pace is behind after hour three, the dip threshold
loosens and stake shrinks to fill the quota on the best available
setups instead of forcing size. Equity drawdown halves stake, then
stops new risk. Deterministic: no clock, no randomness, sorted scans.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing -------------------------------------------------------------
STAKE = 150_000_000          # 0.15 SOL main dip-buy stake (cap permitting)
TREND_STAKE = 90_000_000     # 0.09 SOL breakout leg
FILLER_STAKE = 15_000_000    # 0.015 SOL quota filler: cheap distinct coin
FILLER_TP = 0.10
FILLER_SL = -0.10
FILLER_TIME = 1500           # ~10 min, then leave whatever it did
MIN_ORDER = 12_000_000       # never below the 0.01 SOL round-trip bar
MAX_SLIPPAGE_BPS = 2500

# --- universe filters ---------------------------------------------------
MIN_REAL_RESERVE = 3 * SOL   # curve must hold real SOL, not just virtual
MIN_TRADES = 15
MIN_AGE_SLOTS = 250          # ~100 s of history before any entry

# --- dip-buy trigger (rolling 5/15/30-minute aggregates) ----------------
SAMPLE_EVERY = 25            # slots between price samples (~10 s)
WIN_5M = 750
WIN_15M = 2250
WIN_30M = 4500
DIP_MIN = 0.09               # >=9% below the rolling 15m high
DIP_MAX = 0.60               # deeper than 60% is a collapse, not a dip
DIP_MIN_LOOSE = 0.06         # fallback threshold when behind pace

# --- exits --------------------------------------------------------------
TAKE_PROFIT = 0.50
STOP_LOSS = -0.08
TRAIL_ARM = 0.30             # trailing stop arms at +30%
TRAIL_GIVEBACK = 0.20        # exit if price falls 20% from the peak
TIME_STOP_SLOTS = 4500       # ~30 min: leave if not working
TIME_STOP_HARD = 9000        # ~60 min: leave regardless
COOLDOWN_SLOTS = 1500
MAX_ENTRIES_PER_MINT = 1     # re-entries measured as losers; one shot

# --- session pacing / drawdown guard ------------------------------------
HOUR_SLOTS = 9000            # ~0.4 s per slot
FALLBACK_SLOT = 3 * HOUR_SLOTS
DD_HALVE = 0.10
DD_STOP = 0.18


class Track:
    """Per-mint rolling state: sampled prices, EMAs, entry bookkeeping."""

    __slots__ = ("samples", "ema_fast", "ema_slow", "last_sample_slot",
                 "last_eval_slot", "entries", "cooldown_until",
                 "buy_vol", "sell_vol", "first_seen_slot")

    def __init__(self, slot=0):
        self.first_seen_slot = slot
        self.samples = deque()       # (slot, price), last 30 minutes
        self.ema_fast = 0.0
        self.ema_slow = 0.0
        self.last_sample_slot = -10 ** 9
        self.last_eval_slot = -10 ** 9
        self.entries = 0
        self.cooldown_until = -1
        self.buy_vol = 0.0
        self.sell_vol = 0.0


tracks = {}
held = {}          # mint -> dict(entry_price, entry_slot, peak_price)
bought_mints = set()
start_slot = None
peak_equity = float(10 * SOL)


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def track_for(mint, slot=0):
    t = tracks.get(mint)
    if t is None:
        t = Track(slot)
        tracks[mint] = t
    return t


def observe(state, batch):
    """Fold this batch's trade events into rolling tracks."""
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        mint = e["mint"]
        curve = state.curves.get(mint)
        if curve is None:
            continue
        t = track_for(mint, slot)
        amount = float(e.get("quote_amount") or e.get("sol_amount") or 0)
        if e.get("is_buy") in (True, "True", "true"):
            t.buy_vol += amount
        else:
            t.sell_vol += amount
        if slot - t.last_sample_slot < SAMPLE_EVERY:
            continue
        p = price_of(curve)
        if p <= 0:
            continue
        t.last_sample_slot = slot
        t.samples.append((slot, p))
        while t.samples and slot - t.samples[0][0] > WIN_30M:
            t.samples.popleft()
        if t.ema_fast == 0.0:
            t.ema_fast = t.ema_slow = p
        else:
            t.ema_fast += (p - t.ema_fast) * 0.18
            t.ema_slow += (p - t.ema_slow) * 0.045
        t.buy_vol *= 0.92
        t.sell_vol *= 0.92
        touched.append(mint)
    return touched


def window_high(t, slot, window):
    hi = 0.0
    for s, p in t.samples:
        if slot - s <= window and p > hi:
            hi = p
    return hi


def two_upticks(t):
    """Stabilisation: last sample up, and above where it was two
    samples ago -- the dip has stopped falling, not just paused."""
    if len(t.samples) < 3:
        return False
    a, b, c = t.samples[-3][1], t.samples[-2][1], t.samples[-1][1]
    return c > b and c > a


def equity(state):
    total = float(state.cash)
    for mint, h in state.positions.items():
        curve = state.curves.get(mint)
        if curve is not None:
            total += price_of(curve) * h.token_amount
    return total


def stake_scale(state):
    """Drawdown guard: halve size past 10% DD, stop new risk past 18%."""
    global peak_equity
    eq = equity(state)
    if eq > peak_equity:
        peak_equity = eq
    if peak_equity <= 0:
        return 1.0
    dd = 1.0 - eq / peak_equity
    if dd >= DD_STOP:
        return 0.0
    if dd >= DD_HALVE:
        return 0.5
    return 1.0


def sync_held(state, slot):
    """Adopt fills into held bookkeeping; drop positions that closed."""
    for mint in list(held):
        if mint not in state.positions:
            del held[mint]
            t = track_for(mint)
            t.cooldown_until = slot + COOLDOWN_SLOTS
    for mint, h in state.positions.items():
        if mint not in held and h.token_amount > 0:
            curve = state.curves.get(mint)
            p = price_of(curve) if curve else 0.0
            # Entry price from cost basis when the curve has moved on.
            entry = h.cost_lamports / h.token_amount if h.token_amount else p
            held[mint] = {"entry_price": entry, "entry_slot": slot,
                          "peak_price": max(p, entry)}
            bought_mints.add(mint)


def exit_orders(state, slot):
    orders = []
    for mint in sorted(held):
        h = state.positions.get(mint)
        curve = state.curves.get(mint)
        if h is None or curve is None or curve.complete:
            continue
        if any(p.order["side"] == "sell" and p.order["mint"] == mint
               for p in state.pending.values()):
            continue
        info = held[mint]
        p = price_of(curve)
        if p <= 0 or info["entry_price"] <= 0:
            continue
        if p > info["peak_price"]:
            info["peak_price"] = p
        pnl = p / info["entry_price"] - 1.0
        age = slot - info["entry_slot"]
        peak_pnl = info["peak_price"] / info["entry_price"] - 1.0
        if h.cost_lamports <= FILLER_STAKE * 3 // 2:
            # Quota filler: small, quick in and out.
            reason = pnl >= FILLER_TP or pnl <= FILLER_SL \
                or age >= FILLER_TIME
        else:
            reason = (
                pnl >= TAKE_PROFIT
                or pnl <= STOP_LOSS
                or (peak_pnl >= TRAIL_ARM
                    and p <= info["peak_price"] * (1.0 - TRAIL_GIVEBACK))
                or (age >= TIME_STOP_SLOTS and pnl < 0.10)
                or age >= TIME_STOP_HARD
            )
        if reason:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": h.token_amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


def entry_candidate(state, mint, slot, loose):
    """Return (score, stake) for a dip or trend entry, else None."""
    curve = state.curves.get(mint)
    t = tracks.get(mint)
    if curve is None or t is None or curve.complete:
        return None
    if mint in held or mint in state.positions:
        return None
    # A buy already in flight on this mint counts as the entry; never
    # stack a second order on the same setup while it settles.
    if any(p.order["side"] == "buy" and p.order["mint"] == mint
           for p in state.pending.values()):
        return None
    if t.entries >= MAX_ENTRIES_PER_MINT or slot < t.cooldown_until:
        return None
    # Age from creation when known, else from first sight: coins born
    # before the window opens still trade in it and must not be blind.
    born = curve.created_slot if curve.created_slot is not None \
        else t.first_seen_slot
    if slot - born < MIN_AGE_SLOTS:
        return None
    reserve_floor = MIN_REAL_RESERVE // 2 if loose else MIN_REAL_RESERVE
    if curve.real_quote_reserves < reserve_floor:
        return None
    if curve.trades < (MIN_TRADES // 2 if loose else MIN_TRADES):
        return None
    if len(t.samples) < 12 or not two_upticks(t):
        return None
    p = price_of(curve)
    if p <= 0 or t.ema_slow <= 0:
        return None
    # Uptrend filter: fast EMA not materially under slow, price not
    # deep under the slow EMA (a dip entry sits below it by design).
    if t.ema_fast < t.ema_slow * 0.99 or p < t.ema_slow * 0.93:
        return None
    cap = state.max_buy_lamports(mint)
    if cap < MIN_ORDER:
        return None
    hi15 = window_high(t, slot, WIN_15M)
    hi30 = window_high(t, slot, WIN_30M)
    if hi15 <= 0:
        return None
    dip = 1.0 - p / hi15
    dip_floor = DIP_MIN_LOOSE if loose else DIP_MIN
    flow = t.buy_vol - t.sell_vol
    if dip_floor <= dip <= DIP_MAX and flow > -0.25 * (t.buy_vol + t.sell_vol + 1.0):
        score = dip + (0.05 if hi30 > hi15 else 0.0)
        return score, min(STAKE, cap), "main"
    # Trend leg: price pressing the rolling 5m high with buy flow
    # behind it, EMA filter already passed above.
    hi5 = window_high(t, slot, WIN_5M)
    if hi5 > 0 and p >= hi5 * 0.98 and dip < 0.06 and flow > 0:
        return 0.5, min(TREND_STAKE, cap), "main"
    if loose and dip >= 0.04 and flow > 0:
        return dip * 0.5, min(FILLER_STAKE, cap), "filler"
    return None


def filler_candidate(state, mint, slot):
    """Cheap quota coin: light filters, positive flow, stabilised.
    Exists so the 20-coin guardrail never forces main-leg size."""
    curve = state.curves.get(mint)
    t = tracks.get(mint)
    if curve is None or t is None or curve.complete:
        return None
    if mint in held or mint in state.positions or mint in bought_mints:
        return None
    if any(p.order["side"] == "buy" and p.order["mint"] == mint
           for p in state.pending.values()):
        return None
    if curve.real_quote_reserves < 2 * SOL or curve.trades < 10:
        return None
    born = curve.created_slot if curve.created_slot is not None \
        else t.first_seen_slot
    if slot - born < 150 or len(t.samples) < 6 or not two_upticks(t):
        return None
    if t.buy_vol <= t.sell_vol:
        return None
    cap = state.max_buy_lamports(mint)
    if cap < MIN_ORDER:
        return None
    hi15 = window_high(t, slot, WIN_15M)
    p = price_of(curve)
    if hi15 <= 0 or p <= 0:
        return None
    dip = 1.0 - p / hi15
    if dip < 0.03 or dip > 0.55:
        return None
    return dip, min(FILLER_STAKE, cap), "filler"


def on_batch(state, batch):
    global start_slot
    slot = batch["slot"]
    if start_slot is None:
        start_slot = slot
    touched = observe(state, batch)
    sync_held(state, slot)
    orders = exit_orders(state, slot)

    caps = state.hello["caps"]
    elapsed = slot - start_slot
    # Quota pace: 20 distinct coins in 6 hours is ~3.4/hour. Behind
    # pace after hour one loosens the dip threshold; still behind at
    # hour three (the fallback) also unlocks small filler entries.
    pace_target = 6 + elapsed // HOUR_SLOTS * 5
    loose = (elapsed >= HOUR_SLOTS and len(bought_mints) < pace_target) \
        or (elapsed >= FALLBACK_SLOT and len(bought_mints) < 20)
    scale = stake_scale(state)
    if scale <= 0 and not loose:
        return orders[:caps["max_orders_per_batch"]]
    if loose and scale <= 0:
        scale = 0.25  # quota fillers only, tiny, even in drawdown

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Exposure guard: keep at least 55% of the 10 SOL in cash so a
    # correlated dump across all five slots cannot breach drawdown.
    deployed = sum(h.cost_lamports for h in state.positions.values())
    exposure_room = int(4.5 * SOL) - deployed
    free_cash = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    # Reserve cash for the tx fees of exits still to come.
    cash_budget = free_cash - tx * (len(held) + 2)

    candidates = []
    seen = set()
    for mint in touched:
        if mint in seen:
            continue
        seen.add(mint)
        t = tracks[mint]
        if slot - t.last_eval_slot < SAMPLE_EVERY:
            continue
        t.last_eval_slot = slot
        got = entry_candidate(state, mint, slot, loose)
        if got is None and loose and len(bought_mints) < 22:
            got = filler_candidate(state, mint, slot)
        if got is not None:
            candidates.append((got[0], mint, got[1], got[2]))
    candidates.sort(key=lambda c: (-c[0], c[1]))

    for _score, mint, stake, kind in candidates:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        # Fillers never take the last two slots from a main setup,
        # unless the hour-three fallback is already running.
        if kind == "filler" and slots_free <= 2 \
                and elapsed < FALLBACK_SLOT:
            continue
        amount = int(stake * scale)
        if amount < MIN_ORDER:
            continue
        if cash_budget < amount + tx or amount > exposure_room:
            continue
        exposure_room -= amount
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        tracks[mint].entries += 1
        cash_budget -= amount + tx
        slots_free -= 1
    return orders[:caps["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
