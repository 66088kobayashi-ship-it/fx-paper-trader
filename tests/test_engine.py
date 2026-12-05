import json
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from fxpaper import data as D
from fxpaper.strategy import Params, new_state, prepare, process_bar, run, bars_from


def synthetic(n=2500, seed=1):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2010-01-01", periods=n).strftime("%Y-%m-%d")
    drift = np.repeat(rng.normal(0, 0.0008, n // 100 + 1), 100)[:n]
    close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.005, n)))
    open_ = np.concatenate([[close[0]], close[:-1]]) * np.exp(rng.normal(0, 0.001, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.003, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.003, n)))
    carry = np.clip(0.02 + np.cumsum(rng.normal(0, 0.0005, n)), -0.01, 0.06)
    return pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close, "carry": carry})


@pytest.fixture(params=[20, 0], ids=["breakout20", "trend_only"])
def params(request):
    return Params(breakout_lookback=request.param)


def test_trades_happen(params):
    s = run(prepare(synthetic(), params), params)
    assert len(s["trades"]) > 10
    assert {t["dir"] for t in s["trades"]} == {"long", "short"}


def test_incremental_equals_batch(params):
    """Paper mode (state saved/loaded between runs) must equal one continuous run."""
    df = prepare(synthetic(), params)
    batch = run(df, params)

    s = new_state(params, start=df["date"].iloc[0])
    for chunk in np.array_split(np.arange(len(df)), 37):
        run(df.iloc[chunk], params, s)
        s = json.loads(json.dumps(s))  # persist round-trip
    assert json.dumps(s, sort_keys=True) == json.dumps(json.loads(json.dumps(batch)), sort_keys=True)


def test_no_lookahead(params):
    """Results up to bar k must not change when future bars are appended."""
    raw = synthetic()
    full = run(prepare(raw, params), params)
    for k in (600, 1300, 2100):
        part = run(prepare(raw.iloc[:k], params), params)
        assert part["equity"] == full["equity"][:k]
        closed = [t for t in full["trades"] if t["exit_date"] <= raw["date"].iloc[k - 1]]
        assert part["trades"] == closed


def test_trailing_stop_only_tightens(params):
    s = new_state(params)
    prev = {}
    for b in bars_from(prepare(synthetic(), params)):
        process_bar(s, b, params)
        pos = s["position"]
        if pos:
            if pos["id"] in prev:
                if pos["dir"] == 1:
                    assert pos["stop"] >= prev[pos["id"]] - 1e-12
                else:
                    assert pos["stop"] <= prev[pos["id"]] + 1e-12
            prev[pos["id"]] = pos["stop"]


def test_risk_sizing_and_leverage_cap(params):
    s = run(prepare(synthetic(), params), params)
    for t in s["trades"]:
        assert t["units"] % params.lot_size == 0
        assert t["units"] * t["entry_price"] <= params.max_leverage * 3 * params.initial_capital
    # the stop only tightens, so without big gaps a stop-out never loses much more than 1R
    stops = [t for t in s["trades"] if t["reason"] == "stop"]
    assert stops and all(t["r"] > -1.2 for t in stops)


def test_spread_cost_is_charged():
    p = Params(spread_pips=1.0, stop_slippage_pips=0.0)
    s = new_state(p)
    s["position"] = {"id": 1, "dir": 1, "units": 10000, "signal_date": "x", "entry_date": "2020-01-01",
                     "entry_price": 100.005, "init_stop": 90, "stop": 90, "extreme": 100, "risk_jpy": 1e5, "bars": 0}
    s["pending"] = {"type": "exit", "reason": "trend", "signal_date": "x"}
    process_bar(s, {"date": "2020-01-02", "open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0,
                    "sma": math.nan, "atr": math.nan, "hh": math.nan, "ll": math.nan}, p)
    assert s["trades"][0]["pnl"] == pytest.approx(-10000 * 0.01)  # 1 pip round trip


def test_gap_through_stop_fills_at_open():
    p = Params(spread_pips=0.0, stop_slippage_pips=0.0)
    s = new_state(p)
    s["position"] = {"id": 1, "dir": 1, "units": 1000, "signal_date": "x", "entry_date": "2020-01-01",
                     "entry_price": 100.0, "init_stop": 99.0, "stop": 99.0, "extreme": 100, "risk_jpy": 1000, "bars": 1}
    process_bar(s, {"date": "2020-01-02", "open": 98.0, "high": 98.5, "low": 97.5, "close": 98.2,
                    "sma": math.nan, "atr": math.nan, "hh": math.nan, "ll": math.nan}, p)
    assert s["trades"][0]["exit_price"] == 98.0 and s["trades"][0]["reason"] == "stop"


def test_rejects_out_of_order_bar():
    p = Params()
    s = new_state(p)
    b = {"date": "2020-01-02", "open": 1, "high": 1, "low": 1, "close": 1, "sma": math.nan, "atr": math.nan, "hh": math.nan, "ll": math.nan}
    process_bar(s, b, p)
    with pytest.raises(ValueError):
        process_bar(s, b, p)


def test_split_complete_uses_exchange_date():
    df = pd.DataFrame({"date": ["2026-12-01", "2026-12-02"], "open": [1, 1], "high": [1, 1], "low": [1, 1], "close": [1, 1]})
    # 23:30 UTC on Dec 1 = 23:30 London (winter): Dec 1 bar still forming
    c, f = D.split_complete(df, "Europe/London", datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc))
    assert list(c["date"]) == [] and f["date"] == "2026-12-01"
    c, f = D.split_complete(df, "Europe/London", datetime(2026, 12, 2, 0, 30, tzinfo=timezone.utc))
    assert list(c["date"]) == ["2026-12-01"] and f["date"] == "2026-12-02"


def test_params_reject_unknown_keys():
    with pytest.raises(ValueError):
        Params.from_config({"strategy": {"sma_perod": 100}})


def _hold(direction, carry, days_gap=1, markup=0.005):
    p = Params(spread_pips=0.0, stop_slippage_pips=0.0, swap_markup=markup)
    s = new_state(p)
    nan = math.nan
    s["position"] = {"id": 1, "dir": direction, "units": 10000, "signal_date": "x", "entry_date": "2026-01-01",
                     "entry_price": 150.0, "init_stop": 150 - direction * 10, "stop": 150 - direction * 10,
                     "extreme": 150.0, "risk_jpy": 1e5, "bars": 1, "swap": 0.0}
    s["last_bar"], s["last_close"], s["last_carry"] = "2026-01-02", 150.0, carry
    nxt = (pd.Timestamp("2026-01-02") + pd.Timedelta(days=days_gap)).strftime("%Y-%m-%d")
    process_bar(s, {"date": nxt, "open": 150, "high": 150, "low": 150, "close": 150,
                    "sma": nan, "atr": nan, "hh": nan, "ll": nan, "carry": carry}, p)
    return s


def test_swap_long_earns_short_pays():
    long_ = _hold(1, 0.04)
    assert long_["position"]["swap"] == pytest.approx(10000 * 150 * 0.035 / 365)
    short = _hold(-1, 0.04)
    assert short["position"]["swap"] == pytest.approx(-10000 * 150 * 0.045 / 365)
    assert long_["cash"] - 1_000_000 == pytest.approx(long_["position"]["swap"])


def test_swap_weekend_accrues_three_days():
    fri_to_mon = _hold(1, 0.04, days_gap=3)
    one = _hold(1, 0.04, days_gap=1)
    assert fri_to_mon["position"]["swap"] == pytest.approx(3 * one["position"]["swap"])


def test_swap_included_in_trade_pnl():
    p = Params()
    s = run(prepare(synthetic(), p), p)
    assert any(abs(t["swap"]) > 0 for t in s["trades"])
    q = Params(swap=False)
    s2 = run(prepare(synthetic(), q), q)
    assert all(t["swap"] == 0 for t in s2["trades"])
    # equity reconciles: cash == initial + sum of closed trade pnl (+ open position swap)
    open_swap = s["position"]["swap"] if s["position"] else 0.0
    assert s["cash"] == pytest.approx(p.initial_capital + sum(t["pnl"] for t in s["trades"]) + open_swap)


def test_quote_currency_conversion():
    """EUR/USD-style pair: P&L and risk are converted to JPY via qjpy."""
    p = Params(pip=0.0001, spread_pips=0.0, stop_slippage_pips=0.0, swap=False)
    s = new_state(p)
    nan = math.nan
    # queue a long entry with ATR 0.01 -> stop distance 0.03 USD
    s["pending"] = {"type": "entry", "dir": 1, "atr": 0.01, "signal_date": "2026-01-01"}
    bar = {"date": "2026-01-02", "open": 1.10, "high": 1.10, "low": 1.10, "close": 1.10,
           "sma": nan, "atr": nan, "hh": nan, "ll": nan, "qjpy": 150.0}
    process_bar(s, bar, p)
    pos = s["position"]
    # risk 1% of 1,000,000 JPY = 10,000 JPY; per unit risk = 0.03 USD * 150 = 4.5 JPY
    assert pos["units"] == 2000
    assert pos["risk_jpy"] == pytest.approx(2000 * 0.03 * 150)
    s["pending"] = {"type": "exit", "reason": "trend", "signal_date": "2026-01-02"}
    process_bar(s, {**bar, "date": "2026-01-05", "open": 1.11, "high": 1.11, "low": 1.11, "close": 1.11, "qjpy": 160.0}, p)
    assert s["trades"][0]["pnl"] == pytest.approx(2000 * 0.01 * 160)


def test_qjpy_default_keeps_usdjpy_identical():
    p = Params()
    df = prepare(synthetic(), p)
    a = run(df, p)
    b = run(df.assign(qjpy=1.0), p)
    assert a["trades"] == b["trades"] and a["equity"] == b["equity"]


# ---------------------------------------------------------------- carry
from fxpaper import carry as CY


def _flat_market(n=400):
    idx = pd.bdate_range("2020-01-01", periods=n).strftime("%Y-%m-%d")
    px = pd.DataFrame({c: 100.0 for c in CY.CCYS}, index=idx)
    px["JPY"] = 1.0
    rates = pd.DataFrame({c: 0.01 for c in CY.CCYS}, index=idx)
    rates["AUD"], rates["JPY"] = 0.05, 0.0
    return px, rates


def test_carry_earns_rate_differential_on_flat_prices():
    px, rates = _flat_market()
    res = CY.run_carry(px, rates, px.index[0], k=1, freq="M", mode="neutral", cost_bps=0.0, markup=0.0)
    w = res["weights"].iloc[-1]
    assert w["AUD"] == 1.0 and w["JPY"] == -1.0  # long highest, short lowest
    # long AUD vs JPY earns 5%/yr on calendar days, no spot P&L
    r = res["ret"].iloc[-1]
    days = (pd.Timestamp(px.index[-1]) - pd.Timestamp(px.index[-2])).days
    assert r == pytest.approx(0.05 * days / 365)


def test_carry_markup_and_costs_reduce_returns():
    px, rates = _flat_market()
    a = CY.run_carry(px, rates, px.index[0], k=2, cost_bps=0.0, markup=0.0)
    b = CY.run_carry(px, rates, px.index[0], k=2, cost_bps=5.0, markup=0.005)
    assert b["equity"].iloc[-1] < a["equity"].iloc[-1]


def test_carry_no_lookahead():
    px, rates = _flat_market()
    rng = np.random.default_rng(0)
    px = px * np.exp(np.cumsum(rng.normal(0, 0.005, px.shape), axis=0))
    px["JPY"] = 1.0
    base = CY.run_carry(px, rates, px.index[0], k=2, freq="W", mom=63)
    cut = 250
    rates2, px2 = rates.copy(), px.copy()
    rates2.iloc[cut:] = rng.uniform(-0.01, 0.08, rates2.iloc[cut:].shape)
    px2.iloc[cut:, :-1] *= 1.3
    alt = CY.run_carry(px2, rates2, px.index[0], k=2, freq="W", mom=63)
    # returns up to and including day `cut` (weights decided before it) are unchanged
    assert np.allclose(base["ret"].iloc[: cut], alt["ret"].iloc[: cut])


def test_signal_days_last_of_period():
    idx = pd.Index(["2026-01-29", "2026-01-30", "2026-02-02", "2026-02-27", "2026-03-02"])
    assert list(CY.signal_days(idx, "M")) == [False, True, False, True, True]


# ---------------------------------------------------------------- etf tsmom
from fxpaper import tsmom as TS


def _etf_panel():
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2005-01-01", periods=1400).strftime("%Y-%m-%d")
    cols = {s: 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, len(idx)))) for s in ["SPY", "TLT", "GLD", "UUP"]}
    px = pd.DataFrame(cols, index=idx)
    px.loc[px.index < "2006-01-01", "UUP"] = np.nan  # late listing
    rf = TS.daily_rf(pd.Series(0.02, index=idx), px.index)
    return px, rf


def test_tsmom_caps_and_long_only():
    px, rf = _etf_panel()
    a = TS.weights_path(px, rf, "A")
    b = TS.weights_path(px, rf, "B")
    assert (a.abs().sum(axis=1) <= 2.0 + 1e-9).all()
    assert (b >= 0).all().all() and (b.sum(axis=1) <= 1.0 + 1e-9).all()
    # UUP is not traded before it has MIN_HIST days of history
    first_ok = px["UUP"].first_valid_index()
    early = a[a.index < first_ok]
    assert (early["UUP"] == 0).all()


def test_tsmom_no_lookahead():
    px, rf = _etf_panel()
    base = TS.weights_path(px, rf, "A")
    px2 = px.copy()
    px2.iloc[1000:] *= np.linspace(1, 3, len(px2) - 1000)[:, None]
    alt = TS.weights_path(px2, rf, "A")
    d = px.index[999]
    pd.testing.assert_frame_equal(base[base.index <= d], alt[alt.index <= d])


def test_tsmom_return_identity():
    """With zero weights the strategy earns exactly the risk-free rate."""
    px, rf = _etf_panel()
    zero = TS.weights_path(px, rf, "A") * 0
    sim = TS.simulate(px, rf, zero, px.index[400], px.index[-1])
    assert np.allclose(sim["ret"].to_numpy(), sim["rf"].to_numpy())


# ---------------------------------------------------------------- v2-past data
from fxpaper import pastdata as PD


def test_synth_bond_constant_yield_earns_coupon():
    idx = pd.bdate_range("2000-01-03", periods=10).strftime("%Y-%m-%d")
    y = pd.Series(5.0, index=idx)
    days = pd.Series(pd.to_datetime(idx), index=idx).diff().dt.days.fillna(1)
    r = PD.synth_bond(y, 10, days)
    assert np.allclose(r.iloc[1:], 0.05 * days.iloc[1:] / 365)


def test_synth_bond_rate_rise_loses_about_duration():
    idx = ["2000-01-03", "2000-01-04"]
    y = pd.Series([5.0, 6.0], index=idx)
    r = PD.synth_bond(y, 10, pd.Series([1, 1], index=idx)).iloc[1]
    assert -0.08 < r < -0.06  # 10y par bond: modified duration ~7.8 -> about -7%


# ---------------------------------------------------------------- data guards
from fxpaper import validate as V


def _bars(closes):
    d = pd.bdate_range("2026-01-05", periods=len(closes)).strftime("%Y-%m-%d")
    c = np.array(closes, dtype=float)
    return pd.DataFrame({"date": d, "open": c, "high": c * 1.001, "low": c * 0.999, "close": c})


def test_guard_passes_normal_data():
    assert V.check_ohlc(_bars([150, 150.5, 149.8, 150.2, 151, 150.7]), "USDJPY", price_range=(50, 400), hard_ret=0.12, warn_ret=0.04) == []


def test_guard_blocks_bad_tick_and_unit_change():
    with pytest.raises(V.DataError):
        V.check_ohlc(_bars([150, 150.5, 1.505, 150.2]), "USDJPY", price_range=(50, 400), hard_ret=0.12, warn_ret=0.04)
    with pytest.raises(V.DataError):
        V.check_ohlc(_bars([1.50, 1.51, 1.50]), "USDJPY", price_range=(50, 400), hard_ret=0.12, warn_ret=0.04)


def test_guard_warns_on_large_but_plausible_move():
    w = V.check_ohlc(_bars([150, 150, 143]), "USDJPY", price_range=(50, 400), hard_ret=0.12, warn_ret=0.04)
    assert w and "large move" in w[0]


def test_panel_guard_only_checks_new_rows():
    idx = pd.bdate_range("2026-01-05", periods=6).strftime("%Y-%m-%d")
    px = pd.DataFrame({"SPY": [100, 50, 100, 101, 102, 103], "TLT": [90, 90, 90, 91, 90, 90]}, index=idx)
    assert V.check_panel(px, "ETF", since=idx[2], hard_ret=0.40, warn_ret=0.15) == []
    with pytest.raises(V.DataError):
        V.check_panel(px, "ETF", since=idx[0], hard_ret=0.40, warn_ret=0.15)


def test_rate_guard():
    V.check_rate(0.042, "irx")
    with pytest.raises(V.DataError):
        V.check_rate(4.2, "irx")  # percent instead of decimal


# ---------------------------------------------------------------- health check
import importlib.util as _ilu
from datetime import datetime as _dt, timezone as _tz
from pathlib import Path as _P

_spec = _ilu.spec_from_file_location("health", _P(__file__).resolve().parent.parent / "scripts" / "health.py")
health = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(health)


def _fake_api(ages_h: dict, dash_age_h: float, now):
    def api(url, token=None):
        if "github.io" in url:
            return {"generated_at": (now - pd.Timedelta(hours=dash_age_h)).isoformat()}
        wf = url.split("/workflows/")[1].split("/")[0]
        ts = (now - pd.Timedelta(hours=ages_h[wf])).isoformat()
        return {"workflow_runs": [{"updated_at": ts, "created_at": ts}]}
    return api


def test_health_ok_and_stale(tmp_path):
    now = _dt(2026, 12, 10, 3, 0, tzinfo=_tz.utc)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "paper_state.json").write_text(json.dumps({"last_bar": "2026-12-09"}))
    (tmp_path / "state" / "etf_paper.json").write_text(json.dumps({"last_date": "2026-12-08"}))
    (tmp_path / "state" / "gotobi_paper.json").write_text(json.dumps({"last_day": "2026-12-09"}))
    (tmp_path / "state" / "econmom_paper.json").write_text(json.dumps({"last_date": "2026-12-09", "pending": None}))
    good = {"update.yml": 1, "etf-paper.yml": 20, "research.yml": 50, "gotobi-paper.yml": 20, "econmom-paper.yml": 20, "tick.yml": 0.5}
    hard, soft = health.run_checks(now, "o/r", None, api=_fake_api(good, 0.5, now), probe=lambda u: (True, ""), root=tmp_path)
    assert hard == [] and soft == []
    bad = {**good, "update.yml": 7}
    hard, soft = health.run_checks(now, "o/r", None, api=_fake_api(bad, 6, now), probe=lambda u: (False, "403"), root=tmp_path)
    assert len(hard) == 2 and soft == []  # stale workflow + stale dashboard
    (tmp_path / "state" / "econmom_paper.json").write_text(json.dumps(
        {"last_date": "2026-12-09", "pending": {"month": "2026-11", "since": "2026-12-03T02:00:00+00:00", "error": "HTTPError"}}))
    hard, soft = health.run_checks(now, "o/r", None, api=_fake_api(good, 0.5, now), probe=lambda u: (True, ""), root=tmp_path)
    assert len(hard) == 1 and "判定" in hard[0]


# ---------------------------------------------------------------- M2 trading (fake broker)
import trade_etf as TE
from fxpaper.broker import Alpaca


class FakeBroker:
    """Fills every open order at the reference price on the next run (next open)."""

    def __init__(self, equity=100_000.0, prices=None):
        self.cash, self.pos, self.open, self.done = equity, {}, [], {}
        self.prices = prices or {}
        self.n = 0

    def _equity(self):
        return self.cash + sum(q * self.prices[s] for s, q in self.pos.items())

    def next_open(self):
        for o in self.open:
            q = o["qty"] if o["side"] == "buy" else -o["qty"]
            self.pos[o["symbol"]] = self.pos.get(o["symbol"], 0) + q
            self.cash -= q * self.prices[o["symbol"]]
            self.done[o["id"]] = {**o, "status": "filled", "filled_avg_price": str(self.prices[o["symbol"]] * 1.0005), "filled_qty": str(o["qty"])}
        self.open = []
        self.pos = {k: v for k, v in self.pos.items() if v != 0}

    def account(self):
        e = self._equity()
        return {"equity": str(e), "cash": str(self.cash), "long_market_value": "0", "short_market_value": "0"}

    def clock(self):
        return {"timestamp": "2026-12-03T17:41:00-05:00", "is_open": False}

    def positions(self):
        return {s: {"qty": float(q), "mv": q * self.prices[s]} for s, q in self.pos.items()}

    def open_orders(self):
        return list(self.open)

    def order(self, oid):
        return self.done.get(oid) or next(o for o in self.open if o["id"] == oid)

    def submit(self, symbol, qty, side, client_order_id):
        self.n += 1
        o = {"id": f"o{self.n}", "symbol": symbol, "qty": qty, "side": side, "status": "accepted", "submitted_at": "t"}
        self.open.append(o)
        return o

    def last_prices(self, symbols):
        return {s: self.prices[s] for s in symbols if s in self.prices}

    unshortable = set()

    def asset(self, symbol):
        return {"symbol": symbol, "shortable": symbol not in self.unshortable}


def _etf_state(tmp_path, weights, date="2026-11-30"):
    p = tmp_path / "etf.json"
    p.write_text(json.dumps({"a_share": 0.2, "signals": [{"date": date, "weights": weights}], "nav": []}))
    return p


def test_alpaca_client_refuses_live_endpoint():
    with pytest.raises(ValueError):
        Alpaca("k", "s", base="https://api.alpaca.markets")


def test_trade_reaches_targets_and_is_idempotent(tmp_path):
    prices = {"SPY": 600.0, "IEF": 95.0, "TLT": 90.0, "GLD": 300.0}
    b = FakeBroker(prices=prices)
    etf = _etf_state(tmp_path, {"TLT": -0.1, "GLD": 0.2})
    kw = dict(dry_run=False, now=_dt(2026, 12, 3, 22, 41, tzinfo=_tz.utc), state_path=tmp_path / "s.json",
              public_path=tmp_path / "p.json", etf_path=etf, kill_path=tmp_path / "KILL")
    r1 = TE.run(b, **kw)
    tg = r1["state"]["targets"]
    assert tg["SPY"] > 0 and tg["TLT"] < 0 and tg["IEF"] > 0
    assert abs(tg["SPY"] * 600 / 100_000 - 0.48 * 0.98) < 0.01
    assert {o["symbol"] for o in r1["orders"]} == set(tg)
    r2 = TE.run(b, **kw)                       # orders still open -> nothing new
    assert r2["orders"] == []
    b.next_open()
    r3 = TE.run(b, **kw)                       # filled -> targets met -> nothing
    assert r3["orders"] == []
    st = json.loads((tmp_path / "s.json").read_text())
    for o in st["orders"]:
        assert o["status"] == "filled"
        assert o["slippage_bps"] == pytest.approx(5.0 if o["side"] == "buy" else -5.0, abs=0.01)
    pub = json.loads((tmp_path / "p.json").read_text())
    assert pub["status"] == "active" and pub["slippage"]["n_filled"] == len(tg)


def test_trade_flip_is_two_step_and_kill_switch(tmp_path):
    prices = {"SPY": 600.0, "IEF": 95.0, "TLT": 90.0}
    b = FakeBroker(prices=prices)
    b.pos = {"TLT": 50}
    b.cash -= 50 * 90
    etf = _etf_state(tmp_path, {"TLT": -0.2})
    kw = dict(dry_run=False, now=_dt(2026, 12, 3, 22, 41, tzinfo=_tz.utc), state_path=tmp_path / "s.json",
              public_path=tmp_path / "p.json", etf_path=etf, kill_path=tmp_path / "KILL")
    r1 = TE.run(b, **kw)
    tlt = [o for o in r1["orders"] if o["symbol"] == "TLT"]
    assert tlt == [{"symbol": "TLT", "side": "sell", "qty": 50, "reason": "flip: close long"}]
    b.next_open()
    r2 = TE.run(b, **kw)
    tlt = [o for o in r2["orders"] if o["symbol"] == "TLT"]
    assert tlt and tlt[0]["side"] == "sell" and tlt[0]["reason"] == "rebalance"
    b.next_open()
    (tmp_path / "KILL").write_text("stop")
    etf2 = _etf_state(tmp_path, {"TLT": 0.1}, date="2026-12-31")
    r3 = TE.run(b, **{**kw, "etf_path": etf2})
    assert r3["status"] == "disabled" and r3["orders"] and b.open == []  # planned, not submitted


def test_trade_dry_run_writes_nothing(tmp_path):
    b = FakeBroker(prices={"SPY": 600.0, "IEF": 95.0})
    etf = _etf_state(tmp_path, {})
    r = TE.run(b, dry_run=True, now=_dt(2026, 12, 3, tzinfo=_tz.utc), state_path=tmp_path / "s.json",
               public_path=tmp_path / "p.json", etf_path=etf, kill_path=tmp_path / "KILL")
    assert r["orders"] and not (tmp_path / "s.json").exists() and b.open == []


def test_trade_drops_unshortable_targets(tmp_path):
    prices = {"SPY": 600.0, "IEF": 95.0, "FXE": 100.0, "TLT": 90.0}
    b = FakeBroker(prices=prices)
    b.unshortable = {"FXE"}
    etf = _etf_state(tmp_path, {"FXE": -0.2, "TLT": -0.1})
    kw = dict(dry_run=False, now=_dt(2026, 12, 3, 22, 41, tzinfo=_tz.utc), state_path=tmp_path / "s.json",
              public_path=tmp_path / "p.json", etf_path=etf, kill_path=tmp_path / "KILL")
    r = TE.run(b, **kw)
    syms = {o["symbol"] for o in r["orders"]}
    assert "FXE" not in syms and "TLT" in syms and r["notes"]
    st = json.loads((tmp_path / "s.json").read_text())
    assert st["targets"].get("FXE", 0) == 0 and "FXE" in st["unshortable"]
    b.next_open()
    assert TE.run(b, **kw)["orders"] == []  # no daily retries
