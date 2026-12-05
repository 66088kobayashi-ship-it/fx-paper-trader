#!/usr/bin/env python3
"""Evidence meters for the forward records -> site/data/evidence.json (dashboard).

Each meter is the testing-by-betting e-process of fxpaper/evidence.py over a
strategy's forward outcomes only (from its own start date). If the strategy has no
edge after costs, the chance that its meter EVER reaches 20 is at most 5%, however
often it is looked at. Reference display: each strategy's pre-registered review
(PREREGISTRATION.md) is unchanged.

The unit of each meter (about one standard deviation of one outcome) was fixed on
2026-12-05 from data before the forward records (PREREGISTRATION.md, 証拠メーター):

  fx_mom_v1          daily change of the paper account (JPY), unit 1,500 JPY
                     (2012-2026 backtest of the same rules: daily s.d. 1,505 JPY)
  gotobi_short_v1    net pips of each gotobi trade, unit 25 pips
                     (2003-2026 gotobi mornings: s.d. about 26 pips)
  fx_econmom_fwd_v1  daily return, unit 0.0014 (2017-2026 test: 2.2% a year)

  python evidence_board.py [--root DIR] [--out site/data/evidence.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from fxpaper import evidence as EV

ROOT = Path(__file__).resolve().parent

METERS = [
    {"key": "fx_mom_v1", "label": "ドル円トレンド（fx_mom_v1）", "state": "state/paper_state.json", "id_field": "strategy",
     "kind": "equity_jpy", "unit": 1500.0, "outcome": "1日の口座の増減", "unit_label": "1,500円"},
    {"key": "gotobi_short_v1", "label": "ゴトー日の売り", "state": "state/gotobi_paper.json", "id_field": "name",
     "kind": "gotobi_pips", "unit": 25.0, "outcome": "1回の損益", "unit_label": "25銭"},
    {"key": "fx_econmom_fwd_v1", "label": "経済モメンタム", "state": "state/econmom_paper.json", "id_field": "name",
     "kind": "daily_ret", "unit": 0.0014, "outcome": "1日のリターン", "unit_label": "0.14%"},
]


def outcomes(m: dict, st: dict) -> tuple[list[str], np.ndarray]:
    """(dates, outcomes) of the forward record, oldest first."""
    if m["kind"] == "equity_jpy":
        eq = st.get("equity") or []
        v = [float(st["params"]["initial_capital"])] + [float(x["value"]) for x in eq]
        return [x["time"] for x in eq], np.diff(np.array(v, dtype=float))
    if m["kind"] == "gotobi_pips":
        rows = [x for x in st.get("days") or [] if x.get("gotobi") and not x.get("missing")]
        return [x["day"] for x in rows], np.array([float(x["pips"]) for x in rows], dtype=float)
    if m["kind"] == "daily_ret":
        rows = st.get("days") or []
        return [x["date"] for x in rows], np.array([float(x["ret"]) for x in rows], dtype=float)
    raise ValueError(m["kind"])


def meter(m: dict, root: Path) -> dict:
    out = {k: m[k] for k in ("key", "label", "unit", "unit_label", "outcome")}
    path = root / m["state"]
    if not path.exists():
        return out | {"n": 0, "value": 1.0, "max": 1.0, "passed_on": None, "history": [], "note": "記録がまだない"}
    st = json.loads(path.read_text())
    if st.get(m["id_field"]) != m["key"]:
        return out | {"n": 0, "value": None, "max": None, "passed_on": None, "history": [],
                      "note": f"記録の戦略名が {st.get(m['id_field'])} で、{m['key']} ではない"}
    dates, x = outcomes(m, st)
    if len(dates) != len(set(dates)) or dates != sorted(dates):
        raise ValueError(f"{m['key']}: outcome dates are not strictly increasing")
    e = EV.eprocess(x, m["unit"])
    k = EV.first_pass(e)
    return out | {
        "start": st.get("start"), "n": int(len(x)), "value": round(float(e[-1]), 4) if len(e) else 1.0,
        "max": round(float(e.max()), 4) if len(e) else 1.0, "passed_on": dates[k] if k is not None else None,
        "capped": int((x / m["unit"] < -EV.CAP).sum()),
        "history": [{"time": d, "value": round(float(v), 5)} for d, v in zip(dates, e)],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=str(ROOT / "site" / "data" / "evidence.json"))
    a = ap.parse_args()
    root = Path(a.root)
    board = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pass": EV.PASS,
             "lambdas": list(EV.LAMBDAS), "cap": EV.CAP, "meters": [meter(m, root) for m in METERS]}
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(board, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, path)
    for x in board["meters"]:
        print(f"[evidence] {x['key']}: n {x['n']}, meter {x['value']} (max {x['max']}, passed {x['passed_on']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
