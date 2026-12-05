"""USD reversal around the FX fixings (Krohn, Mueller & Whelan, Journal of Finance 2024).

The paper: the dollar appreciates before the Tokyo (9:55 JST), ECB (14:15 CET) and
London (16:00) fixes and depreciates after them. Its windows (New York time):
pre-Tokyo 17:00 -> 9:55 JST, post-Tokyo 9:55 JST -> 02:00, pre-ECB 02:00 -> 08:15,
post-London 11:00 -> 17:00 (ECB -> London is flat).

Here the windows are cut to the hours of a Japanese broker's narrow fixed spreads
(09:00-03:00 JST) and to whole hours, so hourly bars price every boundary:

  A  pre-Tokyo    long USD   09:00 JST -> 10:00 JST
  B  post-Tokyo   short USD  10:00 JST -> 02:00 New York
  C  pre-ECB      long USD   02:00 New York -> 14:00 Frankfurt
  D  post-London  short USD  16:00 London -> 03:00 JST (next JST date)

A cycle is labelled by the JST date of leg A (Monday-Friday). Every boundary falls
on one UTC date (00:00-18:00 UTC), summer and winter. Tokyo legs are skipped on
Japanese bank holidays (no Tokyo fix), C on TARGET holidays (no ECB fix), D on
25 Dec and 1 Jan.

Prices: the open of the hourly BID bar that starts at the boundary. P&L of a leg for
one pair, in basis points: sign x USD return - spread (one full spread per leg).
A basket leg is the equal-weighted mean over its pairs; a leg is skipped when any of
its pairs lacks a boundary bar. The daily P&L is the sum of the legs of the cycle.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

UTC = ZoneInfo("UTC")


@dataclass(frozen=True)
class Leg:
    name: str
    label: str
    sign: int  # +1 long USD, -1 short USD
    start: tuple  # (zone, hour, day offset from the cycle's JST date)
    end: tuple
    calendar: str  # "tokyo", "ecb", "london"


LEGS = [
    Leg("A", "東京前", +1, ("Asia/Tokyo", 9, 0), ("Asia/Tokyo", 10, 0), "tokyo"),
    Leg("B", "東京後", -1, ("Asia/Tokyo", 10, 0), ("America/New_York", 2, 0), "tokyo"),
    Leg("C", "ECB前", +1, ("America/New_York", 2, 0), ("Europe/Berlin", 14, 0), "ecb"),
    Leg("D", "ロンドン後", -1, ("Europe/London", 16, 0), ("Asia/Tokyo", 3, 1), "london"),
]

# pip, base currency (True when USD is the base, e.g. USDJPY)
PAIRS = {"USDJPY": (0.01, True), "EURUSD": (0.0001, False), "GBPUSD": (0.0001, False), "AUDUSD": (0.0001, False)}


def boundary(cycle: date, at: tuple) -> pd.Timestamp:
    """UTC time of a leg boundary for the cycle labelled `cycle` (JST date of leg A).
    New York / Frankfurt / London boundaries are on the same calendar date as the cycle."""
    zone, hour, offset = at
    d = cycle + timedelta(days=offset)
    local = datetime.combine(d, time(hour), ZoneInfo(zone))
    return pd.Timestamp(local).tz_convert("UTC")


def calendars(years) -> dict[str, set]:
    import holidays

    from .replicate import jp_bank_holidays

    years = list(years)
    return {
        "tokyo": jp_bank_holidays(years),
        "ecb": set(holidays.financial_holidays("XECB", years=years).keys()),
        "london": {date(y, 12, 25) for y in years} | {date(y, 1, 1) for y in years},
    }


def cycles(first: date, last: date) -> list[date]:
    out, d = [], first
    while d <= last:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def usd_return_bp(pair: str, p0: float, p1: float) -> float:
    r = np.log(p1 / p0) * 1e4
    return r if PAIRS[pair][1] else -r


def spread_bp(pair: str, price: float, spread_pips: float) -> float:
    return spread_pips * PAIRS[pair][0] / price * 1e4


def leg_table(hourly: dict[str, pd.DataFrame], days: list[date], design: dict[str, list[str]],
              spreads: dict[str, float]) -> pd.DataFrame:
    """One row per (cycle, leg) that can be priced: gross and net basket P&L in bp.

    hourly: pair -> DataFrame indexed by bar start (UTC) with an `open` column.
    design: leg name -> pairs traded in that leg (an empty list skips the leg)."""
    opens = {p: h["open"] for p, h in hourly.items()}
    hol = calendars(range(days[0].year - 1, days[-1].year + 2)) if days else {}
    rows = []
    for d in days:
        for leg in LEGS:
            pairs = design.get(leg.name, [])
            if not pairs or d in hol[leg.calendar]:
                continue
            t0, t1 = boundary(d, leg.start), boundary(d, leg.end)
            gross, cost = [], []
            for p in pairs:
                s = opens[p]
                if t0 not in s.index or t1 not in s.index:
                    break
                p0, p1 = float(s.at[t0]), float(s.at[t1])
                gross.append(leg.sign * usd_return_bp(p, p0, p1))
                cost.append(spread_bp(p, p0, spreads[p]))
            else:
                g, c = float(np.mean(gross)), float(np.mean(cost))
                rows.append({"day": d.isoformat(), "leg": leg.name, "start": t0.isoformat(), "end": t1.isoformat(),
                             "gross_bp": g, "cost_bp": c, "net_bp": g - c,
                             **{f"{p}_bp": round(x, 3) for p, x in zip(pairs, gross)}})
    return pd.DataFrame(rows, columns=["day", "leg", "start", "end", "gross_bp", "cost_bp", "net_bp"] +
                        sorted({f"{p}_bp" for v in design.values() for p in v}))


def daily(legs: pd.DataFrame) -> pd.Series:
    """Net bp per cycle (sum of its legs), indexed by the cycle's JST date."""
    if legs.empty:
        return pd.Series(dtype=float)
    return legs.groupby("day")["net_bp"].sum().sort_index()
