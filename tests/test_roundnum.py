"""fx_round_v1 rules on hand-made minute paths (prices in tenths of a pip)."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fxpaper import roundnum as R
from tests import synth_intraday

C = R.Costs(spread=3, slip=2)
ROOT = Path(__file__).resolve().parents[1]


def mk(rows, start="2025-03-04 01:00"):  # Tuesday 20:00 New York (EST): early in the trading day
    t0 = pd.Timestamp(start, tz="UTC").value // 10**9
    t = t0 + 60 * np.arange(len(rows))
    o, h, l, c = np.array(rows, dtype=np.int64).T  # noqa: E741
    return R.minutes(t, o, h, l, c)


def flat(px, n):
    return [(px, px, px, px)] * n


# ---------------------------------------------------------------- breakout


def test_breakout_long_time_exit():
    rows = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025), (150_030, 150_100, 150_030, 150_100)] + flat(150_100, 200)
    tr = R.breakout(mk(rows), R.Breakout(), C)
    assert len(tr) == 1
    x = tr.iloc[0]
    assert (x.signal, x.entry, x.dir, x.level) == (70, 71, 1, 150_000)
    assert x.entry_px == 150_033  # next open + spread
    assert x.exit == 71 + 119 and x.reason == "time"
    assert x.pnl == 150_100 - 150_033


def test_breakout_long_stop():
    rows = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025), (150_030, 150_040, 150_010, 150_010)] \
        + flat(150_010, 8) + [(150_010, 150_010, 149_890, 149_900)] + flat(149_900, 200)
    x = R.breakout(mk(rows), R.Breakout(), C).iloc[0]
    assert x.reason == "stop" and x.exit == 80
    assert x.pnl == (149_900 - 2) - 150_033  # stop at the level - 10 pips, minus slip


def test_breakout_short_mirror():
    rows = flat(150_050, 70) + [(150_050, 150_050, 149_970, 149_975), (149_970, 149_970, 149_900, 149_900)] + flat(149_900, 200)
    x = R.breakout(mk(rows), R.Breakout(), C).iloc[0]
    assert (x.dir, x.level, x.entry_px) == (-1, 150_000, 149_970)
    assert x.pnl == 149_970 - (149_900 + 3)  # bought back at the ask


def test_breakout_needs_an_hour_on_the_other_side():
    rows = flat(149_950, 30) + [(149_950, 150_010, 149_950, 150_010)] + flat(149_950, 39) \
        + [(149_950, 150_030, 149_950, 150_025)] + flat(150_100, 200)
    assert len(R.breakout(mk(rows), R.Breakout(), C)) == 0


def test_breakout_close_must_clear_two_pips():
    rows = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_019)] + flat(150_019, 200)
    assert len(R.breakout(mk(rows), R.Breakout(), C)) == 0


def test_breakout_offset_grid():
    rows = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025)] + flat(150_025, 200)
    m = mk(rows)
    assert len(R.breakout(m, R.Breakout(), C, offset=100)) == 0  # levels ...149.600, 150.100
    rows = flat(150_050, 70) + [(150_050, 150_130, 150_050, 150_125)] + flat(150_125, 200)
    x = R.breakout(mk(rows), R.Breakout(), C, offset=100).iloc[0]
    assert x.level == 150_100


def test_breakout_not_when_the_hold_runs_past_the_flat_time():
    rows = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025)] + flat(150_025, 200)
    assert len(R.breakout(mk(rows, "2025-03-04 19:00"), R.Breakout(), C)) == 0  # entry 15:11 New York
    assert len(R.breakout(mk(rows, "2025-03-04 17:00"), R.Breakout(), C)) == 1  # entry 13:11


def test_breakout_one_position_at_a_time():
    up = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025)] + flat(150_480, 69) \
        + [(150_480, 150_530, 150_480, 150_530)] + flat(150_600, 300)
    assert len(R.breakout(mk(up), R.Breakout(), C)) == 1  # the second break comes while the first is open
    stopped = flat(149_950, 70) + [(149_950, 150_030, 149_950, 150_025), (150_030, 150_030, 149_880, 149_890)] \
        + flat(150_480, 68) + [(150_480, 150_530, 150_480, 150_530)] + flat(150_600, 300)
    tr = R.breakout(mk(stopped), R.Breakout(), C)
    assert list(tr["level"]) == [150_000, 150_500]


def reference_breakout(m, rule, costs, offset):
    """Straight loop, written independently of the vectorized version."""
    t, o, h, l, c = m["t"], m["o"], m["h"], m["l"], m["c"]  # noqa: E741
    n, g, sp, sl = len(t), rule.grid, costs.spread, costs.slip
    out, busy = [], -1
    for i in range(n):
        if i < busy:
            continue
        prev = [c[j] for j in range(max(0, i - rule.lookback), i) if t[j] >= t[i] - rule.lookback * 60]
        if len(prev) < rule.min_obs:
            continue
        d = lvl = None
        L = offset + g * ((c[i] - rule.clear - offset) // g)
        if max(prev) < L:
            d, lvl = 1, L
        L = offset + g * (-((-(c[i] + rule.clear - offset)) // g))
        if min(prev) > L:
            d, lvl = -1, L
        if d is None or i + 1 >= n:
            continue
        e = i + 1
        if t[e] - t[i] > rule.max_gap * 60 or m["day"][e] != m["day"][i] or not m["before_flat"][e]:
            continue
        if m["mod"][e] + rule.hold > R.flat_minute():
            continue
        stop = lvl - d * rule.stop
        entry = o[e] + sp if d > 0 else o[e]
        j, px = e, None
        while j < n and t[j] < t[e] + rule.hold * 60:
            if d > 0 and l[j] <= stop:
                px = min(o[j], stop) - sl
                break
            if d < 0 and h[j] + sp >= stop:
                px = max(o[j] + sp, stop) + sl
                break
            j += 1
        if px is None:
            j -= 1
            px = c[j] if d > 0 else c[j] + sp
        out.append((i, e, j, d, lvl, (px - entry) * d))
        busy = j
    return out


@pytest.mark.parametrize("offset", [0, 150, 350])
def test_breakout_matches_reference_on_random_minutes(offset):
    df = synth_intraday.bars("2025-03-03", "2025-03-15", seed=3, minutes=1, sigma=0.03, base=150.0)
    m = R.from_frame(df)
    tr = R.breakout(m, R.Breakout(), C, offset)
    ref = reference_breakout(m, R.Breakout(), C, offset)
    assert len(tr) > 20
    got = list(zip(tr.signal, tr.entry, tr.exit, tr.dir, tr.level, tr.pnl))
    assert got == [tuple(float(v) if k == 5 else int(v) for k, v in enumerate(x)) for x in ref]


# ---------------------------------------------------------------- fade


def downtrend():
    """20 bars falling 3 pips per 15 minutes: the last close (150.040) is far below the SMA."""
    return [(150_640 - 2 * k, 150_640 - 2 * k, 150_638 - 2 * k, 150_638 - 2 * k) for k in range(300)]


def test_fade_long_half_then_trailing_stop():
    rows = downtrend() + [(150_040, 150_040, 149_940, 149_950)]  # buy limit 149.950 (5 pips under 150.00) fills
    rows += [(149_950 + 25 * k, 149_975 + 25 * k, 149_950 + 25 * k, 149_975 + 25 * k) for k in range(17)]  # 301-317
    rows += [(150_400, 150_400, 150_380, 150_400)] * 42  # minutes 318-359
    rows += [(150_400, 150_400, 150_390, 150_400)] * 5  # 360-364: above the new stop (150.380)
    rows += [(150_400, 150_400, 150_300, 150_300)] + flat(150_300, 40)  # minute 365 hits the trailing stop
    m = mk(rows)
    tr = R.fade(m, R.Fade(), C)
    assert len(tr) == 1
    x = tr.iloc[0]
    assert (x.entry, x.dir, x.level, x.entry_px) == (300, 1, 150_000, 149_950)
    assert x.reason == "half+stop" and x.exit == 365
    assert x.pnl == 0.5 * 400 + 0.5 * (150_380 - 2 - 149_950)  # half at +2R, the rest at the 2-bar low


def test_fade_long_stop():
    rows = downtrend() + [(150_040, 150_040, 149_940, 149_950), (149_950, 149_950, 149_740, 149_745)] + flat(149_745, 60)
    x = R.fade(mk(rows), R.Fade(), C).iloc[0]
    assert x.reason == "stop" and x.exit == 301 and x.pnl == (149_750 - 2) - 149_950


def test_fade_stop_assumed_when_one_minute_reaches_both():
    rows = downtrend() + [(150_040, 150_040, 149_940, 149_950), (149_950, 150_360, 149_740, 150_000)] + flat(150_000, 60)
    x = R.fade(mk(rows), R.Fade(), C).iloc[0]
    assert x.reason == "stop" and x.pnl == (149_750 - 2) - 149_950


def test_fade_fill_minute_reaching_the_stop_is_a_stop():
    rows = downtrend() + [(150_040, 150_040, 149_700, 149_800)] + flat(149_800, 60)
    x = R.fade(mk(rows), R.Fade(), C).iloc[0]
    assert x.exit == 300 and x.reason == "stop" and x.pnl == (149_750 - 2) - 149_950


def test_fade_limit_needs_the_price_through_it():
    touch = downtrend() + [(150_040, 150_040, 149_947, 149_960)] + flat(149_960, 60)  # ask low = the limit
    assert len(R.fade(mk(touch), R.Fade(), C)) == 0
    through = downtrend() + [(150_040, 150_040, 149_942, 149_960)] + flat(149_960, 60)  # 0.5 pips past it
    assert R.fade(mk(through), R.Fade(), C).iloc[0].entry_px == 149_950
    opened = downtrend() + [(149_930, 149_960, 149_930, 149_960)] + flat(149_960, 60)  # opens under the limit
    assert R.fade(mk(opened), R.Fade(), C).iloc[0].entry_px == 149_933  # the open ask, a better price


def test_fade_target_needs_the_price_through_it():
    base = downtrend() + [(150_040, 150_040, 149_940, 149_950), (149_950, 150_354, 149_950, 150_300)]
    x = R.fade(mk(base + flat(150_300, 60)), R.Fade(), C).iloc[0]
    assert x.reason == "flat"  # a touch of the target (150.350 + 0.4) is not a fill
    x = R.fade(mk(downtrend() + [(150_040, 150_040, 149_940, 149_950), (149_950, 150_355, 149_950, 150_300)]
                  + flat(150_300, 60)), R.Fade(), C).iloc[0]
    assert x.reason.startswith("half")


def test_fade_closed_at_the_flat_time():
    rows = downtrend() + [(150_040, 150_040, 149_940, 149_990)] + flat(149_990, 99)
    m = mk(rows, "2025-03-04 16:00")  # 11:00 New York: flat at 16:45 = minute 345
    x = R.fade(m, R.Fade(), C).iloc[0]
    assert x.reason == "flat" and x.exit == 344 and x.pnl == 149_990 - 149_950


def test_fade_short_mirror():
    up = [(149_360 + 2 * k, 149_362 + 2 * k, 149_360 + 2 * k, 149_362 + 2 * k) for k in range(300)]  # last close 149.960
    rows = up + [(149_960, 150_055, 149_960, 150_050), (150_050, 150_260, 150_050, 150_250)] + flat(150_250, 60)
    x = R.fade(mk(rows), R.Fade(), C).iloc[0]
    assert (x.dir, x.level, x.entry_px) == (-1, 150_000, 150_050)  # sell limit 5 pips over the figure
    assert x.reason == "stop" and x.pnl == 150_050 - (150_250 + 2)  # stop 20 pips over the entry (ask)


def test_fade_not_without_a_strong_move():
    rows = flat(150_040, 300) + [(150_040, 150_040, 149_900, 149_950)] + flat(149_950, 60)
    assert len(R.fade(mk(rows), R.Fade(), C)) == 0


# ---------------------------------------------------------------- statistics and the runner


def test_bootstrap_means_and_sign():
    rs = np.array([10.0, 20.0, 0.0, 30.0])
    rn = np.array([1.0, 2.0, 0.0, 1.0])
    cs = np.array([0.0, -4.0, 2.0, 2.0])
    cn = np.array([2.0, 2.0, 2.0, 2.0])
    b = R.bootstrap((rs, rn), (cs, cn), n_boot=500, seed=1)
    assert b["round"] == pytest.approx(15.0) and b["control"] == pytest.approx(0.0)
    assert b["diff"] == pytest.approx(15.0) and b["diff_t"] > 0 and b["days"] == 4


def test_runner_offline(tmp_path):
    df = synth_intraday.bars("2025-03-03", "2025-04-12", seed=5, minutes=1, sigma=0.03, base=150.0)
    csv = tmp_path / "m1.csv"
    df.to_csv(csv)
    out = tmp_path / "round.json"
    subprocess.run([sys.executable, "research_round.py", "--minutes-csv", str(csv), "--out", str(out)], cwd=ROOT, check=True)
    j = json.loads(out.read_text())
    for name in ("breakout", "fade"):
        res = j["rules"][name]
        assert [c["id"] for c in res["criteria"]] == [1, 2, 3, 4]
        assert res["round"]["n"] > 0 and res["control"]["n"] > 0
        assert isinstance(res["pass"], bool)
    assert len(j["rules"]["fade"]["controls_pips"]) == 14 and len(j["rules"]["breakout"]["controls_pips"]) == 7
    assert "hold60" in j["rules"]["breakout"]
