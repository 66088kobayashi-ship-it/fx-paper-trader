#!/usr/bin/env python3
"""Synthetic USD/JPY-like 15-minute BID candles for offline runs of research_shape.py.

  python scripts/make_synthetic_intraday.py /tmp/m15.csv --signal 0.3
  python research_shape.py --bars-csv /tmp/m15.csv --now 2026-12-04T00:00:00Z
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.synth_intraday import bars  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("out")
ap.add_argument("--start", default="2012-01-01")
ap.add_argument("--end", default="2026-12-01")
ap.add_argument("--seed", type=int, default=7)
ap.add_argument("--signal", type=float, default=0.0, help="planted shape strength (0 = pure noise)")
a = ap.parse_args()
df = bars(a.start, a.end, seed=a.seed, signal=a.signal)
df.to_csv(a.out)
print(f"wrote {len(df)} bars to {a.out}")
