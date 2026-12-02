"""fx_replicate_v1: each rule does what the paper says, with no look-ahead."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from fxpaper import carry as CY
from fxpaper import replicate as RP


def _px(n=60, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2020-01-01", periods=n).strftime("%Y-%m-%d")
    px = pd.DataFrame(np.exp(np.cumsum(rng.normal(0, 0.005, (n, len(CY.CCYS))), axis=0)) * 100, index=idx, columns=CY.CCYS)
    px["JPY"] = 1.0
    return px


def test_dollar_carry_sign_follows_average_rate_gap():
    px = _px()
    rates = pd.DataFrame(0.01, index=px.index, columns=CY.CCYS)
    rates.loc[px.index[:30], "USD"] = 0.0  # foreign average above US -> long foreign
    rates.loc[px.index[30:], "USD"] = 0.05  # US above -> short foreign
    mask = CY.signal_days(px.index, "M")
    w = RP.dollar_carry_weights(rates, mask)
    for d, row in w.iterrows():
        sign = 1 if rates.at[d, "USD"] < 0.01 else -1
        assert row["USD"] == -sign
        assert row[RP.FOREIGN].sum() == pytest.approx(sign)
        assert row.sum() == pytest.approx(0.0)


def test_fomc_position_only_on_announcement_day():
    px = _px()
    rates = pd.DataFrame(0.0, index=px.index, columns=CY.CCYS)
    day = px.index[20]
    w = RP.fomc_weights(px.index, [day, "2099-01-01"])
    res = CY.simulate(px, rates, w, px.index[0], cost_bps=0.0, markup=0.0)
    ret = res["ret"]
    spot = px.pct_change().fillna(0.0)
    expected = (spot.loc[day, RP.FOREIGN] / len(RP.FOREIGN)).sum() - spot.loc[day, "USD"]
    assert ret.loc[day] == pytest.approx(expected)
    assert (ret.drop(day) == 0).all()


def test_fomc_costs_charged_on_entry_and_exit():
    px = _px()
    rates = pd.DataFrame(0.0, index=px.index, columns=CY.CCYS)
    day = px.index[20]
    w = RP.fomc_weights(px.index, [day])
    a = CY.simulate(px, rates, w, px.index[0], cost_bps=1.0, markup=0.0)["ret"]
    b = CY.simulate(px, rates, w, px.index[0], cost_bps=0.0, markup=0.0)["ret"]
    diff = (a - b)
    assert diff.loc[day] == pytest.approx(-2e-4)  # sum|dw| = 2 at entry
    assert diff.loc[px.index[21]] == pytest.approx(-2e-4)  # and 2 at exit
    assert diff.drop([day, px.index[21]]).abs().max() == 0


def test_fomc_csv_has_eight_scheduled_meetings_a_year():
    d = RP.fomc_dates()
    years = pd.Series([x[:4] for x in d]).value_counts()
    assert set(years.index) >= {str(y) for y in range(2012, 2027)}
    assert all(years[str(y)] == 8 for y in range(2012, 2027) if y != 2020)
    assert years["2020"] == 7  # March 17-18 cancelled
    assert "2020-03-18" not in d and "2020-03-15" not in d


def test_rank_weights_amp():
    s = pd.Series([0.3, -0.1, 0.0, 0.2, -0.4, 0.1, 0.5, -0.2], index=CY.CCYS)
    w = RP.rank_weights(s)
    assert w[w > 0].sum() == pytest.approx(1.0)
    assert w[w < 0].sum() == pytest.approx(-1.0)
    assert w.idxmax() == s.idxmax() and w.idxmin() == s.idxmin()


def test_value_uses_previous_month_and_5y_average():
    months = pd.period_range("2000-01", "2008-12", freq="M").strftime("%Y-%m")
    reer = pd.DataFrame(100.0, index=months, columns=CY.CCYS)
    reer.loc["2007-11", "EUR"] = 80.0  # cheap last month -> top value at end of 2007-12
    v = RP.value_scores(reer, "2007-12")
    assert v.idxmax() == "EUR" and v["EUR"] == pytest.approx(np.log(100 / 80))
    reer.loc["2007-12", "GBP"] = 50.0  # the signal month itself must not be used
    assert RP.value_scores(reer, "2007-12")["GBP"] == pytest.approx(0.0)
    # average of months 54..66 before the latest observation
    reer2 = pd.DataFrame(100.0, index=months, columns=CY.CCYS)
    latest = pd.Period("2007-11", "M")
    for k in range(54, 67):
        reer2.loc[(latest - k).strftime("%Y-%m"), "CHF"] = 120.0
    reer2.loc[(latest - 53).strftime("%Y-%m"), "CHF"] = 1e6  # just outside the window
    reer2.loc[(latest - 67).strftime("%Y-%m"), "CHF"] = 1e-6
    assert RP.value_scores(reer2, "2007-12")["CHF"] == pytest.approx(np.log(120 / 100))
    assert RP.value_scores(reer2, "2005-01") is None  # not enough history


def test_value_weights_skip_until_history():
    px_idx = pd.bdate_range("1999-01-01", "2001-12-31").strftime("%Y-%m-%d")
    months = pd.period_range("1994-01", "2001-12", freq="M").strftime("%Y-%m")
    reer = pd.DataFrame(np.linspace(90, 110, len(months))[:, None] * np.arange(1, 9), index=months, columns=CY.CCYS)
    w = RP.value_weights(reer, pd.Index(px_idx), CY.signal_days(pd.Index(px_idx), "M"))
    assert w.index[0] >= "1999-07"  # 1994-01 + 66 months of history before the latest obs
    assert np.allclose(w.sum(axis=1), 0.0)


@pytest.mark.parametrize(
    "start,end,expected",
    [
        (date(2025, 5, 1), date(2025, 5, 6), [date(2025, 5, 2)]),  # 5/5 holiday (and 5/3-6) -> 5/2
        (date(2025, 11, 25), date(2025, 11, 30), [date(2025, 11, 25), date(2025, 11, 28)]),  # 30th is Sunday
        (date(2026, 2, 20), date(2026, 2, 28), [date(2026, 2, 20), date(2026, 2, 25), date(2026, 2, 27)]),  # Feb end Sat
        (date(2024, 12, 28), date(2025, 1, 10), [date(2024, 12, 30), date(2025, 1, 10)]),  # 1/5 -> 12/30 (12/31-1/3 closed)
        (date(2026, 9, 18), date(2026, 9, 25), [date(2026, 9, 18), date(2026, 9, 25)]),  # 9/20 Sun -> 9/18
    ],
)
def test_gotobi_dates(start, end, expected):
    pytest.importorskip("holidays")  # not installed by the hourly update workflow
    assert RP.gotobi_dates(start, end) == expected


def _hourly(days, hours_utc):
    idx = []
    for d in days:
        for h in hours_utc:
            idx.append(pd.Timestamp(d, tz="UTC") + pd.Timedelta(hours=h))
    idx = pd.DatetimeIndex(sorted(idx))
    return pd.DataFrame({"open": np.arange(len(idx)) + 100.0, "close": np.arange(len(idx)) + 100.5}, index=idx)


def test_fix_window_entry_04_exit_10_jst():
    # gotobi on Tue 2026-11-10 (JST): entry 04:00 JST = Mon 19:00 UTC, exit bar 00:00 UTC
    h = _hourly(["2026-11-09", "2026-11-10"], range(24))
    out = RP.fix_window(h, [date(2026, 11, 10)])
    assert len(out) == 1
    assert pd.Timestamp(out["entry_time"].iloc[0]) == pd.Timestamp("2026-11-09 19:00", tz="UTC")
    assert out["entry"].iloc[0] == h.at[pd.Timestamp("2026-11-09 19:00", tz="UTC"), "open"]
    assert out["exit"].iloc[0] == h.at[pd.Timestamp("2026-11-10 00:00", tz="UTC"), "close"]


def test_fix_window_monday_enters_at_market_open_and_skips_missing_exit():
    # Monday 2026-11-09 JST: Sunday bars only from 22:00 UTC
    h = _hourly(["2026-11-08"], [22, 23])
    h = pd.concat([h, _hourly(["2026-11-09"], range(0, 24))])
    out = RP.fix_window(h, [date(2026, 11, 9)])
    assert pd.Timestamp(out["entry_time"].iloc[0]) == pd.Timestamp("2026-11-08 22:00", tz="UTC")
    no_exit = h.drop(pd.Timestamp("2026-11-09 00:00", tz="UTC"))
    assert RP.fix_window(no_exit, [date(2026, 11, 9)]).empty


def test_holm():
    adj = RP.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": None})
    assert adj["a"] == pytest.approx(0.04)  # 4 tests
    assert adj["c"] == pytest.approx(0.09)
    assert adj["b"] == pytest.approx(0.09)  # monotone: max(0.09, 2*0.04)
    assert adj["d"] is None


def test_t_stat():
    t, p = RP.t_stat([1.0, 2.0, 3.0, 4.0])
    assert t == pytest.approx(2.5 / (np.std([1, 2, 3, 4], ddof=1) / 2))
    assert 0 < p < 0.01
    assert RP.t_stat([1.0, 1.0, 1.0]) == (None, None)
