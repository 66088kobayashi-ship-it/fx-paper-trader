from __future__ import annotations

import math
from datetime import date

import numpy as np


def curve_stats(eq, dates: list[str], initial: float) -> dict:
    """Drawdown, annualised Sharpe and CAGR from a daily equity curve."""
    eq = np.asarray(eq, dtype=float)
    series = np.concatenate([[initial], eq])
    peak = np.maximum.accumulate(series)
    rets = np.diff(series) / series[:-1]
    days = max((date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days, 1)
    years = days / 365.25
    ppy = len(eq) / years if years > 0.25 else 260.0
    sd = rets.std(ddof=1) if len(rets) > 1 else 0.0
    return {
        "max_dd": float(((series - peak) / peak).min()),
        "sharpe": float(rets.mean() / sd * math.sqrt(ppy)) if sd > 0 else None,
        "cagr": float((eq[-1] / initial) ** (1 / years) - 1) if years >= 1 and eq[-1] > 0 else None,
    }


def stats(state: dict, initial_capital: float, bench: tuple[float, float] | None = None) -> dict:
    eq = np.array([e["value"] for e in state["equity"]], dtype=float)
    trades = state["trades"]
    out: dict = {
        "start": state["equity"][0]["time"] if len(eq) else state.get("start"),
        "end": state["equity"][-1]["time"] if len(eq) else None,
        "equity": float(eq[-1]) if len(eq) else float(initial_capital),
        "n_trades": len(trades),
        "exposure": (state["bars_in_pos"] / state["bars"]) if state["bars"] else 0.0,
    }
    out["pnl"] = out["equity"] - initial_capital
    out["return"] = out["equity"] / initial_capital - 1.0

    if len(eq) > 1:
        out.update(curve_stats(eq, [e["time"] for e in state["equity"]], initial_capital))
    else:
        out.update(max_dd=0.0, sharpe=None, cagr=None)

    if trades:
        pnl = np.array([t["pnl"] for t in trades])
        wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
        out["win_rate"] = float(len(wins) / len(pnl))
        out["profit_factor"] = float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None
        out["avg_r"] = float(np.mean([t["r"] for t in trades]))
        out["expectancy"] = float(pnl.mean())
        out["avg_bars"] = float(np.mean([t["bars"] for t in trades]))
        out["best"] = float(pnl.max())
        out["worst"] = float(pnl.min())
        for side in ("long", "short"):
            tt = [t for t in trades if t["dir"] == side]
            out[f"{side}_n"] = len(tt)
            out[f"{side}_pnl"] = float(sum(t["pnl"] for t in tt))
            out[f"{side}_win_rate"] = float(np.mean([t["pnl"] > 0 for t in tt])) if tt else None
    else:
        out.update(win_rate=None, profit_factor=None, avg_r=None, expectancy=None, avg_bars=None, best=None, worst=None)

    pos = state.get("position")
    out["swap"] = float(sum(t.get("swap", 0.0) for t in trades) + (pos.get("swap", 0.0) if pos else 0.0))

    if bench:
        first, last = bench
        out["bench_return"] = last / first - 1.0  # USD/JPY 1x buy & hold (no swap)
    return out
