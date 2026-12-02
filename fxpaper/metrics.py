from __future__ import annotations

import math

import numpy as np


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
        series = np.concatenate([[initial_capital], eq])
        peak = np.maximum.accumulate(series)
        out["max_dd"] = float(((series - peak) / peak).min())
        rets = np.diff(series) / series[:-1]
        sd = rets.std(ddof=1)
        out["sharpe"] = float(rets.mean() / sd * math.sqrt(252)) if sd > 0 else None
        years = len(eq) / 252.0
        out["cagr"] = float((eq[-1] / initial_capital) ** (1 / years) - 1) if years >= 1 and eq[-1] > 0 else None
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
    else:
        out.update(win_rate=None, profit_factor=None, avg_r=None, expectancy=None, avg_bars=None, best=None, worst=None)

    if bench:
        first, last = bench
        out["bench_return"] = last / first - 1.0  # USD/JPY 1x buy & hold (no swap)
    return out
