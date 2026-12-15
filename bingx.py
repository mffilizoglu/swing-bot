"""BingX perpetual-futures client for the swing bot (13 Dec 2026).

Public market data needs no key. Account and order calls are signed with the
user's own key and secret, read from .env (BINGX_API_KEY / BINGX_SECRET_KEY);
nothing in this app ever prints, logs or sends them anywhere but BingX.

Two hosts:
  live  https://open-api.bingx.com        real money
  demo  https://open-api-vst.bingx.com    BingX's demo account (VST, fake money)

Signing (BingX docs): every private request carries timestamp and a signature,
HMAC-SHA256 of the query string with the secret key, plus the header
X-BX-APIKEY.
"""
import hashlib
import hmac
import os
import time
import urllib.parse
from pathlib import Path

import requests

HOSTS = {"live": "https://open-api.bingx.com", "demo": "https://open-api-vst.bingx.com"}
PUBLIC = HOSTS["live"]


ENV = Path(__file__).parent / ".env"
KEY_NAMES = {"main": ("BINGX_API_KEY", "BINGX_SECRET_KEY"), "demo": ("BINGX_DEMO_API_KEY", "BINGX_DEMO_SECRET_KEY")}


def _load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV, override=True)          # keys saved from the page count at once
    except Exception:
        pass


def save_keys(key, secret, which="main"):
    """Write the user's key into .env on this computer, keeping every other line (the FRED key).
    The values are never returned, logged or sent anywhere but BingX."""
    key, secret = (key or "").strip(), (secret or "").strip()
    for v in (key, secret):
        if not (16 <= len(v) <= 256) or not v.isalnum():
            raise ValueError("that does not look like a BingX key: letters and digits only, no spaces")
    names = KEY_NAMES["demo" if which == "demo" else "main"]
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [ln for ln in lines if ln.split("=", 1)[0].strip() not in names]
    lines += [f"{names[0]}={key}", f"{names[1]}={secret}"]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[names[0]], os.environ[names[1]] = key, secret
    return True


def test_connection(mode):
    """Read-only: balance, open positions, and whether the account is in hedge mode (needed to
    hold longs and shorts). Never places an order."""
    try:
        c = Client(mode)
    except BingXError as e:
        return dict(ok=False, mode=mode, error=str(e))
    try:
        b = c.balance()
    except Exception as e:
        return dict(ok=False, mode=mode, error=_clean(e))
    out = dict(ok=True, mode=mode, equity=b["equity"], available=b["available"], asset=b.get("asset"))
    try:
        out["open_positions"] = len([p for p in c.positions() if abs(float(p.get("positionAmt") or 0)) > 0])
    except Exception as e:
        out["positions_error"] = _clean(e)
    try:
        d = c._signed("GET", "/openApi/swap/v1/positionSide/dual", {}) or {}
        out["hedge_mode"] = str(d.get("dualSidePosition")).lower() == "true"
    except Exception as e:
        out["hedge_mode"] = None
        out["hedge_error"] = _clean(e)
    return out


def _clean(e):
    """An error message without the request URL (it carries the signature)."""
    if isinstance(e, requests.HTTPError) and e.response is not None:
        return f"BingX answered HTTP {e.response.status_code}"
    msg = str(e)
    return msg.split("?")[0] if "http" in msg else msg


def keys_present(mode="live"):
    _load_env()
    k = os.environ.get("BINGX_DEMO_API_KEY" if mode == "demo" else "BINGX_API_KEY") or os.environ.get("BINGX_API_KEY")
    s = os.environ.get("BINGX_DEMO_SECRET_KEY" if mode == "demo" else "BINGX_SECRET_KEY") or os.environ.get("BINGX_SECRET_KEY")
    return bool(k and s)


class BingXError(RuntimeError):
    pass


# ================================================================ public data
_LAST_CALL = [0.0]


def public(path, **params):
    """Public market data, politely: at most ~5 calls a second, and a pause-and-retry when
    BingX says "try again later" (code 100410) or answers 429."""
    for attempt in range(4):
        wait = 0.2 - (time.time() - _LAST_CALL[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.time()
        r = requests.get(PUBLIC + path, params=params, timeout=20)
        if r.status_code == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        r.raise_for_status()
        j = r.json()
        if str(j.get("code")) == "100410":
            time.sleep(1.5 * (attempt + 1))
            continue
        if j.get("code") not in (0, "0", None):
            raise BingXError(f"{path}: {j.get('code')} {j.get('msg')}")
        return j.get("data")
    raise BingXError(f"{path}: BingX kept asking to retry later")


def contracts():
    return {c["symbol"]: c for c in public("/openApi/swap/v2/quote/contracts") or []}


def tickers():
    return {t["symbol"]: t for t in public("/openApi/swap/v2/quote/ticker") or []}


def daily(symbol, limit=320):
    """Closed daily candles, oldest first: [(time_ms, open, high, low, close), ...].
    The candle still forming today is dropped, so signals use finished days only."""
    rows = public("/openApi/swap/v3/quote/klines", symbol=symbol, interval="1d", limit=limit) or []
    out = sorted((int(x["time"]), float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"])) for x in rows)
    day_ms = 86400_000
    now = int(time.time() * 1000)
    return [x for x in out if x[0] + day_ms <= now]


def last_price(symbol):
    d = public("/openApi/swap/v2/quote/price", symbol=symbol)
    return float(d["price"]) if d else None


# ================================================================ private (signed)
class Client:
    def __init__(self, mode="demo"):
        if mode not in HOSTS:
            raise ValueError("mode must be demo or live")
        _load_env()
        self.mode = mode
        self.host = HOSTS[mode]
        self.key = (os.environ.get("BINGX_DEMO_API_KEY") if mode == "demo" else None) or os.environ.get("BINGX_API_KEY")
        self.secret = (os.environ.get("BINGX_DEMO_SECRET_KEY") if mode == "demo" else None) or os.environ.get("BINGX_SECRET_KEY")
        if not (self.key and self.secret):
            raise BingXError("No BingX API key in .env (BINGX_API_KEY and BINGX_SECRET_KEY).")

    def _signed(self, method, path, params):
        p = {k: v for k, v in params.items() if v is not None}
        p["timestamp"] = int(time.time() * 1000)
        qs = urllib.parse.urlencode(sorted(p.items()))
        sig = hmac.new(self.secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{self.host}{path}?{qs}&signature={sig}"
        r = requests.request(method, url, headers={"X-BX-APIKEY": self.key}, timeout=20)
        if r.status_code >= 400:
            raise BingXError(f"{method} {path}: HTTP {r.status_code}")
        j = r.json()
        if j.get("code") not in (0, "0"):
            raise BingXError(f"{method} {path}: {j.get('code')} {j.get('msg')}")
        return j.get("data")

    # account
    def balance(self):
        d = self._signed("GET", "/openApi/swap/v2/user/balance", {})
        b = (d or {}).get("balance") or {}
        return dict(equity=float(b.get("equity") or 0), available=float(b.get("availableMargin") or 0),
                    asset=b.get("asset"))

    def positions(self):
        return self._signed("GET", "/openApi/swap/v2/user/positions", {}) or []

    def open_orders(self, symbol=None):
        d = self._signed("GET", "/openApi/swap/v2/trade/openOrders", dict(symbol=symbol))
        return (d or {}).get("orders") or []

    def closed_trade(self, symbol, position_side, t_open, t_close):
        """What BingX ACTUALLY did with a finished position (times in seconds): dict(price, ts, pnl, fees, funding), pnl
        after fees and funding. None if its closing orders are not (yet) in the order history, which covers 7 days."""
        lo, hi = int((t_open - 90) * 1000), int((t_close + 300) * 1000)
        d = self._signed("GET", "/openApi/swap/v2/trade/allOrders", dict(symbol=symbol, startTime=lo, endTime=hi, limit=100))
        done = [o for o in (d or {}).get("orders") or [] if o.get("status") == "FILLED" and o.get("positionSide") == position_side]
        out_side = "SELL" if position_side == "LONG" else "BUY"
        at = lambda o: int(o.get("updateTime") or o["time"]) / 1000
        key = lambda o: (at(o), int(o.get("orderId") or 0))                  # order ids rise with time
        ins = sorted((o for o in done if o.get("side") != out_side and at(o) <= t_open + 5), key=key)[-1:]
        # only what closed AFTER this opening: the same coin's previous trade may have ended seconds before it
        outs = [o for o in done if ins and o.get("side") == out_side and key(o) > key(ins[0])]
        q_in, q_out = sum(float(o["executedQty"]) for o in ins), sum(float(o["executedQty"]) for o in outs)
        if not outs or not ins or abs(q_out / q_in - 1) > 0.02:            # not the whole position: do not guess
            return None
        fees = sum(float(o.get("commission") or 0) for o in ins + outs)
        end = max(at(o) for o in outs)
        inc = self._signed("GET", "/openApi/swap/v2/user/income", dict(symbol=symbol, incomeType="FUNDING_FEE", startTime=lo,
                                                                       endTime=hi, limit=100)) or []
        funding = sum(float(x["income"]) for x in inc if t_open <= int(x["time"]) / 1000 <= end + 60)
        return dict(price=sum(float(o["avgPrice"]) * float(o["executedQty"]) for o in outs) / q_out, ts=end, fees=fees,
                    funding=funding, pnl=sum(float(o.get("profit") or 0) for o in outs) + fees + funding)

    # set-up
    def set_leverage(self, symbol, side, leverage):
        return self._signed("POST", "/openApi/swap/v2/trade/leverage",
                            dict(symbol=symbol, side=side, leverage=int(leverage)))

    def set_isolated(self, symbol):
        return self._signed("POST", "/openApi/swap/v2/trade/marginType", dict(symbol=symbol, marginType="ISOLATED"))

    # orders
    def market(self, symbol, position_side, qty, opening=True):
        """position_side LONG/SHORT. Opening a LONG buys; closing a LONG sells."""
        side = ("BUY" if position_side == "LONG" else "SELL") if opening else ("SELL" if position_side == "LONG" else "BUY")
        return self._signed("POST", "/openApi/swap/v2/trade/order",
                            dict(symbol=symbol, side=side, positionSide=position_side, type="MARKET", quantity=qty))

    def stop(self, symbol, position_side, qty, stop_price):
        """A stop-market that closes the position when the MARK price reaches stop_price."""
        side = "SELL" if position_side == "LONG" else "BUY"
        return self._signed("POST", "/openApi/swap/v2/trade/order",
                            dict(symbol=symbol, side=side, positionSide=position_side, type="STOP_MARKET",
                                 quantity=qty, stopPrice=stop_price, workingType="MARK_PRICE"))

    def cancel(self, symbol, order_id):
        return self._signed("DELETE", "/openApi/swap/v2/trade/order", dict(symbol=symbol, orderId=order_id))
