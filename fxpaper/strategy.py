"""fx_mom_v1 — SMA200 trend filter + breakout entry + ATR chandelier trailing stop.

Bar-by-bar engine. The backtest and the live paper account run the exact same
`process_bar` function; the paper account just persists `state` between runs.

Timing (no look-ahead):
  * Signals are evaluated on the CLOSE of a completed daily bar.
  * Orders fill at the OPEN of the next bar (+/- half spread).
  * The protective stop is checked intrabar against the bar's high/low. A gap
    through the stop fills at the open (worse price), plus slippage.
  * The trailing stop is ratcheted at the close and applies from the next bar.

Rules:
  Long entry : close > SMA(sma_period) and close > highest high of prior N bars
  Short entry: close < SMA and close < lowest low of prior N bars (allow_short)
  Exit       : ATR trailing stop (extreme since entry -/+ atr_mult * ATR)
               or close crossing SMA against the position (exit_on_trend_flip)
  Sizing     : risk_per_trade * equity / (atr_mult * ATR), rounded down to
               lot_size, capped by max_leverage.
  If breakout_lookback == 0, entry fires on the trend alone, and after an exit
  the same direction is blocked until the trend flips (prevents churn).

Quote currency:
  Prices are in the pair's quote currency; the account is in JPY. An optional
  bar column `qjpy` (quote -> JPY rate, 1.0 for xxx/JPY pairs) converts sizing,
  P&L, mark-to-market and swap. Without it everything is treated as JPY.

Swap (rollover):
  A position held from one bar to the next accrues
      units * prev_close * (dir * carry - swap_markup) * calendar_days / 365
  where carry = USD short rate - JPY policy rate (annual, decimal) at the
  previous bar. Longs earn the differential minus the markup; shorts pay it
  plus the markup. Swap is booked to cash daily and included in trade P&L.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import date as _date

import pandas as pd

from . import indicators as ind

STATE_VERSION = 1


@dataclass(frozen=True)
class Params:
    name: str = "fx_mom_v1"
    sma_period: int = 200
    atr_period: int = 14
    atr_mult: float = 3.0
    breakout_lookback: int = 20
    allow_short: bool = True
    exit_on_trend_flip: bool = True
    initial_capital: float = 1_000_000.0
    risk_per_trade: float = 0.01
    max_leverage: float = 10.0
    lot_size: int = 1000
    pip: float = 0.01
    spread_pips: float = 0.3
    stop_slippage_pips: float = 0.2
    swap: bool = True
    swap_markup: float = 0.005  # broker haircut on the rate differential, per side (annual)

    @classmethod
    def from_config(cls, cfg: dict) -> "Params":
        merged = {**cfg.get("strategy", {}), **cfg.get("account", {}), **cfg.get("costs", {})}
        known = {k: v for k, v in merged.items() if k in cls.__dataclass_fields__}
        unknown = set(merged) - set(known)
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        return cls(**known)

    def fingerprint(self) -> str:
        raw = json.dumps(asdict(self), sort_keys=True).encode()
        return hashlib.sha256(raw).hexdigest()[:12]


def prepare(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """df columns: date(str YYYY-MM-DD), open, high, low, close."""
    out = df.copy()
    out["sma"] = ind.sma(out["close"], p.sma_period)
    out["atr"] = ind.atr(out, p.atr_period)
    out["hh"] = ind.prior_high(out["high"], p.breakout_lookback)
    out["ll"] = ind.prior_low(out["low"], p.breakout_lookback)
    return out


def new_state(p: Params, start: str | None = None) -> dict:
    return {
        "version": STATE_VERSION,
        "strategy": p.name,
        "fingerprint": p.fingerprint(),
        "params": asdict(p),
        "start": start,
        "last_bar": None,
        "cash": float(p.initial_capital),
        "position": None,
        "pending": None,
        "block": 0,
        "next_id": 1,
        "bars": 0,
        "bars_in_pos": 0,
        "trades": [],
        "equity": [],
        "stops": [],
        "last_close": None,
        "last_carry": None,
    }


def _ok(x) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x))


def _open(s: dict, p: Params, direction: int, fill: float, date: str, atr_sig: float, sig_date: str, q: float = 1.0) -> None:
    stop_dist = p.atr_mult * atr_sig
    if stop_dist <= 0 or q <= 0:
        return
    equity = s["cash"]
    units = math.floor(equity * p.risk_per_trade / (stop_dist * q) / p.lot_size) * p.lot_size
    cap = math.floor(equity * p.max_leverage / (fill * q) / p.lot_size) * p.lot_size
    units = min(units, cap)
    if units <= 0:
        return
    stop = fill - direction * stop_dist
    s["position"] = {
        "id": s["next_id"],
        "dir": direction,
        "units": units,
        "signal_date": sig_date,
        "entry_date": date,
        "entry_price": fill,
        "init_stop": stop,
        "stop": stop,
        "extreme": fill,
        "risk_jpy": units * stop_dist * q,
        "bars": 0,
        "swap": 0.0,
    }
    s["next_id"] += 1


def _close(s: dict, p: Params, fill: float, date: str, reason: str, q: float = 1.0) -> None:
    pos = s["position"]
    d = pos["dir"]
    price_pnl = d * pos["units"] * (fill - pos["entry_price"]) * q
    swap = pos.get("swap", 0.0)
    pnl = price_pnl + swap
    s["cash"] += price_pnl  # swap was already booked daily
    s["trades"].append(
        {
            "id": pos["id"],
            "dir": "long" if d == 1 else "short",
            "units": pos["units"],
            "entry_date": pos["entry_date"],
            "entry_price": pos["entry_price"],
            "exit_date": date,
            "exit_price": fill,
            "reason": reason,
            "pnl": pnl,
            "pips": d * (fill - pos["entry_price"]) / p.pip,
            "swap": swap,
            "r": pnl / pos["risk_jpy"] if pos["risk_jpy"] else 0.0,
            "bars": pos["bars"] + 1,
        }
    )
    s["block"] = d
    s["position"] = None


def process_bar(s: dict, b: dict, p: Params) -> None:
    """Advance the account by one COMPLETED bar. Mutates `s`."""
    date = b["date"]
    if s["last_bar"] is not None and date <= s["last_bar"]:
        raise ValueError(f"bar {date} is not after last processed bar {s['last_bar']}")

    half = p.spread_pips * p.pip / 2.0
    slip = p.stop_slippage_pips * p.pip

    # 0) overnight swap on a position carried from the previous bar
    pos = s["position"]
    if pos and p.swap and s["last_bar"] and _ok(s.get("last_carry")) and s.get("last_close"):
        days = (date_ord(date) - date_ord(s["last_bar"]))
        amt = pos["units"] * s["last_close"] * (pos["dir"] * s["last_carry"] - p.swap_markup) * days / 365.0
        amt *= s.get("last_q") or 1.0
        pos["swap"] = pos.get("swap", 0.0) + amt
        s["cash"] += amt

    q = b.get("qjpy", 1.0)
    if not _ok(q):
        q = 1.0

    # 1) fill orders queued at the previous close
    pend, s["pending"] = s["pending"], None
    if pend:
        if pend["type"] == "entry" and s["position"] is None:
            _open(s, p, pend["dir"], b["open"] + pend["dir"] * half, date, pend["atr"], pend["signal_date"], q)
        elif pend["type"] == "exit" and s["position"] is not None:
            _close(s, p, b["open"] - s["position"]["dir"] * half, date, pend["reason"], q)

    # 2) protective stop, intrabar
    pos = s["position"]
    if pos:
        if pos["dir"] == 1 and b["low"] <= pos["stop"]:
            _close(s, p, min(b["open"], pos["stop"]) - half - slip, date, "stop", q)
        elif pos["dir"] == -1 and b["high"] >= pos["stop"]:
            _close(s, p, max(b["open"], pos["stop"]) + half + slip, date, "stop", q)

    pos = s["position"]
    s["stops"].append({"time": date, "value": pos["stop"]} if pos else {"time": date})

    # 3) ratchet trailing stop at the close
    if pos and _ok(b["atr"]):
        k = p.atr_mult * b["atr"]
        if pos["dir"] == 1:
            pos["extreme"] = max(pos["extreme"], b["high"])
            pos["stop"] = max(pos["stop"], pos["extreme"] - k)
        else:
            pos["extreme"] = min(pos["extreme"], b["low"])
            pos["stop"] = min(pos["stop"], pos["extreme"] + k)

    # 4) signals on the close
    L = p.breakout_lookback
    ready = _ok(b["sma"]) and _ok(b["atr"]) and (L == 0 or (_ok(b["hh"]) and _ok(b["ll"])))
    if ready:
        c = b["close"]
        trend = 1 if c > b["sma"] else (-1 if c < b["sma"] else 0)
        if pos:
            if p.exit_on_trend_flip and trend == -pos["dir"]:
                s["pending"] = {"type": "exit", "reason": "trend", "signal_date": date}
        else:
            if s["block"] and trend != s["block"]:
                s["block"] = 0
            direction = 0
            if L > 0:
                if trend == 1 and c > b["hh"]:
                    direction = 1
                elif trend == -1 and c < b["ll"]:
                    direction = -1
            elif trend != 0 and trend != s["block"]:
                direction = trend
            if direction == -1 and not p.allow_short:
                direction = 0
            if direction:
                s["pending"] = {"type": "entry", "dir": direction, "atr": b["atr"], "signal_date": date}

    # 5) mark to market on the close (exit side of the spread)
    unreal = 0.0
    if pos:
        pos["bars"] += 1
        unreal = pos["dir"] * pos["units"] * ((b["close"] - pos["dir"] * half) - pos["entry_price"]) * q
        s["bars_in_pos"] += 1
    s["equity"].append({"time": date, "value": s["cash"] + unreal})
    s["bars"] += 1
    s["last_bar"] = date
    s["last_close"] = b["close"]
    s["last_carry"] = b.get("carry", 0.0)
    if q != 1.0:
        s["last_q"] = q


def date_ord(d: str) -> int:
    return _date.fromisoformat(d).toordinal()


def bars_from(df: pd.DataFrame) -> list[dict]:
    cols = ["date", "open", "high", "low", "close", "sma", "atr", "hh", "ll"]
    for c in ("carry", "qjpy"):
        if c in df.columns:
            cols.append(c)
    return df[cols].to_dict("records")


def run(df_prepared: pd.DataFrame, p: Params, state: dict | None = None) -> dict:
    s = state if state is not None else new_state(p, start=df_prepared["date"].iloc[0] if len(df_prepared) else None)
    for b in bars_from(df_prepared):
        process_bar(s, b, p)
    return s


def unrealized(pos: dict, price: float, p: Params, q: float = 1.0) -> float:
    half = p.spread_pips * p.pip / 2.0
    return pos["dir"] * pos["units"] * ((price - pos["dir"] * half) - pos["entry_price"]) * q
