"""Intraday bars, the trading-day clock and triple-barrier labels (fx_shape_v1).

Clock
  An FX trading day runs from 17:00 to 17:00 New York time (the usual
  rollover, so it follows US daylight saving). Every position is flat by
  `flat` (16:45 New York) at the latest: nothing is held over the rollover.

Timing (no look-ahead, same as the daily engine)
  * a decision is made at the CLOSE of bar i,
  * the order fills at the OPEN of bar i+1,
  * stop and target are checked against each bar's high/low from bar i+1
    (the entry bar itself) up to the time barrier T[i], inclusive,
  * if neither is hit, the position is closed at the CLOSE of bar T[i].

Prices are BID candles. Buying pays the full spread (ask = bid + spread):
  long : entry = open[i+1] + spread, exits sell at the bid
  short: entry = open[i+1],          exits buy at the bid + spread
Stops fill at the stop level, or at the open when the bar gaps through it,
minus (long) / plus (short) `slip`. Targets are limit orders: they fill at the
target, or at the open when the bar gaps through it (a better price).
If stop and target are both inside the same bar and the open has not already
passed one of them, the order is unknown: the stop is assumed (pessimistic) and
the case is counted as a tie.

An action is (direction, stop, target) with stop and target in multiples of the
ATR at the decision bar. R = P&L / stop distance, costs included.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

TIME, TARGET, STOP = 0, 1, 2  # exit reasons


@dataclass(frozen=True)
class Action:
    dir: int  # +1 long, -1 short
    sl: float  # stop distance in ATR
    tp: float  # target distance in ATR

    @property
    def name(self) -> str:
        return f"{'L' if self.dir > 0 else 'S'}{self.sl:g}/{self.tp:g}"


def grid(sl=(1.0, 2.0), tp=(1.0, 2.0, 3.0)) -> list[Action]:
    return [Action(d, s, t) for d in (1, -1) for s in sl for t in tp]


# ---------------------------------------------------------------- bars and clock


def resample(m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Minute candles -> `minutes` candles (index = bar start, UTC). Bars with no
    traded minute do not exist (no forward fill)."""
    g = m1.groupby(m1.index.floor(f"{minutes}min"))
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum() if "volume" in m1 else g["open"].size()})
    out.index.name = None
    return out


def clock(index: pd.DatetimeIndex, minutes: int, flat: str = "16:45", tz: str = "America/New_York",
          day_start_hour: int = 17, jst_session: tuple[str, str] | None = None) -> pd.DataFrame:
    """Per bar: trading day, minute of the trading day, whether the bar ends by the
    flat time, the last bar of its day that does (flat_idx, -1 if none), whether
    the next bar follows without a gap, and the JST minute of day (bar start).

    jst_session=("09:00", "03:00"): positions may only be held in bars that start at
    or after 09:00 JST and end by 03:00 JST (the hours of a Japanese broker's narrow
    fixed spreads). The session lies inside one New York trading day in summer and winter."""
    shift = 24 - day_start_hour
    loc = index.tz_convert(tz).tz_localize(None) + pd.Timedelta(hours=shift)
    day = loc.normalize()
    mod = ((loc - day) // pd.Timedelta(minutes=1)).to_numpy().astype(int)
    fh, fm = (int(x) for x in flat.split(":"))
    flat_mod = ((fh + shift) % 24) * 60 + fm
    before = mod + minutes <= flat_mod
    jst = index.tz_convert("Asia/Tokyo")
    jst_min = (jst.hour * 60 + jst.minute).to_numpy()
    if jst_session:
        o_min, f_min = (int(x[:2]) * 60 + int(x[3:]) for x in jst_session)
        since_open = (jst_min - o_min) % 1440
        before = before & (since_open + minutes <= (f_min - o_min) % 1440)
    n = len(index)
    pos = np.arange(n)
    day_code = pd.factorize(day)[0]
    last = pd.Series(np.where(before, pos, -1)).groupby(day_code).transform("max").to_numpy()
    flat_idx = np.where(before, last, -1)
    step = np.diff(index.as_unit("s").asi8) if n > 1 else np.zeros(0, dtype=np.int64)
    contig = np.zeros(n, dtype=bool)
    contig[:-1] = step == minutes * 60
    return pd.DataFrame({"day": day.strftime("%Y-%m-%d"), "mod": mod, "before_flat": before, "flat_idx": flat_idx,
                         "contig_next": contig, "jst_min": jst_min,
                         "dow": day.day_of_week.to_numpy()})


def decision_points(clk: pd.DataFrame, ready: np.ndarray, max_hold: int, min_bars_left: int,
                    no_entry_minutes: int) -> tuple[np.ndarray, np.ndarray]:
    """Bars i where a new position may be decided at the close, and their time
    barriers T[i] = min(i + max_hold, last bar of the entry day before the flat time).

    i is eligible when the features are ready at i, bar i+1 follows without a gap,
    bar i+1 is not in the first `no_entry_minutes` of the trading day (wide
    rollover spreads) and at least `min_bars_left` bars can be held before the flat time.
    """
    n = len(clk)
    i = np.arange(n - 1)
    nxt = i + 1
    flat = clk["flat_idx"].to_numpy()
    ok = (
        ready[:-1]
        & clk["contig_next"].to_numpy()[:-1]
        & clk["before_flat"].to_numpy()[nxt]
        & (clk["mod"].to_numpy()[nxt] >= no_entry_minutes)
        & (flat[nxt] - nxt + 1 >= min_bars_left)
    )
    idx = i[ok]
    t = np.minimum(idx + max_hold, flat[idx + 1])
    return idx, t


# ---------------------------------------------------------------- labels


def _first(mask: np.ndarray) -> np.ndarray:
    """Column of the first True in each row, or mask.shape[1] when none."""
    return np.where(mask.any(axis=1), mask.argmax(axis=1), mask.shape[1])


def label(bars: pd.DataFrame, idx: np.ndarray, t: np.ndarray, atr: np.ndarray, actions: list[Action],
          spread: float, slip: float, chunk: int = 20000) -> dict[str, np.ndarray]:
    """Outcome of every action at every decision bar.

    bars: open/high/low/close (BID); idx: decision bars; t: time barriers (bar
    index, inclusive); atr: ATR at the decision bar (already floored), aligned with idx.
    Returns r, exit (bar index of the exit), reason (TIME/TARGET/STOP) and tie,
    each shaped (len(idx), len(actions)).
    """
    o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    n, k_all, A = len(o), len(idx), len(actions)
    if np.any(idx + 1 > t) or np.any(t >= n):
        raise ValueError("time barrier before the entry bar or past the data")
    out = {"r": np.empty((k_all, A)), "exit": np.empty((k_all, A), dtype=np.int64),
           "reason": np.empty((k_all, A), dtype=np.int8), "tie": np.empty((k_all, A), dtype=bool)}
    for s0 in range(0, k_all, chunk):
        ii, tt, aa = idx[s0:s0 + chunk], t[s0:s0 + chunk], atr[s0:s0 + chunk]
        hmax = int((tt - ii).max())
        cols = np.arange(hmax)
        J = ii[:, None] + 1 + cols[None, :]
        valid = J <= tt[:, None]
        Jc = np.minimum(J, n - 1)
        O, H, L, C = o[Jc], h[Jc], lo[Jc], c[Jc]
        rows = np.arange(len(ii))
        last = tt - ii - 1  # column of the time barrier bar
        e_bid = o[ii + 1]
        for a, act in enumerate(actions):
            dsl, dtp = act.sl * aa, act.tp * aa
            if act.dir > 0:
                E = e_bid + spread
                S, P = (E - dsl)[:, None], (E + dtp)[:, None]
                stop_hit, tp_hit = (L <= S) & valid, (H >= P) & valid
                gap_s, gap_t = O <= S, O >= P
                stop_fill = np.minimum(O, S) - slip
                tp_fill = np.maximum(O, P)
                time_fill = C[rows, last]
            else:
                E = e_bid
                S, P = (E + dsl)[:, None], (E - dtp)[:, None]
                Oa = O + spread
                stop_hit, tp_hit = (H + spread >= S) & valid, (L + spread <= P) & valid
                gap_s, gap_t = Oa >= S, Oa <= P
                stop_fill = np.maximum(Oa, S) + slip
                tp_fill = np.minimum(Oa, P)
                time_fill = C[rows, last] + spread
            ps, pt = _first(stop_hit), _first(tp_hit)
            first = np.minimum(ps, pt)
            hit = first < hmax
            fc = np.where(hit, first, 0)
            both = hit & (ps == pt)
            gs, gt = gap_s[rows, fc], gap_t[rows, fc]
            is_stop = hit & ((ps < pt) | (both & (gs | ~gt)))
            is_tp = hit & ~is_stop
            fill = np.where(is_stop, stop_fill[rows, fc], np.where(is_tp, tp_fill[rows, fc], time_fill))
            pnl = (fill - E) if act.dir > 0 else (E - fill)
            sl_ = slice(s0, s0 + len(ii))
            out["r"][sl_, a] = pnl / dsl
            out["exit"][sl_, a] = ii + 1 + np.where(hit, first, last)
            out["reason"][sl_, a] = np.where(is_stop, STOP, np.where(is_tp, TARGET, TIME))
            out["tie"][sl_, a] = both & ~gs & ~gt
    return out


def label_reference(bars: pd.DataFrame, idx: np.ndarray, t: np.ndarray, atr: np.ndarray, actions: list[Action],
                    spread: float, slip: float) -> dict[str, np.ndarray]:
    """Bar-by-bar loop with the same rules as `label` (slow; for tests)."""
    o, h, lo, c = (bars[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    K, A = len(idx), len(actions)
    out = {"r": np.empty((K, A)), "exit": np.empty((K, A), dtype=np.int64),
           "reason": np.empty((K, A), dtype=np.int8), "tie": np.zeros((K, A), dtype=bool)}
    for k, (i, T, x) in enumerate(zip(idx, t, atr)):
        for a, act in enumerate(actions):
            d, dsl, dtp = act.dir, act.sl * x, act.tp * x
            E = o[i + 1] + (spread if d > 0 else 0.0)
            stop, target = E - d * dsl, E + d * dtp
            res = None
            for j in range(i + 1, T + 1):
                adj = 0.0 if d > 0 else spread  # exits buy at the ask when short
                op, hi, low = o[j] + adj, h[j] + adj, lo[j] + adj
                s_hit = low <= stop if d > 0 else hi >= stop
                t_hit = hi >= target if d > 0 else low <= target
                if not (s_hit or t_hit):
                    continue
                gap_s = op <= stop if d > 0 else op >= stop
                gap_t = op >= target if d > 0 else op <= target
                if s_hit and (not t_hit or gap_s or not gap_t):
                    fill = (min(op, stop) - slip) if d > 0 else (max(op, stop) + slip)
                    res = (fill, j, STOP, s_hit and t_hit and not gap_s and not gap_t)
                else:
                    fill = max(op, target) if d > 0 else min(op, target)
                    res = (fill, j, TARGET, False)
                break
            if res is None:
                res = (c[T] + (0.0 if d > 0 else spread), T, TIME, False)
            fill, j, why, tie = res
            out["r"][k, a] = d * (fill - E) / dsl
            out["exit"][k, a], out["reason"][k, a], out["tie"][k, a] = j, why, tie
    return out
