"""fx_shape_v1 labels: the vectorised labeller must equal the bar-by-bar loop, and the
clock must keep every trade inside one trading day."""
import numpy as np
import pandas as pd
import pytest

from fxpaper import barrier as B
from fxpaper.indicators import atr
from tests.synth_intraday import bars as synth

SPREAD, SLIP = 0.003, 0.002


def _bars(rows, start="2024-03-05 01:00"):
    idx = pd.date_range(start, periods=len(rows), freq="15min", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)


def _one(df, action, x=0.05, t=None):
    idx = np.array([0])
    t = np.array([len(df) - 1 if t is None else t])
    out = B.label(df, idx, t, np.array([x]), [action], SPREAD, SLIP)
    ref = B.label_reference(df, idx, t, np.array([x]), [action], SPREAD, SLIP)
    for k in out:
        np.testing.assert_allclose(out[k], ref[k])
    return {k: v[0, 0] for k, v in out.items()}


def test_long_target_fills_at_the_target():
    df = _bars([[100.0, 100.0, 100.0, 100.0], [100.0, 100.10, 99.99, 100.05], [100.05, 100.06, 100.04, 100.05]])
    o = _one(df, B.Action(1, 1.0, 1.0))
    # entry at the ask 100.003, target 100.053, stop 99.953
    assert o["reason"] == B.TARGET and o["exit"] == 1 and not o["tie"]
    assert o["r"] == pytest.approx(1.0)


def test_long_stop_gapped_through_fills_at_the_open_minus_slippage():
    df = _bars([[100.0] * 4, [100.0, 100.01, 99.99, 100.0], [99.90, 99.92, 99.85, 99.9]])
    o = _one(df, B.Action(1, 1.0, 1.0))
    assert o["reason"] == B.STOP and o["exit"] == 2
    assert o["r"] == pytest.approx((99.90 - SLIP - 100.003) / 0.05)


def test_stop_and_target_in_one_bar_is_a_pessimistic_tie():
    df = _bars([[100.0] * 4, [100.0, 100.2, 99.8, 100.0]])
    o = _one(df, B.Action(1, 1.0, 1.0))
    assert o["reason"] == B.STOP and o["tie"]
    assert o["r"] == pytest.approx(-1.0 - SLIP / 0.05)


def test_target_gapped_through_in_a_bar_that_also_reaches_the_stop_is_a_target():
    df = _bars([[100.0] * 4, [100.0, 100.01, 99.99, 100.0], [100.2, 100.2, 99.8, 100.0]])
    o = _one(df, B.Action(1, 1.0, 1.0))
    assert o["reason"] == B.TARGET and not o["tie"]
    assert o["r"] == pytest.approx((100.2 - 100.003) / 0.05)  # limit order gapped: the open


def test_short_pays_the_spread_on_exit_and_stops_on_the_ask():
    # short entry at the bid 100.0; stop 100.05 on the ask = bid + 0.003
    df = _bars([[100.0] * 4, [100.0, 100.048, 99.99, 100.0]])
    assert _one(df, B.Action(-1, 1.0, 1.0))["reason"] == B.STOP
    df = _bars([[100.0] * 4, [100.0, 100.046, 99.99, 100.01]])
    o = _one(df, B.Action(-1, 1.0, 1.0))
    assert o["reason"] == B.TIME and o["exit"] == 1
    assert o["r"] == pytest.approx((100.0 - (100.01 + SPREAD)) / 0.05)


def test_time_barrier_closes_at_the_barrier_bar():
    df = _bars([[100.0] * 4] + [[100.0, 100.02, 99.98, 100.01 + k / 1000] for k in range(6)])
    o = _one(df, B.Action(1, 1.0, 1.0), t=4)
    assert o["reason"] == B.TIME and o["exit"] == 4
    assert o["r"] == pytest.approx((100.013 - 100.003) / 0.05)


def test_vectorised_equals_reference_with_gaps_and_tiny_stops():
    df = synth("2024-01-01", "2024-02-15", seed=5)
    rng = np.random.default_rng(0)
    jump = rng.random(len(df)) < 0.02  # gaps: shift whole bars
    shift = np.cumsum(np.where(jump, rng.normal(0, 0.15, len(df)), 0.0))
    df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].add(shift, axis=0)
    clk = B.clock(df.index, 15)
    x = atr(df, 14).to_numpy()
    idx, t = B.decision_points(clk, ~np.isnan(x), 24, 4, 60)
    acts = B.grid() + [B.Action(1, 0.02, 1.0), B.Action(-1, 0.02, 0.5)]  # stop inside the spread
    a = np.maximum(np.nan_to_num(x), 0.02)[idx]
    out = B.label(df, idx, t, a, acts, SPREAD, SLIP, chunk=777)
    ref = B.label_reference(df, idx, t, a, acts, SPREAD, SLIP)
    for k in out:
        np.testing.assert_allclose(out[k], ref[k], err_msg=k)
    assert (out["reason"] == B.TARGET).any() and (out["reason"] == B.TIME).any() and out["tie"].any()


def test_clock_follows_new_york_daylight_saving():
    idx = pd.date_range("2024-03-07 00:00", "2024-03-12 21:00", freq="15min", tz="UTC", inclusive="left")
    idx = idx[~((idx.day_of_week == 5) | ((idx.day_of_week == 6) & (idx.hour < 21)) | ((idx.day_of_week == 4) & (idx.hour >= 22)))]
    clk = B.clock(idx, 15)
    flat_bars = idx[np.unique(clk["flat_idx"][clk["flat_idx"] >= 0])]
    ny = flat_bars.tz_convert("America/New_York")
    assert set(zip(ny.hour, ny.minute)) == {(16, 30)}  # the last bar ends at 16:45 New York, before and after the switch
    assert set(flat_bars.hour) == {20, 21}  # 21:30 UTC in EST, 20:30 UTC in EDT
    sunday = clk[(idx.day_of_week == 6) & (idx.hour >= 22)]
    assert (sunday["dow"] == 0).all()  # Sunday evening belongs to Monday's trading day
    ny_all = idx.tz_convert("America/New_York")
    last_quarter = (ny_all.hour == 16) & (ny_all.minute == 45)
    assert last_quarter.any() and not clk["before_flat"][last_quarter].any()


def test_decisions_stay_inside_one_trading_day():
    df = synth("2024-01-01", "2024-03-01", seed=2)
    clk = B.clock(df.index, 15)
    x = atr(df, 14).to_numpy()
    idx, t = B.decision_points(clk, ~np.isnan(x), 24, 4, 60)
    day = clk["day"].to_numpy()
    assert (day[idx + 1] == day[t]).all() and (t - idx <= 24).all() and (t - idx >= 4).all()
    assert clk["before_flat"].to_numpy()[t].all()
    assert (clk["mod"].to_numpy()[idx + 1] >= 60).all()
    step = (df.index[idx + 1] - df.index[idx]).total_seconds()
    assert (step == 900).all()


def test_resample_minutes():
    idx = pd.date_range("2024-03-05 10:00", periods=30, freq="1min", tz="UTC").delete([3, 4, 20])
    m1 = pd.DataFrame({"open": np.arange(27.0), "high": np.arange(27.0) + 1, "low": np.arange(27.0) - 1,
                       "close": np.arange(27.0) + 0.5, "volume": 1.0}, index=idx)
    out = B.resample(m1, 15)
    assert list(out.index) == list(pd.DatetimeIndex(["2024-03-05 10:00", "2024-03-05 10:15"], tz="UTC"))
    first = m1[m1.index < "2024-03-05 10:15"]
    assert out.iloc[0].tolist() == [first["open"].iloc[0], first["high"].max(), first["low"].min(), first["close"].iloc[-1], len(first)]


def test_jst_session_keeps_positions_between_09_and_03_jst():
    df = synth("2024-03-04", "2024-03-30", seed=2, minutes=60)
    clk = B.clock(df.index, 60, jst_session=("09:00", "03:00"))
    x = atr(df, 14).to_numpy()
    idx, t = B.decision_points(clk, ~np.isnan(x), 6, 1, 60)
    jst = df.index.tz_convert("Asia/Tokyo")
    start = (jst.hour * 60 + jst.minute).to_numpy()
    held = np.concatenate([np.arange(i + 1, tt + 1) for i, tt in zip(idx, t)])
    in_session = (start[held] >= 9 * 60) | (start[held] + 60 <= 3 * 60)
    assert len(idx) > 100 and in_session.all()
    assert (clk["day"].to_numpy()[idx + 1] == clk["day"].to_numpy()[t]).all()
    last = df.index[np.unique(t)].tz_convert("Asia/Tokyo")
    assert set(last.hour) <= set(range(9, 24)) | {0, 1, 2}  # the last held bar starts by 02:00 JST
    assert (B.clock(df.index, 60)["before_flat"] >= clk["before_flat"]).all()  # the session only removes hours
