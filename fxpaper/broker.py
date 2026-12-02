"""Minimal Alpaca client — PAPER TRADING ONLY.

The base URL is fixed to the paper endpoint and the constructor refuses any
other host, so a live key can never place a real order through this code.
Keys come from the environment (GitHub secrets) and are never logged.
"""
from __future__ import annotations

import time

PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"


class BrokerError(RuntimeError):
    pass


class Alpaca:
    def __init__(self, key: str, secret: str, base: str = PAPER, data: str = DATA, session=None):
        if not base.startswith("https://paper-api."):
            raise ValueError("paper trading endpoint only")
        if not key or not secret:
            raise ValueError("missing Alpaca keys")
        import requests

        self.base, self.data = base.rstrip("/"), data.rstrip("/")
        self.s = session or requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "User-Agent": "fx-paper-trader"})

    def _req(self, method: str, url: str, retries: int = 3, **kw):
        last = None
        for i in range(retries):
            try:
                r = self.s.request(method, url, timeout=(10, 30), **kw)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise BrokerError(f"{method} {url.split('.markets')[-1]} -> {r.status_code}")
                if r.status_code >= 400:
                    # 4xx: do not retry (bad order, insufficient buying power, ...)
                    raise BrokerError(f"{method} {url.split('.markets')[-1]} -> {r.status_code} {r.text[:200]}")
                return r.json() if r.text else None
            except BrokerError as e:
                if " -> 4" in str(e) and "429" not in str(e):
                    raise
                last = e
            except Exception as e:  # network
                last = e
            time.sleep(2 * (i + 1))
        raise BrokerError(f"{method} {url.split('.markets')[-1]} failed: {last!r}")

    # ---- trading API
    def account(self) -> dict:
        return self._req("GET", f"{self.base}/v2/account")

    def clock(self) -> dict:
        return self._req("GET", f"{self.base}/v2/clock")

    def positions(self) -> dict[str, dict]:
        """symbol -> {"qty": signed float, "mv": signed market value}"""
        return {p["symbol"]: {"qty": float(p["qty"]), "mv": float(p.get("market_value") or 0.0)}
                for p in self._req("GET", f"{self.base}/v2/positions")}

    def open_orders(self) -> list[dict]:
        return self._req("GET", f"{self.base}/v2/orders", params={"status": "open", "limit": 500})

    def order(self, order_id: str) -> dict:
        return self._req("GET", f"{self.base}/v2/orders/{order_id}")

    def asset(self, symbol: str) -> dict:
        return self._req("GET", f"{self.base}/v2/assets/{symbol}")

    def submit(self, symbol: str, qty: int, side: str, client_order_id: str) -> dict:
        body = {"symbol": symbol, "qty": str(int(qty)), "side": side, "type": "market", "time_in_force": "day",
                "client_order_id": client_order_id}
        return self._req("POST", f"{self.base}/v2/orders", json=body, retries=1)

    # ---- market data (free IEX feed)
    def last_prices(self, symbols: list[str]) -> dict[str, float]:
        snap = self._req("GET", f"{self.data}/v2/stocks/snapshots", params={"symbols": ",".join(symbols), "feed": "iex"})
        out = {}
        for sym, x in (snap or {}).items():
            bar = (x or {}).get("dailyBar") or {}
            trade = (x or {}).get("latestTrade") or {}
            p = bar.get("c") or trade.get("p")
            if p:
                out[sym] = float(p)
        return out
