"""USD fix reversal legs (fxpaper/fixrev.py) and the evidence meter (fxpaper/evidence.py)."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from fxpaper import evidence as EV
from fxpaper import fixrev as F


def utc(s):
    return pd.Timestamp(s, tz="UTC")


@pytest.mark.parametrize("day, expect", [
    (date(2026, 1, 14), ["00:00", "01:00", "01:00", "07:00", "07:00", "13:00", "16:00", "18:00"]),  # winter
    (date(2026, 7, 15), ["00:00", "01:00", "01:00", "06:00", "06:00", "12:00", "15:00", "18:00"]),  # summer
    (date(2026, 3, 11), ["00:00", "01:00", "01:00", "06:00", "06:00", "13:00", "16:00", "18:00"]),  # US summer, EU winter
    (date(2026, 10, 28), ["00:00", "01:00", "01:00", "06:00", "06:00", "13:00", "16:00", "18:00"]),
])
def test_boundaries_in_utc(day, expect):
    got = []
    for leg in F.LEGS:
        t0, t1 = F.boundary(day, leg.start), F.boundary(day, leg.end)
        assert t0 < t1 and t0.date() == t1.date() == day  # one UTC date per cycle
        got += [t0.strftime("%H:%M"), t1.strftime("%H:%M")]
    assert got == expect


def _flat(pairs=("USDJPY", "EURUSD"), day="2026-01-14"):
    idx = pd.date_range(f"{day} 00:00", f"{day} 23:00", freq="h", tz="UTC")
    base = {"USDJPY": 150.0, "EURUSD": 1.10, "GBPUSD": 1.30, "AUDUSD": 0.70}
    return {p: pd.DataFrame({"open": base[p]}, index=idx) for p in pairs}


def test_signs_and_costs():
    pytest.importorskip("holidays")  # research dependency (not in the dashboard build)
    h = _flat()
    # USD up during leg A (00:00 -> 01:00 UTC): USD/JPY rises, EUR/USD falls
    h["USDJPY"].loc[utc("2026-01-14 01:00"):, "open"] = 150.15  # +10 bp
    h["EURUSD"].loc[utc("2026-01-14 01:00"):, "open"] = 1.10 * np.exp(-0.001)  # USD +10 bp
    legs = F.leg_table(h, [date(2026, 1, 14)], {"A": ["USDJPY", "EURUSD"], "B": ["USDJPY", "EURUSD"]},
                       {"USDJPY": 0.3, "EURUSD": 0.4})
    a, b = legs.set_index("leg").loc["A"], legs.set_index("leg").loc["B"]
    assert a["gross_bp"] == pytest.approx(np.mean([np.log(150.15 / 150) * 1e4, 10.0]), abs=1e-6)  # long USD gains
    assert b["gross_bp"] == pytest.approx(0.0, abs=1e-9)  # flat after
    cost = np.mean([0.3 * 0.01 / 150 * 1e4, 0.4 * 0.0001 / 1.10 * 1e4])
    assert a["cost_bp"] == pytest.approx(cost) and a["net_bp"] == pytest.approx(a["gross_bp"] - cost)
    assert F.daily(legs).loc["2026-01-14"] == pytest.approx(a["net_bp"] + b["net_bp"])


def test_short_usd_leg_gains_when_usd_falls():
    pytest.importorskip("holidays")
    h = _flat(("EURUSD",))
    h["EURUSD"].loc[utc("2026-01-14 07:00"):, "open"] = 1.10 * np.exp(0.002)  # USD -20 bp from 01:00 to 07:00
    legs = F.leg_table(h, [date(2026, 1, 14)], {"B": ["EURUSD"]}, {"EURUSD": 0.0})
    assert legs["gross_bp"].iloc[0] == pytest.approx(20.0)


def test_holidays_and_missing_bars_skip_legs():
    pytest.importorskip("holidays")
    design = {"A": ["EURUSD"], "B": ["EURUSD"], "C": ["EURUSD"], "D": ["EURUSD"]}
    sp = {"EURUSD": 0.4}
    jp = F.leg_table(_flat(("EURUSD",), "2026-11-03"), [date(2026, 11, 3)], design, sp)  # Japanese holiday
    assert sorted(jp["leg"]) == ["C", "D"]
    ecb = F.leg_table(_flat(("EURUSD",), "2024-05-01"), [date(2024, 5, 1)], design, sp)  # TARGET holiday
    assert sorted(ecb["leg"]) == ["A", "B", "D"]
    xmas = F.leg_table(_flat(("EURUSD",), "2025-12-25"), [date(2025, 12, 25)], design, sp)
    assert "D" not in set(xmas["leg"]) and "C" not in set(xmas["leg"])
    h = _flat(("EURUSD", "USDJPY"))
    h["USDJPY"] = h["USDJPY"].drop(utc("2026-01-14 07:00"))
    gap = F.leg_table(h, [date(2026, 1, 14)], {"B": ["EURUSD", "USDJPY"], "C": ["EURUSD"]}, {"EURUSD": 0.4, "USDJPY": 0.3})
    assert list(gap["leg"]) == ["C"]  # B lacks a USD/JPY boundary bar: the whole basket leg is skipped


def test_cycles_are_weekdays():
    c = F.cycles(date(2026, 12, 4), date(2026, 12, 8))
    assert c == [date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8)]


# ---------------------------------------------------------------- evidence meter


def test_meter_controls_false_alarms_under_no_edge():
    rng = np.random.default_rng(0)
    hits = 0
    for _ in range(400):
        x = rng.standard_t(4, 750) / np.sqrt(2)  # fat tails, mean 0, sd 1
        hits += EV.first_pass(EV.eprocess(x, unit=1.0)) is not None
    assert hits / 400 <= 0.05


def test_meter_finds_a_real_edge():
    rng = np.random.default_rng(1)
    x = rng.normal(0.15, 1.0, 1500)
    e = EV.eprocess(x, unit=1.0)
    assert EV.first_pass(e) is not None and e[-1] > EV.PASS


def test_meter_cannot_go_negative_and_caps_losses():
    e = EV.eprocess([-100.0, 1.0], unit=1.0)  # a loss far beyond the cap
    assert (e >= 0).all()
    assert EV.eprocess([-5.0], 1.0)[0] == pytest.approx(EV.eprocess([-100.0], 1.0)[0])
    with pytest.raises(ValueError):
        EV.eprocess([0.1], 1.0, lambdas=(0.5,))
    assert EV.eprocess([], 1.0).shape == (0,)
