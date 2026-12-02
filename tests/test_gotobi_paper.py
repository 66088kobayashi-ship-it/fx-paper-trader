"""gotobi_short_v1 forward record: append-only, registered timing, no early records."""
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("holidays")  # not installed by the hourly update workflow

import paper_gotobi as G  # noqa: E402
from fxpaper.validate import DataError  # noqa: E402

JST = ZoneInfo("Asia/Tokyo")


def bars(days_utc, price=150.0):
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz="UTC") + pd.Timedelta(hours=h) for d in days_utc for h in range(24)])
    return pd.DataFrame({"open": np.full(len(idx), price), "close": np.full(len(idx), price)}, index=idx)


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=JST)


def set_trade(h, day_jst, entry, exit_):
    """entry = open of the 04:00 JST bar (19:00 UTC the day before), exit = close of the 09:00 JST bar."""
    d = pd.Timestamp(day_jst, tz="UTC")
    h.loc[d - pd.Timedelta(hours=5), "open"] = entry
    h.loc[d, "close"] = exit_


def test_nothing_before_start():
    st = G.new_state()
    h = bars(["2026-12-01", "2026-12-02", "2026-12-03"])
    assert G.process(st, h, at("2026-12-03T23:00")) == []
    assert st["days"] == [] and st["last_day"] is None


def test_records_after_1030_jst_with_short_pnl():
    st = G.new_state()
    h = bars(["2026-12-03", "2026-12-04"])
    set_trade(h, "2026-12-04", 150.000, 149.900)  # USD/JPY fell 10 pips: short wins
    assert G.process(st, h, at("2026-12-04T10:29")) == []
    new = G.process(st, h, at("2026-12-04T10:31"))
    assert len(new) == 1
    x = new[0]
    assert x["day"] == "2026-12-04" and x["gotobi"] is True  # 12/5 is Saturday
    assert pd.Timestamp(x["entry_time"]) == pd.Timestamp("2026-12-03 19:00", tz="UTC")
    assert x["gross_pips"] == pytest.approx(10.0)
    assert x["pips"] == pytest.approx(9.7)  # 0.3 spread


def test_append_only_and_in_order():
    st = G.new_state()
    h = bars(["2026-12-03", "2026-12-04"])
    set_trade(h, "2026-12-04", 150.0, 149.9)
    G.process(st, h, at("2026-12-04T11:00"))
    before = json.dumps(st, sort_keys=True)
    h2 = h * 1.01  # data revised later
    assert G.process(st, h2, at("2026-12-04T12:00")) == []
    assert json.dumps(st, sort_keys=True) == before


def test_waits_for_missing_data_then_marks_missing():
    st = G.new_state()
    h = bars(["2026-12-03", "2026-12-04"])
    G.process(st, h, at("2026-12-04T11:00"))
    # Monday 12/7 bars are missing; 12/8-12/10 exist
    h = pd.concat([h, bars(["2026-12-08", "2026-12-09", "2026-12-10"])])
    assert G.process(st, h, at("2026-12-08T11:00")) == []  # waits (12/7 not yet 3 days old)
    assert st["last_day"] == "2026-12-04"
    new = G.process(st, h, at("2026-12-10T11:00"))
    assert [x["day"] for x in new] == ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
    assert new[0].get("missing") is True
    assert [x["gotobi"] for x in new] == [False, False, False, True]


def test_rules_change_is_refused():
    st = G.new_state()
    st["fingerprint"] = "changed"
    with pytest.raises(RuntimeError):
        G.process(st, bars(["2026-12-03", "2026-12-04"]), at("2026-12-04T11:00"))


def test_bad_tick_raises_before_recording():
    st = G.new_state()
    h = bars(["2026-12-03", "2026-12-04"])
    set_trade(h, "2026-12-04", 150.0, 15.0)
    with pytest.raises(DataError):
        G.process(st, h, at("2026-12-04T11:00"))


def test_public_summary_separates_gotobi_and_other_days():
    st = G.new_state()
    h = bars(["2026-12-03", "2026-12-04", "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"])
    set_trade(h, "2026-12-04", 150.0, 149.8)
    set_trade(h, "2026-12-10", 150.0, 150.1)
    set_trade(h, "2026-12-08", 150.0, 149.0)  # non-gotobi day: reference only
    G.process(st, h, at("2026-12-10T11:00"))
    pub = G.public(st, at("2026-12-10T11:00"))
    assert pub["gotobi"]["n"] == 2
    assert pub["gotobi"]["total_pips"] == pytest.approx(19.7 + (-10.3))
    assert pub["gotobi"]["yen_per_10k"] == round((19.7 - 10.3) * 100)
    assert pub["other_days"]["n"] == 3
    assert pub["next_gotobi"] == "2026-12-15"
    assert [x["time"] for x in pub["cum_pips"]] == ["2026-12-04", "2026-12-10"]


def test_main_writes_only_when_something_changed(tmp_path, monkeypatch):
    h = bars(["2026-12-03", "2026-12-04"])
    set_trade(h, "2026-12-04", 150.0, 149.9)
    csv = tmp_path / "h.csv"
    h.to_csv(csv)
    state, pub = tmp_path / "s.json", tmp_path / "p.json"
    args = ["paper_gotobi.py", "--hourly-csv", str(csv), "--state", str(state), "--public", str(pub)]
    monkeypatch.setattr(sys, "argv", args + ["--now", "2026-12-02T09:00:00Z"])
    G.main()  # before the start: creates empty files once
    assert json.loads(state.read_text())["days"] == []
    first = state.read_text()
    monkeypatch.setattr(sys, "argv", args + ["--now", "2026-12-03T09:00:00Z"])
    G.main()
    assert state.read_text() == first  # nothing new -> untouched
    monkeypatch.setattr(sys, "argv", args + ["--now", "2026-12-04T02:00:00Z"])  # 11:00 JST
    G.main()
    s = json.loads(state.read_text())
    assert [x["day"] for x in s["days"]] == ["2026-12-04"]
    assert json.loads(pub.read_text())["gotobi"]["n"] == 1
