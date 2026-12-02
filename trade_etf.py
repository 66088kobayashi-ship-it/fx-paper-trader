#!/usr/bin/env python3
"""M2: place the etf_blend_v2 portfolio on an Alpaca PAPER account and record fills.

Runs after paper_etf.py (weekdays, after the US close). Orders are market/day,
submitted after hours, so they execute at the next open.

  python trade_etf.py              # needs ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY; skips if absent
  python trade_etf.py --dry-run    # print the orders, submit nothing, write nothing

Rules
  * Target = 80% 60/40 + 20% A, using the latest month-end signal recorded by
    paper_etf.py (same decisions as the forward record).
  * Target share counts are fixed once per signal (2% cash buffer, whole
    shares, rounded toward zero) and reconciled daily until reached.
  * A long<->short flip is done in two steps (close today, open next run).
  * Symbols with an open order are left alone until it resolves.
  * A short the broker will not allow (asset not shortable) is dropped: its
    target becomes 0 and the deviation is recorded (shown on the dashboard).
  * Kill switch: create state/TRADING_DISABLED to stop placing orders.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state" / "alpaca_state.json"
PUBLIC = ROOT / "site" / "research" / "alpaca.json"
ETF_STATE = ROOT / "state" / "etf_paper.json"
KILL = ROOT / "state" / "TRADING_DISABLED"
CASH_BUFFER = 0.02
MAX_ABS_WEIGHT = 0.7
MAX_ORDER_NOTIONAL = 2.5  # x equity per run
SIXTY40 = {"SPY": 0.6, "IEF": 0.4}


def blend_weights(a_weights: dict, share: float) -> dict:
    w = {k: (1 - share) * v for k, v in SIXTY40.items()}
    for k, v in a_weights.items():
        w[k] = w.get(k, 0.0) + share * v
    return {k: v for k, v in w.items() if abs(v) > 1e-9}


def target_shares(weights: dict, equity: float, prices: dict) -> dict:
    out = {}
    for k, w in weights.items():
        if k not in prices or prices[k] <= 0:
            raise RuntimeError(f"no price for {k}")
        q = w * equity * (1 - CASH_BUFFER) / prices[k]
        out[k] = int(math.trunc(q))
    return {k: v for k, v in out.items() if v != 0}


def plan_orders(target: dict, current: dict, busy: set) -> list[dict]:
    orders = []
    for sym in sorted(set(target) | set(current)):
        if sym in busy:
            continue
        t = int(target.get(sym, 0))
        c = current.get(sym, 0.0)
        c = int(round(c)) if abs(c - round(c)) < 1e-6 else c
        if t == c:
            continue
        if c > 0 and t < 0:
            orders.append({"symbol": sym, "side": "sell", "qty": c, "reason": "flip: close long"})
        elif c < 0 and t > 0:
            orders.append({"symbol": sym, "side": "buy", "qty": -c, "reason": "flip: cover short"})
        else:
            d = t - c
            orders.append({"symbol": sym, "side": "buy" if d > 0 else "sell", "qty": abs(d), "reason": "rebalance"})
    return [o for o in orders if o["qty"] >= 1]


def new_state() -> dict:
    return {"signal": None, "weights": {}, "targets": {}, "ref": {}, "rebalances": [], "orders": [], "equity": [], "unshortable": {}}


def drop_unshortable(st: dict, client, current: dict) -> list[str]:
    """Targets that need a (larger) short in a non-shortable asset are set to 0 and recorded."""
    notes = []
    st.setdefault("unshortable", {})
    for sym, t in list(st["targets"].items()):
        if t >= 0 or current.get(sym, 0) <= t:
            continue  # not short, or already at/below target
        try:
            a = client.asset(sym)
        except Exception as e:
            print(f"[trade] asset check failed for {sym}: {e!r}")
            continue
        if not a.get("shortable", False):
            st["unshortable"][sym] = {"signal": st["signal"], "target": t, "weight": st["weights"].get(sym)}
            st["targets"][sym] = 0
            notes.append(f"{sym}: 空売り不可のため目標 {t} 株 → 0（理論値とのズレとして記録）")
    return notes


def update_fills(st: dict, client) -> None:
    for o in st["orders"]:
        if o.get("final"):
            continue
        try:
            x = client.order(o["id"])
        except Exception as e:
            print(f"[trade] order {o['symbol']} lookup failed: {e!r}")
            continue
        o["status"] = x.get("status")
        if x.get("filled_avg_price"):
            fp = float(x["filled_avg_price"])
            o["fill_price"] = fp
            o["filled_qty"] = float(x.get("filled_qty") or 0)
            o["filled_at"] = x.get("filled_at")
            sign = 1 if o["side"] == "buy" else -1
            if o.get("ref_price"):
                o["slippage_bps"] = round(sign * (fp - o["ref_price"]) / o["ref_price"] * 1e4, 2)
                o["slippage_usd"] = round(sign * (fp - o["ref_price"]) * o["filled_qty"], 2)
        o["final"] = o["status"] in ("filled", "canceled", "expired", "rejected", "done_for_day", "replaced")


def build_public(st: dict, acct: dict | None, positions: dict, status: str, etf: dict | None) -> dict:
    eq = st["equity"]
    base = eq[0] if eq else None
    series = [{"time": e["date"], "value": round(e["equity"] / base["equity"], 6)} for e in eq] if base else []
    theo = []
    if base and etf and etf.get("nav"):
        nav = {x["time"]: x["blend"] for x in etf["nav"]}
        b0 = next((v for d, v in sorted(nav.items()) if d >= base["date"]), None)
        if b0:
            theo = [{"time": d, "value": round(v / b0, 6)} for d, v in sorted(nav.items()) if d >= base["date"]]
    equity = float(acct["equity"]) if acct else None
    rows = []
    for sym in sorted(set(st["targets"]) | set(positions)):
        p = positions.get(sym, {"qty": 0.0, "mv": 0.0})
        rows.append({"symbol": sym, "qty": p["qty"], "target": st["targets"].get(sym, 0),
                     "w_actual": round(p["mv"] / equity, 4) if equity else None,
                     "w_target": round(st["weights"].get(sym, 0.0), 4)})
    filled = [o for o in st["orders"] if o.get("fill_price") and o.get("ref_price")]
    notional = sum(o["filled_qty"] * o["ref_price"] for o in filled)
    cost = sum(o.get("slippage_usd", 0.0) for o in filled)
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": status,
        "signal": st["signal"],
        "account": {"equity": equity, "cash": float(acct["cash"]) if acct else None,
                    "long_mv": float(acct.get("long_market_value") or 0) if acct else None,
                    "short_mv": float(acct.get("short_market_value") or 0) if acct else None} if acct else None,
        "baseline": base,
        "equity": series,
        "theoretical": theo,
        "positions": rows,
        "orders": st["orders"][-30:],
        "unshortable": st.get("unshortable", {}),
        "slippage": {"n_filled": len(filled), "notional": round(notional, 2), "cost_usd": round(cost, 2),
                     "avg_bps": round(cost / notional * 1e4, 2) if notional else None,
                     "n_rejected": sum(1 for o in st["orders"] if o.get("status") == "rejected")},
    }


def run(client, *, dry_run: bool, now: datetime, state_path=STATE, public_path=PUBLIC, etf_path=ETF_STATE, kill_path=KILL) -> dict:
    etf = json.loads(Path(etf_path).read_text()) if Path(etf_path).exists() else None
    st = json.loads(Path(state_path).read_text()) if Path(state_path).exists() else new_state()
    acct = client.account()
    if acct.get("trading_blocked") or acct.get("account_blocked"):
        raise RuntimeError("Alpaca account is blocked")
    equity = float(acct["equity"])
    if equity < 1000:
        raise RuntimeError(f"equity too small: {equity}")
    clock = client.clock()
    today = (clock.get("timestamp") or now.isoformat())[:10]
    positions = client.positions()
    busy = {o["symbol"] for o in client.open_orders()}
    disabled = Path(kill_path).exists()

    latest = etf["signals"][-1] if etf and etf.get("signals") else None
    if latest and latest["date"] != st["signal"]:
        w = blend_weights(latest["weights"], (etf or {}).get("a_share", 0.2))
        big = {k: v for k, v in w.items() if abs(v) > MAX_ABS_WEIGHT}
        if big:
            raise RuntimeError(f"target weight sanity check failed: {big}")
        syms = sorted(set(w) | set(positions))
        prices = client.last_prices(syms)
        targets = target_shares(w, equity, prices)
        print(f"[trade] new signal {latest['date']}: equity {equity:,.0f}, {len(targets)} targets")
        if not dry_run:
            st.update(signal=latest["date"], weights=w, targets=targets, ref=prices)
            st["rebalances"].append({"signal": latest["date"], "at": now.isoformat(timespec="seconds"), "equity": equity,
                                     "targets": targets, "ref_prices": prices})
        else:
            st = {**st, "signal": latest["date"], "weights": w, "targets": targets, "ref": prices}

    current = {k: v["qty"] for k, v in positions.items()}
    notes = drop_unshortable(st, client, current) if st["signal"] else []
    for n in notes:
        print(f"[trade] {n}")
    orders = plan_orders(st["targets"], current, busy) if st["signal"] else []
    notional = sum(o["qty"] * st["ref"].get(o["symbol"], 0) for o in orders)
    if notional > MAX_ORDER_NOTIONAL * equity:
        raise RuntimeError(f"order notional {notional:,.0f} exceeds {MAX_ORDER_NOTIONAL}x equity")
    for o in orders:
        print(f"[trade] {'DRY ' if dry_run or disabled else ''}{o['side']} {o['qty']} {o['symbol']} ({o['reason']})")
    status = "disabled" if disabled else "active"
    if not dry_run and not disabled:
        stamp = now.strftime("%Y%m%d%H%M%S")
        for i, o in enumerate(orders):
            try:
                x = client.submit(o["symbol"], o["qty"], o["side"], client_order_id=f"v2-{st['signal']}-{o['symbol']}-{stamp}-{i}")
                st["orders"].append({**o, "id": x["id"], "status": x.get("status"), "submitted_at": x.get("submitted_at"),
                                     "ref_price": st["ref"].get(o["symbol"]), "signal": st["signal"], "final": False})
            except Exception as e:
                st["orders"].append({**o, "id": None, "status": "rejected", "error": str(e)[:200], "final": True,
                                     "ref_price": st["ref"].get(o["symbol"]), "signal": st["signal"]})
                print(f"[trade] order rejected {o['symbol']}: {e}")
    if not dry_run:
        update_fills(st, client)
        if not st["equity"] or st["equity"][-1]["date"] != today:
            st["equity"].append({"date": today, "equity": equity, "long_mv": float(acct.get("long_market_value") or 0),
                                 "short_mv": float(acct.get("short_market_value") or 0)})
        Path(state_path).parent.mkdir(parents=True, exist_ok=True)
        Path(state_path).write_text(json.dumps(st, ensure_ascii=False, indent=1))
        pub = build_public(st, acct, positions, status, etf)
        Path(public_path).parent.mkdir(parents=True, exist_ok=True)
        Path(public_path).write_text(json.dumps(pub, ensure_ascii=False, separators=(",", ":")))
    return {"orders": orders, "status": status, "state": st, "notes": notes}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        print("[trade] Alpaca keys not configured; skipping (set repository secrets ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY)")
        if not PUBLIC.exists():
            PUBLIC.parent.mkdir(parents=True, exist_ok=True)
            PUBLIC.write_text(json.dumps({"status": "not_configured", "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
        return 0
    from fxpaper.broker import Alpaca

    res = run(Alpaca(key, secret), dry_run=a.dry_run, now=datetime.now(timezone.utc))
    if res["notes"] and not a.dry_run:
        from fxpaper.validate import write_alerts

        write_alerts(res["notes"], "Alpaca 発注（trade_etf.py）")
    print(f"[trade] status {res['status']}; {len(res['orders'])} order(s) {'planned' if a.dry_run else 'submitted'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
