#!/usr/bin/env python3
"""Fetch data -> backtest -> advance paper account -> write dashboard JSON.

Usage:
  python run.py                     # normal (GitHub Actions)
  python run.py --reset-paper       # restart the forward paper account
  python run.py --csv data.csv --no-quote --now 2026-12-03T01:00:00Z   # offline
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from fxpaper import data as D
from fxpaper import rates as RT
from fxpaper import report
from fxpaper import validate as V
from fxpaper.strategy import Params, new_state, prepare, run

ROOT = Path(__file__).resolve().parent


def load_json(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def write_json(path: Path, obj, compact=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if compact:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    else:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    ap.add_argument("--state", default=str(ROOT / "state" / "paper_state.json"))
    ap.add_argument("--out", default=str(ROOT / "site" / "data" / "dashboard.json"))
    ap.add_argument("--csv", help="offline OHLC csv (Date,Open,High,Low,Close)")
    ap.add_argument("--now", help="override current time (ISO8601, for testing)")
    ap.add_argument("--usd-rate", type=float, help="offline: constant USD rate (decimal) instead of ^IRX")
    ap.add_argument("--no-quote", action="store_true")
    ap.add_argument("--reset-paper", action="store_true")
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text())
    p = Params.from_config(cfg)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None

    # ---- data
    raw, tz = D.load_csv(a.csv) if a.csv else D.fetch_daily(cfg["symbol"], cfg["data_start"])
    df_all, forming = D.split_complete(raw, tz, now)
    # guard: abort before touching the paper state if the data looks wrong
    warns = V.check_ohlc(df_all, cfg["symbol"], price_range=(50.0, 400.0), hard_ret=0.12, warn_ret=0.04)
    warns += V.staleness(df_all["date"].iloc[-1], (now or datetime.now().astimezone()).date(), 5, cfg["symbol"])
    if not a.csv and D.LAST_SOURCE.get(cfg["symbol"]) != "yahoo":
        warns.append(f"{cfg['symbol']}: Yahoo unavailable, used {D.LAST_SOURCE.get(cfg['symbol'])}")
    if len(df_all) < p.sma_period + 50:
        print(f"not enough data: {len(df_all)} bars", file=sys.stderr)
        return 1
    usd = a.usd_rate if a.usd_rate is not None else (0.03 if a.csv else RT.fetch_usd_rate(cfg["data_start"], write_cache=True))
    if not isinstance(usd, float):
        V.check_rate(float(usd["usd"].iloc[-1]), "USD 3M rate (^IRX)")
        if RT.LAST_SOURCE["usd"] != "yahoo":
            warns.append(f"USD 3M rate: {RT.LAST_SOURCE['usd']}")
    V.write_alerts(warns, "FX update (run.py)")
    df_all = RT.attach_carry(df_all, usd)
    df = prepare(df_all, p)
    last = df.iloc[-1]
    print(f"[run] carry {last['date']}: usd {last['usd']:.4f} - jpy {last['jpy']:.4f} = {last['carry']:.4f}")
    print(f"[run] {len(df)} complete bars {df['date'].iloc[0]} .. {df['date'].iloc[-1]} (tz={tz}); forming={forming and forming['date']}")

    # ---- paper state
    state_path = Path(a.state)
    paper = None if a.reset_paper else load_json(state_path)
    cfg_start = cfg.get("paper_start", "auto")
    if paper is not None:
        if paper.get("fingerprint") != p.fingerprint():
            print(
                "ERROR: strategy/account/cost params changed since the paper account started.\n"
                "       Run the workflow with reset_paper=true (or `python run.py --reset-paper`),\n"
                "       or revert config.json. The forward record must not mix parameter sets.",
                file=sys.stderr,
            )
            return 2
        if cfg_start != "auto" and paper.get("start") != cfg_start:
            print(f"ERROR: paper_start changed ({paper.get('start')} -> {cfg_start}); reset required.", file=sys.stderr)
            return 2
    else:
        start = D.exchange_today(tz, now) if cfg_start == "auto" else cfg_start
        paper = new_state(p, start=start)
        paper["created_at"] = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
        print(f"[run] new paper account, start={start}")

    mask = df["date"] >= paper["start"]
    if paper["last_bar"]:
        mask &= df["date"] > paper["last_bar"]
    new_bars = df[mask]
    run(new_bars, p, paper)
    print(f"[run] paper: +{len(new_bars)} bar(s), last_bar={paper['last_bar']}, trades={len(paper['trades'])}, cash={paper['cash']:.0f}")
    write_json(state_path, paper)

    # ---- backtest (recomputed every run; ends where the paper account starts)
    bt_df = df[(df["date"] >= cfg["backtest_start"]) & (df["date"] < paper["start"])]
    backtest = run(bt_df, p, new_state(p, start=cfg["backtest_start"]))
    print(f"[run] backtest: {len(bt_df)} bars, trades={len(backtest['trades'])}, equity={backtest['cash']:.0f}")

    # ---- quote + report
    quote = None if (a.no_quote or a.csv) else D.fetch_quote(cfg["symbol"])
    dash = report.build(
        symbol=cfg["symbol"],
        p=p,
        df=df,
        forming=forming,
        chart_start=cfg["backtest_start"],
        paper=paper,
        backtest=backtest,
        quote=quote,
        tz=tz,
    )
    write_json(Path(a.out), dash, compact=True)
    print(f"[run] wrote {a.out} ({Path(a.out).stat().st_size/1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
