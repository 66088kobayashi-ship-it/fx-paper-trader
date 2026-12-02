"""Build the JSON consumed by the GitHub Pages dashboard."""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from .metrics import stats
from .strategy import Params, unrealized


def _r(x, n=3):
    return None if x is None else round(float(x), n)


def _trade(t: dict) -> dict:
    return {
        **t,
        "entry_price": _r(t["entry_price"]),
        "exit_price": _r(t["exit_price"]),
        "pnl": _r(t["pnl"], 0),
        "pips": _r(t["pips"], 1),
        "r": _r(t["r"], 2),
        "swap": _r(t.get("swap", 0.0), 0),
    }


def _position(pos: dict | None, mark: float | None, mark_time: str | None, p: Params) -> dict | None:
    if not pos:
        return None
    out = {
        "id": pos["id"],
        "dir": "long" if pos["dir"] == 1 else "short",
        "units": pos["units"],
        "entry_date": pos["entry_date"],
        "entry_price": _r(pos["entry_price"]),
        "init_stop": _r(pos["init_stop"]),
        "stop": _r(pos["stop"]),
        "risk_jpy": _r(pos["risk_jpy"], 0),
        "bars": pos["bars"],
        "swap": _r(pos.get("swap", 0.0), 0),
    }
    if mark is not None:
        u = unrealized(pos, mark, p)
        out.update(
            mark=_r(mark),
            mark_time=mark_time,
            unrealized=_r(u, 0),
            r_now=_r((u + pos.get("swap", 0.0)) / pos["risk_jpy"], 2) if pos["risk_jpy"] else None,
            stop_distance_pips=_r(pos["dir"] * (mark - pos["stop"]) / p.pip, 1),
            stop_breached=bool((mark <= pos["stop"]) if pos["dir"] == 1 else (mark >= pos["stop"])),
        )
    return out


def _compress_stops(stops: list[dict]) -> list[dict]:
    """Keep stop points while in a position plus one whitespace point after each exit."""
    out, prev_has = [], False
    for s in stops:
        has = "value" in s
        if has:
            out.append({"time": s["time"], "value": _r(s["value"])})
        elif prev_has:
            out.append({"time": s["time"]})
        prev_has = has
    return out


def section(
    state: dict, p: Params, closes: pd.Series, mark: float | None, mark_time: str | None, next_time: str | None = None
) -> dict:
    """closes: Series indexed by date for benchmark lookup."""
    bench = None
    if state["equity"]:
        first_date, last_date = state["equity"][0]["time"], state["equity"][-1]["time"]
        prev = closes[closes.index < first_date]
        base = float(prev.iloc[-1]) if len(prev) else float(closes.loc[first_date])
        bench = (base, float(closes.loc[last_date]))
    st = stats(state, p.initial_capital, bench)
    live_eq = st["equity"]
    pos = _position(state["position"], mark, mark_time, p)
    if pos and "unrealized" in pos:
        live_eq = state["cash"] + pos["unrealized"]
    for k in ("return", "max_dd", "sharpe", "cagr", "win_rate", "profit_factor", "avg_r", "exposure", "bench_return", "avg_bars", "long_win_rate", "short_win_rate"):
        if k in st:
            st[k] = _r(st[k], 4)
    for k in ("equity", "pnl", "expectancy", "best", "worst", "swap", "long_pnl", "short_pnl"):
        if k in st:
            st[k] = _r(st[k], 0)
    st["live_equity"] = _r(live_eq, 0)
    st["live_return"] = _r(live_eq / p.initial_capital - 1.0, 4)
    stops = _compress_stops(state["stops"])
    if next_time and state["position"] and (not stops or next_time > stops[-1]["time"]):
        # stop level that applies to the bar currently forming
        stops.append({"time": next_time, "value": _r(state["position"]["stop"])})
    return {
        "start": state.get("start"),
        "last_bar": state.get("last_bar"),
        "cash": _r(state["cash"], 0),
        "stats": st,
        "equity": [{"time": e["time"], "value": round(e["value"])} for e in state["equity"]],
        "stops": stops,
        "trades": [_trade(t) for t in state["trades"]],
        "position": pos,
        "pending": state.get("pending"),
    }


def build(
    *,
    symbol: str,
    p: Params,
    df: pd.DataFrame,
    forming: dict | None,
    chart_start: str,
    paper: dict,
    backtest: dict,
    quote: dict | None,
    tz: str,
) -> dict:
    closes = df.set_index("date")["close"]
    last_close = float(df["close"].iloc[-1])
    last_date = df["date"].iloc[-1]
    if quote:
        mark, mark_time, source = quote["price"], quote["time"], "quote"
    elif forming:
        mark, mark_time, source = float(forming["close"]), forming["date"], "forming"
    else:
        mark, mark_time, source = last_close, last_date, "close"
    prev_close = float(df["close"].iloc[-2]) if len(df) > 1 else None
    price = {
        "value": _r(mark),
        "ref": _r(last_close if source != "close" else prev_close),
        "time": mark_time,
        "source": source,
    }

    view = df[df["date"] >= chart_start]
    candles = [
        {"time": r.date, "open": _r(r.open), "high": _r(r.high), "low": _r(r.low), "close": _r(r.close)}
        for r in view.itertuples()
    ]
    if forming:
        candles.append(
            {
                "time": forming["date"],
                "open": _r(forming["open"]),
                "high": _r(forming["high"]),
                "low": _r(forming["low"]),
                "close": _r(forming["close"]),
            }
        )
    sma = [{"time": r.date, "value": _r(r.sma)} for r in view.itertuples() if pd.notna(r.sma)]

    last = df.iloc[-1]
    L = p.breakout_lookback
    signal = {
        "date": last["date"],
        "close": _r(last["close"]),
        "sma": _r(last["sma"]) if pd.notna(last["sma"]) else None,
        "atr": _r(last["atr"]) if pd.notna(last["atr"]) else None,
        "usd_rate": _r(last.get("usd"), 4) if "usd" in df.columns else None,
        "jpy_rate": _r(last.get("jpy"), 4) if "jpy" in df.columns else None,
        "carry": _r(last.get("carry"), 4) if "carry" in df.columns else None,
        "hh": _r(last["hh"]) if L > 0 and pd.notna(last["hh"]) else None,
        "ll": _r(last["ll"]) if L > 0 and pd.notna(last["ll"]) else None,
    }
    if signal["sma"] is not None:
        signal["trend"] = 1 if last["close"] > last["sma"] else (-1 if last["close"] < last["sma"] else 0)
    # next bar's breakout levels include today's bar
    if L > 0:
        tail = df.tail(L)
        signal["next_hh"] = _r(tail["high"].max())
        signal["next_ll"] = _r(tail["low"].min())

    bt_mark_date = backtest["last_bar"]
    bt_mark = float(closes.loc[bt_mark_date]) if bt_mark_date else None

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol,
        "exchange_tz": tz,
        "strategy": {k: v for k, v in p.__dict__.items()},
        "fingerprint": p.fingerprint(),
        "quote": quote,
        "last_complete_bar": last_date,
        "price": price,
        "prev_close": _r(prev_close),
        "last_close": _r(last_close),
        "forming": forming is not None,
        "signal": signal,
        "candles": candles,
        "sma": sma,
        "paper": section(paper, p, closes, mark, mark_time, forming["date"] if forming else None),
        "backtest": section(backtest, p, closes, bt_mark, bt_mark_date),
    }
