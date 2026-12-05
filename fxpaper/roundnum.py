"""Round numbers in USD/JPY (fx_round_v1, PREREGISTRATION.md).

Two rules taken from the literature as written, each run on the round-number
grid and on control grids shifted by a whole number of pips (the same rule at
levels nobody watches):

  breakout (Osler 2003, 2005): stop orders sit just beyond round numbers, so a
    move through one tends to run on for a while. Levels every 50 pips
    (xx.00 and xx.50).
  fade (Lien 2005, "Fading the Double Zeros"): take-profit orders sit at the
    figure and stops a few pips past it; when the pair has fallen hard into a
    figure, buy a few pips below it (mirror for shorts). Levels every 100 pips
    (xx.00).

Units: prices are integers in tenths of a pip (USD/JPY: 0.001 yen). Candles are
BID; ask = bid + spread.

Fills (same conventions as fxpaper/barrier.py)
  * a market order decided at the close of minute i fills at the open of the
    next minute,
  * a stop fills at the stop, or at the open when the minute gaps through it,
    minus (long) / plus (short) `slip`,
  * a limit order fills at the open when the minute opens at or beyond the
    limit; otherwise only when the minute trades `through` past the limit
    (a mere touch may not reach a resting order), at the limit,
  * when one minute reaches both the stop and the target, the stop is assumed.

Clock: a trading day runs 17:00-17:00 New York; everything is flat by 16:45
New York (fxpaper/barrier.clock). One position at a time per rule and grid.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from . import barrier as B

FLAT = "16:45"  # New York
DAY_START = 17


def flat_minute(flat: str = FLAT, day_start_hour: int = DAY_START) -> int:
    """Minute of the trading day at which positions must be flat."""
    h, m = (int(x) for x in flat.split(":"))
    return ((h + 24 - day_start_hour) % 24) * 60 + m


@dataclass(frozen=True)
class Costs:
    spread: int = 3  # tenths of a pip (0.3 pips)
    slip: int = 2  # stops only
    through: int = 5  # a limit order needs the price 0.5 pips past it (unless the minute opens there)


@dataclass(frozen=True)
class Breakout:
    grid: int = 500  # levels every 50 pips
    lookback: int = 60  # minutes the price stayed on the other side of the level
    min_obs: int = 30  # minute candles needed inside the lookback
    clear: int = 20  # the close is at least 2 pips past the level
    stop: int = 100  # stop 10 pips back on the other side of the level
    hold: int = 120  # minutes, then closed at the bid / ask close
    max_gap: int = 5  # the entry minute follows the signal minute within 5 minutes

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Fade:
    grid: int = 1000  # figures every 100 pips (xx.00)
    bar: int = 15  # chart in minutes
    sma: int = 20
    atr: int = 14
    far: float = 1.0  # "well below / above" the SMA: by more than far x ATR
    inside: int = 50  # the limit sits 5 pips past the figure
    stop: int = 200  # 20 pips from the entry
    target_x: int = 2  # half closed at target_x x the risk
    trail_bars: int = 2  # then the stop trails the low / high of the last 2 bars

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- data


def minutes(t: np.ndarray, o, h, l, c) -> dict:  # noqa: E741
    """Minute arrays (t: epoch seconds of the minute start, prices in tenths of a
    pip) plus the trading-day clock."""
    idx = pd.DatetimeIndex(pd.to_datetime(np.asarray(t, dtype=np.int64), unit="s", utc=True))
    clk = B.clock(idx, 1, flat=FLAT, day_start_hour=DAY_START)
    return {"t": np.asarray(t, dtype=np.int64), "o": np.asarray(o, dtype=np.int64), "h": np.asarray(h, dtype=np.int64),
            "l": np.asarray(l, dtype=np.int64), "c": np.asarray(c, dtype=np.int64), "index": idx,
            "day": pd.factorize(clk["day"])[0], "day_label": clk["day"].to_numpy(), "mod": clk["mod"].to_numpy(),
            "before_flat": clk["before_flat"].to_numpy(), "flat_idx": clk["flat_idx"].to_numpy()}


def from_frame(m1: pd.DataFrame, tenth: float = 0.001) -> dict:
    """BID minute candles in price units -> minutes() (tenth = price of 0.1 pip)."""
    q = lambda col: np.round(m1[col].to_numpy(dtype=float) / tenth).astype(np.int64)  # noqa: E731
    return minutes(m1.index.as_unit("s").asi8, q("open"), q("high"), q("low"), q("close"))


def _trades(rows: list[dict]) -> pd.DataFrame:
    cols = ["signal", "entry", "exit", "dir", "level", "entry_px", "pnl", "reason"]
    return pd.DataFrame(rows, columns=cols)


# ---------------------------------------------------------------- breakout (Osler)


def breakout_signals(m: dict, rule: Breakout, offset: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Minutes whose close is `clear` past a level that every close of the previous
    `lookback` minutes was on the other side of. Returns (signal minute, direction, level)."""
    c = m["c"]
    s = pd.Series(c.astype(float), index=m["index"])
    win = f"{rule.lookback}min"
    pmax = s.rolling(win, closed="left").max().to_numpy()
    pmin = s.rolling(win, closed="left").min().to_numpy()
    cnt = s.rolling(win, closed="left").count().to_numpy()
    g = rule.grid
    up_l = ((c - rule.clear - offset) // g) * g + offset  # highest level <= close - clear
    dn_l = -((-(c + rule.clear - offset)) // g) * g + offset  # lowest level >= close + clear
    enough = cnt >= rule.min_obs
    with np.errstate(invalid="ignore"):
        up = enough & (pmax < up_l)
        dn = enough & (pmin > dn_l)
    i = np.flatnonzero(up | dn)
    d = np.where(up[i], 1, -1)
    lvl = np.where(up[i], up_l[i], dn_l[i])
    return i, d, lvl


def breakout(m: dict, rule: Breakout, costs: Costs, offset: int = 0) -> pd.DataFrame:
    """Enter at the next minute's open in the direction of the break; stop `stop`
    back across the level; otherwise closed after `hold` minutes."""
    t, o, h, l, c = m["t"], m["o"], m["h"], m["l"], m["c"]  # noqa: E741
    n = len(t)
    i, d, lvl = breakout_signals(m, rule, offset)
    e = i + 1
    keep = e < n
    i, d, lvl, e = i[keep], d[keep], lvl[keep], e[keep]
    keep = ((t[e] - t[i]) <= rule.max_gap * 60) & (m["day"][e] == m["day"][i]) & m["before_flat"][e] \
        & (m["mod"][e] + rule.hold <= flat_minute())
    i, d, lvl, e = i[keep], d[keep], lvl[keep], e[keep]
    if not len(i):
        return _trades([])
    end = np.searchsorted(t, t[e] + rule.hold * 60)  # first minute after the window
    J = e[:, None] + np.arange(rule.hold)[None, :]
    valid = J < end[:, None]
    J = np.minimum(J, n - 1)
    sp, sl = costs.spread, costs.slip
    stop = lvl - d * rule.stop
    long = d > 0
    hit = np.where(long[:, None], l[J] <= stop[:, None], h[J] + sp >= stop[:, None]) & valid
    any_hit = hit.any(axis=1)
    first = np.where(any_hit, hit.argmax(axis=1), 0)
    jh = J[np.arange(len(J)), first]
    stop_fill = np.where(long, np.minimum(o[jh], stop) - sl, np.maximum(o[jh] + sp, stop) + sl)
    last = end - 1
    time_fill = np.where(long, c[last], c[last] + sp)
    exit_px = np.where(any_hit, stop_fill, time_fill)
    exit_bar = np.where(any_hit, jh, last)
    entry_px = np.where(long, o[e] + sp, o[e])
    pnl = np.where(long, exit_px - entry_px, entry_px - exit_px)
    rows, busy = [], -1
    for k in range(len(i)):  # one position at a time
        if i[k] < busy:
            continue
        busy = int(exit_bar[k])
        rows.append({"signal": int(i[k]), "entry": int(e[k]), "exit": busy, "dir": int(d[k]), "level": int(lvl[k]),
                     "entry_px": int(entry_px[k]), "pnl": float(pnl[k]), "reason": "stop" if any_hit[k] else "time"})
    return _trades(rows)


# ---------------------------------------------------------------- fade (Lien)


def bars15(m: dict, minutes_: int) -> dict:
    """Minute candles -> `minutes_` candles (UTC-aligned), and for every minute the
    index of the bar it belongs to."""
    step = minutes_ * 60
    start = (m["t"] // step) * step
    keys, first = np.unique(start, return_index=True)
    last = np.r_[first[1:] - 1, len(start) - 1]
    hi = np.maximum.reduceat(m["h"], first)
    lo = np.minimum.reduceat(m["l"], first)
    return {"start": keys, "close": m["c"][last], "high": hi, "low": lo, "last": last,
            "of_minute": np.searchsorted(keys, start)}


def fade_setups(m: dict, b: dict, rule: Fade) -> tuple[np.ndarray, np.ndarray]:
    """Bars (index into b) whose close is more than far x ATR below (long, +1) or
    above (short, -1) the SMA."""
    close = pd.Series(b["close"].astype(float))
    sma = close.rolling(rule.sma).mean().to_numpy()
    prev = close.shift(1).to_numpy()
    tr = np.nanmax(np.vstack([b["high"] - b["low"], np.abs(b["high"] - prev), np.abs(b["low"] - prev)]), axis=0)
    tr[0] = b["high"][0] - b["low"][0]
    atr = pd.Series(tr).rolling(rule.atr).mean().to_numpy()
    with np.errstate(invalid="ignore"):
        lo = b["close"] < sma - rule.far * atr
        hi = b["close"] > sma + rule.far * atr
    k = np.flatnonzero(lo | hi)
    return k, np.where(lo[k], 1, -1)


def _fade_fills(m: dict, b: dict, rule: Fade, costs: Costs, offset: int):
    """For every setup bar: the minute and price at which the limit order fills
    during the next bar (or -1)."""
    t, o, h, l = m["t"], m["o"], m["h"], m["l"]  # noqa: E741
    n = len(t)
    k, d = fade_setups(m, b, rule)
    dec = b["start"][k] + rule.bar * 60  # decision time (bar close)
    w0 = np.searchsorted(t, dec)
    w1 = np.searchsorted(t, dec + rule.bar * 60)
    keep = (w1 > w0) & (w0 < n)
    k, d, dec, w0, w1 = k[keep], d[keep], dec[keep], w0[keep], w1[keep]
    lastm = b["last"][k]
    # the window lies in the same trading day as the decision and ends by the flat time
    keep = (m["day"][w0] == m["day"][lastm]) & m["before_flat"][w1 - 1]
    k, d, dec, w0, w1 = k[keep], d[keep], dec[keep], w0[keep], w1[keep]
    g, sp = rule.grid, costs.spread
    cl = b["close"][k]
    fig = np.where(d > 0, ((cl - offset) // g) * g + offset, -((-(cl - offset)) // g) * g + offset)
    limit = fig - d * rule.inside  # long: buy (ask) 5 pips under the figure; short: sell (bid) 5 pips over it
    W = rule.bar
    J = w0[:, None] + np.arange(W)[None, :]
    valid = J < w1[:, None]
    J = np.minimum(J, n - 1)
    long = d > 0
    th = costs.through
    L = limit[:, None]
    at_open = np.where(long[:, None], o[J] + sp <= L, o[J] >= L)
    hit = (at_open | np.where(long[:, None], l[J] + sp <= L - th, h[J] >= L + th)) & valid
    any_hit = hit.any(axis=1)
    first = hit.argmax(axis=1)
    jf = J[np.arange(len(J)), first]
    opened = at_open[np.arange(len(J)), first]
    px = np.where(opened, np.where(long, o[jf] + sp, o[jf]), limit)
    return k[any_hit], d[any_hit], dec[any_hit], fig[any_hit], jf[any_hit], px[any_hit]


def _manage(m: dict, b: dict, rule: Fade, costs: Costs, j: int, d: int, entry: int) -> tuple[int, float, str]:
    """Stop `stop` away; at target_x x risk close half and move the stop to the
    entry; then trail behind the last `trail_bars` completed bars. Flat at the
    flat time. Returns (exit minute, P&L in tenths for one unit, reason)."""
    o, h, l, c = m["o"], m["h"], m["l"], m["c"]  # noqa: E741
    sp, sl, th = costs.spread, costs.slip, costs.through
    risk = rule.stop
    stop = entry - d * risk
    target = entry + d * rule.target_x * risk
    last = int(m["flat_idx"][j])
    bk = b["of_minute"]
    blo, bhi = b["low"], b["high"]

    def stopped(x: int, s: int) -> int | None:  # fill if minute x reaches stop s (bid for longs, ask for shorts)
        if d > 0:
            if o[x] <= s:
                return int(o[x]) - sl
            if l[x] <= s:
                return s - sl
        else:
            if o[x] + sp >= s:
                return int(o[x]) + sp + sl
            if h[x] + sp >= s:
                return s + sl
        return None

    pnl = (lambda px: px - entry) if d > 0 else (lambda px: entry - px)  # noqa: E731
    # the fill minute: its open was before the fill, so only the stop level counts
    if (d > 0 and l[j] <= stop) or (d < 0 and h[j] + sp >= stop):
        return j, float(pnl(stop - d * sl)), "stop"
    half = None
    for x in range(j + 1, last + 1):
        if half is None:
            if (d > 0 and o[x] >= target) or (d < 0 and o[x] + sp <= target):
                half = pnl(int(o[x]) + (0 if d > 0 else sp))
                stop = entry
            else:
                f = stopped(x, stop)
                if f is not None:
                    return x, float(pnl(f)), "stop"
                if (d > 0 and h[x] >= target + th) or (d < 0 and l[x] + sp <= target - th):
                    half = pnl(target)
                    stop = entry
                else:
                    continue
            f = stopped(x, stop)  # same minute after the half: pessimistic
            if f is not None:
                return x, 0.5 * half + 0.5 * pnl(f), "half+stop"
            continue
        if bk[x] != bk[x - 1]:  # a bar has completed: trail
            kb = bk[x]
            if kb >= rule.trail_bars:
                if d > 0:
                    stop = max(stop, int(blo[kb - rule.trail_bars:kb].min()))
                else:
                    stop = min(stop, int(bhi[kb - rule.trail_bars:kb].max()) + sp)
        f = stopped(x, stop)
        if f is not None:
            return x, 0.5 * half + 0.5 * pnl(f), "half+stop"
    flat_px = int(c[last]) + (0 if d > 0 else sp)
    if half is None:
        return last, float(pnl(flat_px)), "flat"
    return last, 0.5 * half + 0.5 * pnl(flat_px), "half+flat"


def fade(m: dict, rule: Fade, costs: Costs, offset: int = 0, b: dict | None = None) -> pd.DataFrame:
    """Lien's "Fading the Double Zeros" on the grid shifted by `offset`."""
    b = b if b is not None else bars15(m, rule.bar)
    k, d, dec, fig, jf, px = _fade_fills(m, b, rule, costs, offset)
    t = m["t"]
    rows, free_at = [], -1  # epoch seconds from which a new order may be placed
    for q in range(len(k)):
        if dec[q] < free_at:
            continue
        x, pnl, why = _manage(m, b, rule, costs, int(jf[q]), int(d[q]), int(px[q]))
        free_at = int(t[x]) + 60
        rows.append({"signal": int(b["last"][k[q]]), "entry": int(jf[q]), "exit": int(x), "dir": int(d[q]),
                     "level": int(fig[q]), "entry_px": int(px[q]), "pnl": float(pnl), "reason": why})
    return _trades(rows)


# ---------------------------------------------------------------- statistics


def by_day(trades: pd.DataFrame, m: dict, n_days: int) -> tuple[np.ndarray, np.ndarray]:
    """Sum of P&L and number of trades per trading day (by the entry minute)."""
    if not len(trades):
        return np.zeros(n_days), np.zeros(n_days)
    dd = m["day"][trades["entry"].to_numpy()]
    return (np.bincount(dd, weights=trades["pnl"].to_numpy(), minlength=n_days),
            np.bincount(dd, minlength=n_days).astype(float))


def bootstrap(round_: tuple[np.ndarray, np.ndarray], ctrl: tuple[np.ndarray, np.ndarray],
              n_boot: int = 2000, seed: int = 0) -> dict:
    """Trading days resampled with replacement (keeps the trades of one day
    together). Mean P&L per trade of the round grid, of the pooled control grids,
    and their difference, with bootstrap standard errors and t = mean / SE."""
    rs, rn = round_
    cs, cn = ctrl
    D = len(rs)
    rng = np.random.default_rng(seed)
    mr, mc = [], []
    for lo in range(0, n_boot, 200):  # in blocks to bound memory
        idx = rng.integers(0, D, size=(min(200, n_boot - lo), D))
        with np.errstate(invalid="ignore", divide="ignore"):
            mr.append(rs[idx].sum(1) / rn[idx].sum(1))
            mc.append(cs[idx].sum(1) / cn[idx].sum(1))
    mr, mc = np.concatenate(mr), np.concatenate(mc)
    with np.errstate(invalid="ignore", divide="ignore"):
        est_r = rs.sum() / rn.sum() if rn.sum() else np.nan
        est_c = cs.sum() / cn.sum() if cn.sum() else np.nan
    se_r, se_c, se_d = np.nanstd(mr, ddof=1), np.nanstd(mc, ddof=1), np.nanstd(mr - mc, ddof=1)
    t = lambda x, s: float(x / s) if np.isfinite(x) and s > 0 else None  # noqa: E731
    return {"round": float(est_r), "round_se": float(se_r), "round_t": t(est_r, se_r),
            "control": float(est_c), "control_se": float(se_c),
            "diff": float(est_r - est_c), "diff_se": float(se_d), "diff_t": t(est_r - est_c, se_d),
            "n_boot": n_boot, "days": D}
