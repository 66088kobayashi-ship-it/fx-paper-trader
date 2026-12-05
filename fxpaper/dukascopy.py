"""Dukascopy candles (public datafeed, research only).

Hourly candles, one file per month and side:
  https://datafeed.dukascopy.com/datafeed/USDJPY/2010/00/BID_candles_hour_1.bi5
Minute candles, one file per day and side:
  https://datafeed.dukascopy.com/datafeed/USDJPY/2010/00/04/BID_candles_min_1.bi5
(the month folder is zero-based: 00 = January; the day folder is one-based).
The file is LZMA ("alone" format); each record is 24 bytes big-endian: int32
seconds from the start of the file's period (month for hours, day for minutes,
UTC), int32 open, close, low, high (price x decimal factor; 1000 for JPY pairs)
and float32 volume. Candles with zero volume are padding for closed markets
(weekends) and are dropped.

`MinuteCache` keeps one decoded month of minute candles per .npz file so the
fx_shape_v1 workflow can fill the history over several runs (actions/cache).
"""
from __future__ import annotations

import calendar
import lzma
import time
from pathlib import Path

import numpy as np
import pandas as pd

URL_ROOT = "https://datafeed.dukascopy.com/datafeed"
UA = "fx-paper-trader research (github.com/66088kobayashi-ship-it/fx-paper-trader)"
RECORD = np.dtype([("t", ">i4"), ("o", ">i4"), ("c", ">i4"), ("l", ">i4"), ("h", ">i4"), ("v", ">f4")])
COLUMNS = ["open", "high", "low", "close", "volume"]


def month_url(symbol: str, year: int, month: int, side: str = "BID") -> str:
    """month: 1..12."""
    return f"{URL_ROOT}/{symbol.upper()}/{year:04d}/{month - 1:02d}/{side.upper()}_candles_hour_1.bi5"


def _decode(raw: bytes, start: pd.Timestamp, factor: float) -> pd.DataFrame:
    if not raw:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz="UTC"))
    data = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(raw)
    n = len(data) // RECORD.itemsize
    rec = np.frombuffer(data[: n * RECORD.itemsize], dtype=RECORD)
    idx = start + pd.to_timedelta(rec["t"].astype(np.int64), unit="s")
    out = pd.DataFrame({"open": rec["o"] / factor, "high": rec["h"] / factor, "low": rec["l"] / factor,
                        "close": rec["c"] / factor, "volume": rec["v"].astype(float)}, index=pd.DatetimeIndex(idx))
    out = out[(out["volume"] > 0) & (out[["open", "high", "low", "close"]] > 0).all(axis=1)]
    return out[~out.index.duplicated(keep="last")].sort_index()


def _encode(df: pd.DataFrame, start: pd.Timestamp, factor: float) -> bytes:
    rec = np.zeros(len(df), dtype=RECORD)
    rec["t"] = ((df.index - start).total_seconds()).astype(np.int64)
    for k, c in (("o", "open"), ("c", "close"), ("l", "low"), ("h", "high")):
        rec[k] = np.round(df[c].to_numpy() * factor).astype(np.int64)
    rec["v"] = df["volume"].to_numpy() if "volume" in df else 1.0
    return lzma.compress(rec.tobytes(), format=lzma.FORMAT_ALONE)


def decode_hours(raw: bytes, year: int, month: int, factor: float = 1000.0) -> pd.DataFrame:
    """bi5 bytes of one month -> DataFrame (index = bar start, UTC) of traded hours."""
    return _decode(raw, pd.Timestamp(year=year, month=month, day=1, tz="UTC"), factor)


def encode_hours(df: pd.DataFrame, year: int, month: int, factor: float = 1000.0) -> bytes:
    """Inverse of decode_hours (for tests and offline fixtures)."""
    return _encode(df, pd.Timestamp(year=year, month=month, day=1, tz="UTC"), factor)


def day_url(symbol: str, year: int, month: int, day: int, side: str = "BID") -> str:
    """month: 1..12, day: 1..31."""
    return f"{URL_ROOT}/{symbol.upper()}/{year:04d}/{month - 1:02d}/{day:02d}/{side.upper()}_candles_min_1.bi5"


def decode_minutes(raw: bytes, year: int, month: int, day: int, factor: float = 1000.0) -> pd.DataFrame:
    """bi5 bytes of one day -> DataFrame (index = minute start, UTC) of traded minutes."""
    return _decode(raw, pd.Timestamp(year=year, month=month, day=day, tz="UTC"), factor)


def encode_minutes(df: pd.DataFrame, year: int, month: int, day: int, factor: float = 1000.0) -> bytes:
    """Inverse of decode_minutes (for tests and offline fixtures)."""
    return _encode(df, pd.Timestamp(year=year, month=month, day=day, tz="UTC"), factor)


def fetch_url(session, url: str, retries: int = 4) -> bytes:
    """Raw bytes of one datafeed file (b"" when the server has no file)."""
    last = None
    for i in range(retries):
        try:
            resp = session.get(url, headers={"User-Agent": UA}, timeout=20)
            if resp.status_code == 404:
                return b""
            if resp.status_code in (403, 429, 503):  # throttled: back off and try again, slowly
                last = RuntimeError(f"HTTP {resp.status_code}")
                time.sleep(60 * (i + 1))
                continue
            resp.raise_for_status()
            return resp.content
        except Exception as e:  # network errors: retry with backoff
            last = e
            time.sleep(5 * 2**i)
    raise RuntimeError(f"{url}: {last!r}")


def fetch_month(session, symbol: str, year: int, month: int, side: str = "BID", retries: int = 4) -> bytes:
    """Raw bytes of one month of hourly candles (b"" when the server has no file)."""
    return fetch_url(session, month_url(symbol, year, month, side), retries)


def fetch_hours(symbol: str, start: tuple[int, int], end: tuple[int, int], side: str = "BID",
                pause: float = 2.0, log=print) -> pd.DataFrame:
    """Hourly candles for every month from start=(year, month) to end, inclusive."""
    import requests

    frames = []
    y, m = start
    with requests.Session() as s:
        while (y, m) <= end:
            raw = fetch_month(s, symbol, y, m, side)
            df = decode_hours(raw, y, m)
            frames.append(df)
            if m == 1 or (y, m) == end or not frames[:-1]:
                log(f"[dukascopy] {symbol} {y}-{m:02d}: {len(df)} hours ({len(raw)} bytes)")
            time.sleep(pause)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out = pd.concat(frames)
    return out[~out.index.duplicated(keep="last")].sort_index()


# ---------------------------------------------------------------- minute cache


def month_days(year: int, month: int) -> list[int]:
    """Days of the month that can hold trades (Saturdays are always empty)."""
    n = calendar.monthrange(year, month)[1]
    return [d for d in range(1, n + 1) if calendar.weekday(year, month, d) != 5]


def months(start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    out, (y, m) = [], start
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


class MinuteCache:
    """Decoded minute candles, one .npz per complete month:

        <root>/<SYMBOL>_<SIDE>_m1/<YYYY-MM>.npz
        t: int64 epoch seconds (minute start, UTC); o, h, l, c: int32 price x factor; v: float32

    Only complete months are written, so a cached month never changes and the
    cache can be carried between workflow runs as is. While a month is being
    downloaded each day is kept in days/<YYYY-MM-DD>.npz (same layout), so a
    run cut off by the datafeed's throttling keeps its days; the month file
    replaces them once every day is in.
    """

    def __init__(self, root, symbol: str, side: str = "BID", factor: float = 1000.0):
        self.symbol, self.side, self.factor = symbol.upper(), side.upper(), factor
        self.dir = Path(root) / f"{self.symbol}_{self.side}_m1"

    def path(self, year: int, month: int) -> Path:
        return self.dir / f"{year:04d}-{month:02d}.npz"

    def has(self, year: int, month: int) -> bool:
        return self.path(year, month).exists()

    def day_path(self, year: int, month: int, day: int) -> Path:
        return self.dir / "days" / f"{year:04d}-{month:02d}-{day:02d}.npz"

    def _write(self, path: Path, df: pd.DataFrame) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        q = lambda c: np.round(df[c].to_numpy(dtype=float) * self.factor).astype(np.int32)  # noqa: E731
        tmp = path.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, t=pd.DatetimeIndex(df.index).as_unit("s").asi8.astype(np.int64),
                            o=q("open"), h=q("high"), l=q("low"), c=q("close"),
                            v=df["volume"].to_numpy(dtype=np.float32))
        tmp.replace(path)

    def _read(self, path: Path) -> pd.DataFrame:
        z = np.load(path)
        idx = pd.DatetimeIndex(pd.to_datetime(z["t"], unit="s", utc=True))
        f = self.factor
        return pd.DataFrame({"open": z["o"] / f, "high": z["h"] / f, "low": z["l"] / f, "close": z["c"] / f,
                             "volume": z["v"].astype(float)}, index=idx)

    def save(self, year: int, month: int, df: pd.DataFrame) -> None:
        self._write(self.path(year, month), df)
        for d in range(1, 32):  # the month file supersedes its day files
            self.day_path(year, month, d).unlink(missing_ok=True)

    def load(self, year: int, month: int) -> pd.DataFrame:
        return self._read(self.path(year, month))

    def fetch_month(self, session, year: int, month: int, pause: float = 0.3, on_day=None) -> pd.DataFrame:
        """Every day of the month, from days/ when already downloaded (new days are kept there)."""
        frames = []
        for d in month_days(year, month):
            p = self.day_path(year, month, d)
            if p.exists():
                frames.append(self._read(p))
                continue
            raw = fetch_url(session, day_url(self.symbol, year, month, d, self.side))
            df = decode_minutes(raw, year, month, d, self.factor)
            self._write(p, df)
            frames.append(df)
            if on_day:
                on_day()
            time.sleep(pause)
        out = pd.concat(frames) if frames else decode_minutes(b"", year, month, 1)
        return out[~out.index.duplicated(keep="last")].sort_index()

    def fill(self, start: tuple[int, int], end: tuple[int, int], budget_s: float | None = None,
             pause: float = 0.3, log=print, session=None, cooldown_s: float = 300.0, max_failures: int = 3) -> dict:
        """Fetch every missing month from start to end (inclusive; end must be a
        complete month). Stops cleanly when budget_s runs out; call again to resume.

        A month that fails (the datafeed throttles: connections time out for a while)
        is retried after `cooldown_s` with a new connection; after `max_failures`
        failures in a row, or when the budget would run out, the run stops and keeps
        every month already saved."""
        import requests

        t0, fetched, error, new_days = time.time(), [], None, [0]

        def count():
            new_days[0] += 1

        todo = [ym for ym in months(start, end) if not self.has(*ym)]
        own = session is None
        s = session or requests.Session()
        k, failures = 0, 0
        try:
            while k < len(todo):
                y, m = todo[k]
                if budget_s is not None and time.time() - t0 > budget_s:
                    break
                try:
                    df = self.fetch_month(s, y, m, pause, on_day=count)
                except RuntimeError as e:
                    error, failures = str(e)[:300], failures + 1
                    late = budget_s is not None and time.time() - t0 + cooldown_s > budget_s
                    if failures >= max_failures or late:
                        log(f"[dukascopy] stopped at {y}-{m:02d} after {failures} failures: {error}")
                        break
                    log(f"[dukascopy] {y}-{m:02d} failed ({failures}/{max_failures}), retrying in {cooldown_s:.0f}s: {error[:160]}")
                    time.sleep(cooldown_s)
                    if own:
                        s.close()
                        s = requests.Session()
                    continue
                k, failures, error = k + 1, 0, None
                self.save(y, m, df)
                fetched.append(f"{y:04d}-{m:02d}")
                log(f"[dukascopy] {self.symbol} {y}-{m:02d}: {len(df)} minutes ({time.time() - t0:.0f}s)")
        finally:
            if own:
                s.close()
        missing = [f"{y:04d}-{m:02d}" for y, m in months(start, end) if not self.has(y, m)]
        return {"fetched": fetched, "missing": missing, "complete": not missing, "error": error, "days": new_days[0]}

    def frame(self, start: tuple[int, int], end: tuple[int, int]) -> pd.DataFrame:
        missing = [f"{y:04d}-{m:02d}" for y, m in months(start, end) if not self.has(y, m)]
        if missing:
            raise FileNotFoundError(f"minute cache incomplete: {len(missing)} months missing ({missing[0]}..{missing[-1]})")
        out = pd.concat([self.load(y, m) for y, m in months(start, end)])
        return out[~out.index.duplicated(keep="last")].sort_index()

    def arrays(self, start: tuple[int, int], end: tuple[int, int]) -> dict[str, np.ndarray]:
        """Like frame(), as the stored integers (t epoch seconds; o, h, l, c = price x factor)."""
        missing = [f"{y:04d}-{m:02d}" for y, m in months(start, end) if not self.has(y, m)]
        if missing:
            raise FileNotFoundError(f"minute cache incomplete: {len(missing)} months missing ({missing[0]}..{missing[-1]})")
        parts = [np.load(self.path(y, m)) for y, m in months(start, end)]
        out = {k: np.concatenate([p[k] for p in parts]).astype(np.int64) for k in ("t", "o", "h", "l", "c")}
        order = np.argsort(out["t"], kind="stable")
        out = {k: v[order] for k, v in out.items()}
        keep = np.r_[out["t"][1:] != out["t"][:-1], True]  # duplicates: keep the last
        return {k: v[keep] for k, v in out.items()}


class HourCache(MinuteCache):
    """Hourly candles, one .npz per month: <root>/<SYMBOL>_<SIDE>_h1/<YYYY-MM>.npz
    (same layout and fill() as MinuteCache; the datafeed has one hourly file per month).
    factor: 1000 for JPY pairs, 100000 for 5-decimal pairs such as EURUSD."""

    def __init__(self, root, symbol: str, side: str = "BID", factor: float = 1000.0):
        super().__init__(root, symbol, side, factor)
        self.dir = Path(root) / f"{self.symbol}_{self.side}_h1"

    def fetch_month(self, session, year: int, month: int, pause: float = 0.3, on_day=None) -> pd.DataFrame:
        raw = fetch_url(session, month_url(self.symbol, year, month, self.side))
        time.sleep(pause)
        return decode_hours(raw, year, month, self.factor)
