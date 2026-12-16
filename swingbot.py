"""SWING BOT: trend-following swing trades on BingX perpetual futures (13 Dec 2026).

The rules, from swing_research.py (chosen on 2012-2019, checked on 2020-2026) and the
user's own limits. Everything adjustable lives in config.yaml under `swing:`.

  ENTRY    the 20-day EMA crosses the 50-day EMA on a finished daily candle
  WHICH WAY with each market's own wind, in every market (a separate tool from MY PLAN):
             LONG while the market is above its own 200-day average, SHORT while it is below.
           (13 Dec 2026, $10k at 1.5% risk, 4 positions: this made +3.5%/yr in 2012-19 and +9.2%/yr in
           2020-26 with 29-33% winners; taking every signal both ways regardless of the 200-day lost
           -7%/yr with a -52% fall; 8 or 12 positions traded more but earned less and fell deeper.)
           Blow-off shorts exist but are OFF: they short markets still above their 200-day average.
  LONG ONLY (14 Dec 2026): trend SHORTS are off (trend_shorts). By market type, shorts lost in BOTH 2012-19 and
           2020-26 on stocks (-0.54R/-0.31R), indexes (-1.15R/-0.86R) and commodities (-0.34R/0.00R); crypto shorts
           were barely positive (+0.05R) and took slots from better longs. 4 positions at 1.5% risk: both sides
           +6.6%/yr (worst fall -52%) and +22.7%/yr (-26%); longs only +16.4%/yr (-26%) and +28.6%/yr (-20%).
           Shorting is left to the fade rule (swing_fade_live.py), with ONE exception:
  CRYPTO SHORTS IN A BITCOIN BEAR (trend_crypto_bear_shorts): a coin below its 200-day may be shorted while BTC
           itself is below its 200-day. Account test, longs only vs this added: 2018-21 +13.2% -> +26.8%/yr,
           2022-26 +23.1% -> +27.4%/yr; worst fall -23.8%/-19.6% -> -22.3%/-22.5%.
  STOP     decided before the order: 2x the market's average daily range, between 1.5% and 15%
  SIZE     the stop costs 1.5% of the account (blow-off 0.75%); total exposure at most 2x; 4 positions
  LADDER   no trimming: the stop only moves up. +10% -> stop at entry, +15% -> +5%, +20% -> +10%,
           then 5% below every further 5% step (blow-off: 3x the daily range below the best close)
  HALTS    no new trades when: the kill switch is on, a data check failed, the account is 15% below
           its peak, or it lost 5% since the day began

Modes: PAPER (simulated on BingX prices, no key), DEMO (BingX demo account, automatic),
LIVE (real money: every new trade waits for the user's APPROVE; stops are then managed
automatically). Nothing here is investment advice.
"""
import datetime as dt
import json
import math
import time
import traceback

import numpy as np
import pandas as pd

import bingx
import db
import swing_journal as journal

DEFAULTS = dict(
    # 16 Dec 2026, the user's decision: no NEW trades by either rule. Full retest on futures prices, all coins by volume at
    # the time: fade -0.01%/trade (2,874 trades), crypto trend +0.01R (230). Open trades keep their stops and exits.
    new_trades_paused=True,
    mode="paper", paper_capital=10000.0, risk_per_trade=0.015, blowoff_risk=0.0075, stop_pct=0.03,
    stop_atr_mult=2.0, stop_min=0.015, stop_max=0.15,
    max_leverage=2.0, max_positions=4, ladder=[[0.10, 0.0], [0.15, 0.05], [0.20, 0.10]], ladder_step=0.05,
    halt_drawdown=0.15, halt_daily_loss=0.05, blowoff_enabled=False, blowoff_stretch=0.50, trend_shorts=False, trend_crypto_bear_shorts=True,
    crypto_top=50, crypto_min_age_days=365, stock_min_cap=50e9, min_volume_usdt=300000,
    indexes=["NCSISP5002USD-USDT", "NCSINASDAQ1002USD-USDT", "NCSIDOWJONES2USD-USDT"],
    commodities=["NCCOGOLD2USD-USDT", "NCCOXAG2USD-USDT", "NCCO1OILWTI2USD-USDT", "NCCO1OILBRENT2USD-USDT"],
    stocks=["NVDA", "TSLA", "MU", "AAPL", "AVGO", "MSFT", "GOOGL", "META", "AMD", "INTC", "JPM", "AMZN", "MRVL",
            "SNDK", "WDC", "ORCL", "PLTR", "UBER", "LLY", "V", "MA", "XOM", "BAC", "WMT", "COST", "QCOM", "ARM",
            "CRM", "ADBE", "TSM", "NFLX"],
)
STABLES = {"USDC", "USDT", "FDUSD", "TUSD", "DAI", "USDE", "PYUSD", "USD1"}


def settings():
    try:
        import pulse
        c = {**DEFAULTS, **(pulse.load_config().get("swing") or {})}
    except Exception:
        c = dict(DEFAULTS)
    m = db.get_setting("swing_mode")
    if m in ("paper", "demo", "live"):
        c["mode"] = m
    return c


# ================================================================ storage
def _ensure():
    with db.conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS swing_positions (id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT, "
                  "symbol TEXT, cls TEXT, kind TEXT, side TEXT, qty REAL, entry REAL, entry_ts REAL, stop REAL, "
                  "stop_gain REAL, init_stop_pct REAL, best_gain REAL DEFAULT 0, atr_pct REAL, risk_usd REAL, "
                  "notional REAL, status TEXT, exit REAL, exit_ts REAL, reason TEXT, pnl REAL, stop_order_id TEXT, "
                  "last_check_ms INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS swing_pending (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, "
                  "symbol TEXT, cls TEXT, kind TEXT, side TEXT, qty REAL, ref_price REAL, stop_pct REAL, "
                  "atr_pct REAL, risk_usd REAL, notional REAL, status TEXT, note TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS swing_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, mode TEXT, "
                  "kind TEXT, symbol TEXT, text TEXT)")
        for table, col in (("swing_positions", "mfe REAL DEFAULT 0"), ("swing_positions", "mae REAL DEFAULT 0"),
                           ("swing_positions", "real_fill INTEGER"),          # 1 = exit and P/L read from BingX
                           ("swing_pending", "plan TEXT")):
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")      # older databases
            except Exception:
                pass


def _rows(sql, args=()):
    _ensure()
    with db.conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


def _exec(sql, args=()):
    _ensure()
    with db.conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def event(kind, symbol, text, mode=None, push=False):
    _exec("INSERT INTO swing_events(ts,mode,kind,symbol,text) VALUES (?,?,?,?,?)",
          (time.time(), mode or settings()["mode"], kind, symbol, text))
    if push:
        try:
            cfg = json.loads(db.get_setting("alerts_cfg") or "{}")
            if cfg.get("enabled") and cfg.get("topic"):
                import datafeeds as feeds
                feeds.push_ntfy(cfg["topic"], "Market Compass SWING", text)
        except Exception:
            pass


# ================================================================ universe and indicators
def universe(c=None):
    """Tradable contracts, refreshed once a day: the configured indexes and commodities, big
    stocks (market value >= $50B), and the top crypto by 24h volume with a year on BingX."""
    c = c or settings()
    raw = db.get_setting("swing_universe")
    if raw:
        try:
            u = json.loads(raw)
            if time.time() - u["ts"] < 86400:
                return u["v"]
        except (ValueError, KeyError):
            pass
    con, tic = bingx.contracts(), bingx.tickers()
    vol = {s: float(t.get("quoteVolume") or 0) for s, t in tic.items()}
    ok = {s for s, r in con.items() if str(r.get("apiStateOpen")).lower() == "true" and r.get("status") == 1}
    now = time.time() * 1000
    crypto = sorted([s for s in ok if s.endswith("-USDT") and not s.startswith("NC") and s.split("-")[0] not in STABLES],
                    key=lambda s: -vol.get(s, 0))[:int(c["crypto_top"])]
    crypto = [s for s in crypto if now - float(con[s].get("launchTime") or now) > c["crypto_min_age_days"] * 86400e3
              and not s[0].isdigit()]
    cache = db.all_cached_fundamentals(max_age_days=60)
    stocks = []
    for t in c["stocks"]:
        sym = f"NCSK{t}2USD-USDT"
        if sym in ok and ((cache.get(t) or {}).get("market_cap") or 0) >= c["stock_min_cap"] \
                and vol.get(sym, 0) >= c["min_volume_usdt"]:
            stocks.append(sym)
    u = dict(index=[s for s in c["indexes"] if s in ok], commodity=[s for s in c["commodities"] if s in ok],
             stock=stocks, crypto=crypto)
    u["meta"] = {s: dict(qp=int(con[s].get("quantityPrecision") or 4), pp=int(con[s].get("pricePrecision") or 4),
                         min_qty=float(con[s].get("tradeMinQuantity") or 0), min_usdt=float(con[s].get("tradeMinUSDT") or 0),
                         name=con[s].get("displayName") or s)
                 for k in ("index", "commodity", "stock", "crypto") for s in u[k]}
    db.set_setting("swing_universe", json.dumps(dict(ts=time.time(), v=u)))
    return u


def indicators(symbol):
    rows = bingx.daily(symbol, limit=320)
    if len(rows) < 60:
        return None
    d = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"])
    c = d["c"]
    tr = pd.concat([d["h"] - d["l"], (d["h"] - c.shift()).abs(), (d["l"] - c.shift()).abs()], axis=1).max(axis=1)
    e20, e50 = c.ewm(span=20, adjust=False).mean(), c.ewm(span=50, adjust=False).mean()
    ma200 = c.rolling(200).mean() if len(d) >= 200 else pd.Series(np.nan, index=d.index)
    ext200 = c / ma200 - 1
    return dict(t=int(d["t"].iloc[-1]), close=float(c.iloc[-1]), atr_pct=float(tr.rolling(20).mean().iloc[-1] / c.iloc[-1]),
                cross_up=bool(e20.iloc[-1] > e50.iloc[-1] and e20.iloc[-2] <= e50.iloc[-2]),
                cross_down=bool(e20.iloc[-1] < e50.iloc[-1] and e20.iloc[-2] >= e50.iloc[-2]),
                trend_up=bool(e20.iloc[-1] > e50.iloc[-1]),
                above200=(None if pd.isna(ma200.iloc[-1]) else bool(c.iloc[-1] > ma200.iloc[-1])),
                stretch=(None if ext200.iloc[-20:].isna().all() else float(ext200.iloc[-20:].max())),
                break10=bool(c.iloc[-1] < c.iloc[-11:-1].min()),
                candles=rows)


def regime(snap):
    """MY PLAN's market level, and whether BTC is above its 200-day average."""
    lvl = ((snap or {}).get("myplan") or {}).get("level") or ((snap or {}).get("signals") or {}).get("market", {}).get("level")
    btc = indicators("BTC-USDT")
    return dict(plan=lvl or "HOLD", btc_up=(btc or {}).get("above200"))


def allowed(cls, reg, ind):
    """With the market's own wind: long above its 200-day average, short below."""
    if ind.get("above200") is None:
        return set(), "not enough history for a 200-day average yet"
    return ({"LONG"}, "above its 200-day average: longs") if ind["above200"] else \
           ({"SHORT"}, "below its 200-day average: shorts")


SETUP_TEXT = {
    "trend": dict(
        thesis="{dir} trend: the market is {where} its 200-day average and its 20-day average just crossed {cross} "
               "its 50-day average, so the short-term move has turned to agree with the bigger trend.",
        assumption="The new move keeps going {way} for weeks. Most such signals fail small; the ones that run "
                   "pay for them. This trade is one of many.",
        entry_reason="Next price after the daily candle that confirmed the cross (the signal is only known at the close)."),
}


def _expected(setup):
    """What this setup did in the tests (swing_setups.json, written by the research scripts)."""
    try:
        return json.loads(open(__file__.replace("swingbot.py", "swing_setups.json"), encoding="utf-8").read()).get(setup)
    except (OSError, ValueError):
        return None


def _describe(sig):
    t = SETUP_TEXT.get(sig.get("kind"))
    if not t:
        return sig
    up = sig["side"] == "LONG"
    f = dict(dir="Up" if up else "Down", where="above" if up else "below", cross="above" if up else "below",
             way="up" if up else "down")
    sig.update({k: v.format(**f) for k, v in t.items()}, setup=sig.get("kind"), expected=_expected(sig.get("kind")))
    return sig


def signal(symbol, cls, ind, reg, c):
    ways, _why = allowed(cls, reg, ind)
    sp = min(c["stop_max"], max(c["stop_min"], c["stop_atr_mult"] * ind["atr_pct"]))
    if ind["cross_up"] and "LONG" in ways:
        return dict(side="LONG", kind="trend", stop_pct=sp, risk=c["risk_per_trade"],
                    why="above its 200-day average, and the 20-day EMA crossed above the 50-day EMA")
    bear_crypto = cls == "crypto" and c.get("trend_crypto_bear_shorts") and (reg or {}).get("btc_up") is False
    if ind["cross_down"] and "SHORT" in ways and (c.get("trend_shorts") or bear_crypto):
        return dict(side="SHORT", kind="trend", stop_pct=sp, risk=c["risk_per_trade"],
                    why="below its 200-day average, and the 20-day EMA crossed below the 50-day EMA"
                        + (", while Bitcoin is below its own 200-day average" if bear_crypto else ""))
    if c["blowoff_enabled"] and ind.get("stretch") is not None and ind["stretch"] > c["blowoff_stretch"] \
            and ind["break10"]:
        sp = min(0.15, max(c["stop_pct"], 3 * ind["atr_pct"]))
        return dict(side="SHORT", kind="blowoff", stop_pct=sp, risk=c["blowoff_risk"],
                    why=f"EXPERIMENTAL blow-off: was {ind['stretch']:.0%} above its 200-day average, broke its 10-day low")
    return None


def ladder_gain(best, kind, atr_pct, c):
    """The stop as a gain from entry (negative = a loss), given the best closing gain so far."""
    if kind == "blowoff":
        return best - 3 * atr_pct if best > 3 * atr_pct else None
    lv = None
    for trig, st in c["ladder"]:
        if best >= trig:
            lv = st
    last = c["ladder"][-1][0]
    if best >= last + c["ladder_step"]:
        lv = max(lv, math.floor(best / c["ladder_step"]) * c["ladder_step"] - c["ladder_step"])
    return lv


def _price_at(entry, side, gain):
    return entry * (1 + gain) if side == "LONG" else entry * (1 - gain)


def _round_down(x, prec):
    f = 10 ** prec
    return math.floor(x * f) / f


# ================================================================ the account
def open_positions(mode=None):
    return _rows("SELECT * FROM swing_positions WHERE status='open' AND mode=? ORDER BY entry_ts", (mode or settings()["mode"],))


def equity(c, client=None):
    if c["mode"] == "paper":
        realized = sum(p["pnl"] or 0 for p in _rows("SELECT pnl FROM swing_positions WHERE mode='paper' AND status='closed'"))
        return float(c["paper_capital"]) + realized
    return (client or bingx.Client(c["mode"])).balance()["equity"]


def halts(c, eq, snap):
    out = []
    if c.get("new_trades_paused"):
        out.append("new trades are PAUSED since 16 Dec 2026, open trades are still managed")
    if db.get_setting("swing_kill") == "1":
        out.append("the kill switch is on")
    V = (snap or {}).get("verification") or {}
    if V and not V.get("ok"):
        out.append("a data check failed")
    peak = float(db.get_setting(f"swing_peak_{c['mode']}") or 0)
    if eq > peak:
        db.set_setting(f"swing_peak_{c['mode']}", eq)
        peak = eq
    if peak and eq < peak * (1 - c["halt_drawdown"]):
        out.append(f"the account is {100 * (1 - eq / peak):.0f}% below its peak")
    day = dt.datetime.utcnow().strftime("%Y-%m-%d")
    start = db.get_setting(f"swing_daystart_{c['mode']}")
    try:
        d0, e0 = json.loads(start) if start else (None, None)
    except ValueError:
        d0, e0 = None, None
    if d0 != day:
        db.set_setting(f"swing_daystart_{c['mode']}", json.dumps([day, eq]))
        e0 = eq
    if e0 and eq < e0 * (1 - c["halt_daily_loss"]):
        out.append(f"the account lost {100 * (1 - eq / e0):.0f}% today")
    return out


# ================================================================ executing
def _close(p, price, reason, c, client=None):
    sign = 1 if p["side"] == "LONG" else -1
    pnl = sign * (price / p["entry"] - 1) * p["notional"] - 2 * 0.0005 * p["notional"]
    if client is not None and reason not in ("stop", "gap", "exchange"):
        client.market(p["symbol"], p["side"], p["qty"], opening=False)
    ts, real, note = time.time(), None, ""
    if p.get("mode") in ("demo", "live"):                    # never assume the price: ask BingX what it filled
        for _ in range(5):
            time.sleep(1)
            try:
                real = (client or bingx.Client(p["mode"])).closed_trade(p["symbol"], p["side"], p["entry_ts"], ts)
            except Exception:
                real = None
            if real:
                break
        if real:
            price, pnl, ts = real["price"], real["pnl"], real["ts"]
            if reason == "exchange" and abs(price / p["stop"] - 1) > 0.03:
                note = (f" BingX's mark price reached the stop ({p['stop']:.6g}), but the order filled at the traded "
                        f"price, {price:.6g}.")
        else:
            note = " Estimated: BingX's fill was not readable yet, it is corrected automatically."
    _exec("UPDATE swing_positions SET status='closed', exit=?, exit_ts=?, reason=?, pnl=?, real_fill=? WHERE id=?",
          (price, ts, reason, pnl, 1 if real else None, p["id"]))
    try:
        row = _rows("SELECT * FROM swing_positions WHERE id=?", (p["id"],))[0]
        rv = journal.record_close(row, price, reason, pnl, ts)
        verdict = f" {rv['verdict']}, {rv['result']['r']:+.1f}R."
    except Exception as e:
        verdict = f" (journal: {e})"
    event("close", p["symbol"], f"Closed {p['side']} {p['symbol']} at {price:.6g} ({reason}): "
                                f"{sign * (price / p['entry'] - 1):+.1%}, ${pnl:+,.0f}.{verdict}{note}", c["mode"], push=True)


def reconcile(c, client):
    """Closed trades whose result was only estimated (stop price, last price): replace it with BingX's own fills,
    fees and funding. 15 Dec 2026: ARK was booked at its stop (-$815) while BingX filled it at 0.139 (-$49)."""
    if client is None:
        return 0
    rows = _rows("SELECT * FROM swing_positions WHERE mode=? AND status='closed' AND real_fill IS NULL AND entry_ts>? "
                 "AND exit_ts<?", (c["mode"], time.time() - 6.5 * 86400, time.time() - 20))
    fixed, before, after = 0, 0.0, 0.0
    for p in rows:
        try:
            real = client.closed_trade(p["symbol"], p["side"], p["entry_ts"], p["exit_ts"])
            if not real:
                continue
            _exec("UPDATE swing_positions SET exit=?, exit_ts=?, pnl=?, real_fill=1 WHERE id=?",
                  (real["price"], real["ts"], real["pnl"], p["id"]))
            row = _rows("SELECT * FROM swing_positions WHERE id=?", (p["id"],))[0]
            journal.record_close(row, real["price"], p["reason"], real["pnl"], real["ts"])
            fixed, before, after = fixed + 1, before + (p["pnl"] or 0), after + real["pnl"]
        except Exception:
            continue                                         # still marked as estimated: tried again next scan
    if fixed:
        event("fix", "", f"Corrected {fixed} closed trade(s) to BingX's actual fills, fees and funding: together "
                         f"${after:+,.0f} (was estimated at ${before:+,.0f}).", c["mode"])
    return fixed


def _pmeta(sym, c):
    """Exchange precision for any contract (the trend universe, or straight from BingX)."""
    m = universe(c)["meta"].get(sym)
    if m:
        return m
    r = bingx.contracts()[sym]
    return dict(qp=int(r.get("quantityPrecision") or 4), pp=int(r.get("pricePrecision") or 4),
                min_qty=float(r.get("tradeMinQuantity") or 0), min_usdt=float(r.get("tradeMinUSDT") or 0))


def _place_stop(client, sym, side, qty, stop_price, pp, tries=3):
    """Place the stop and READ IT BACK from the exchange (it shows up about a second later); returns its order id,
    or None if no stop is there. A stop that was sent but never showed up is cancelled before trying again,
    so there are never two."""
    def stops_now():
        try:
            return [o for o in client.open_orders(sym) if o.get("type") == "STOP_MARKET" and o.get("positionSide") == side]
        except Exception:
            return []
    for k in range(tries):
        oid = None
        try:
            r = client.stop(sym, side, qty, round(stop_price, pp))
            oid = str((r or {}).get("order", {}).get("orderId") or "") or None
        except Exception:
            pass
        for _ in range(5):
            time.sleep(1)
            found = stops_now()
            if oid and any(str(o.get("orderId")) == oid for o in found):
                return oid
        if oid:
            try:
                client.cancel(sym, oid)
            except Exception:
                pass
    return None


def _open(sym, cls, sig, price, qty, notional, risk_usd, atr_pct, c, client=None, plan=None, meta=None):
    """`plan` is written BEFORE the order (journal.make_plan) and stored with the position.
    On the exchange: isolated margin (a position can never lose more than its own margin), the order, then a
    stop that is confirmed on the exchange; no confirmed stop = the position is closed at once."""
    stop = _price_at(price, sig["side"], -sig["stop_pct"])
    signal_px = price                                        # the price when the decision was made
    if client is not None:
        pp = (meta or _pmeta(sym, c))["pp"]
        try:
            client.set_isolated(sym)
        except Exception:
            pass                                             # already isolated, or a position is open
        try:
            client.set_leverage(sym, sig["side"], max(1, int(math.ceil(c["max_leverage"]))))
        except Exception:
            pass
        r = client.market(sym, sig["side"], qty, opening=True)
        price = float((r or {}).get("order", {}).get("avgPrice") or price) or price
        for _ in range(5):                                   # what BingX ACTUALLY filled (it may round the amount
            time.sleep(1)                                    # down); the stop must cover exactly that
            held = [x for x in client.positions() if x.get("symbol") == sym and x.get("positionSide") == sig["side"]
                    and abs(float(x.get("positionAmt") or 0)) > 0]
            if held:
                qty = abs(float(held[0]["positionAmt"]))
                price = float(held[0].get("avgPrice") or price) or price
                notional, risk_usd = qty * price, qty * price * sig["stop_pct"]
                break
        stop = _price_at(price, sig["side"], -sig["stop_pct"])
    pos_id = _exec("INSERT INTO swing_positions(mode,symbol,cls,kind,side,qty,entry,entry_ts,stop,stop_gain,init_stop_pct,"
          "best_gain,atr_pct,risk_usd,notional,status,stop_order_id,last_check_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,'open',?,?)",
          (c["mode"], sym, cls, sig["kind"], sig["side"], qty, price, time.time(), stop, -sig["stop_pct"], sig["stop_pct"],
           atr_pct, risk_usd, notional, None, int(time.time() * 1000)))
    if client is not None:
        stop_id = _place_stop(client, sym, sig["side"], qty, stop, pp)
        if not stop_id:                                      # never leave a position without a stop
            row = _rows("SELECT * FROM swing_positions WHERE id=?", (pos_id,))[0]
            _close(row, bingx.last_price(sym) or price, "no_stop", c, client)
            event("error", sym, f"SAFETY: BingX did not confirm the stop for {sig['side']} {sym}; the position was "
                                f"closed at once.", c["mode"], push=True)
            return None
        _exec("UPDATE swing_positions SET stop_order_id=? WHERE id=?", (stop_id, pos_id))
    slip = (price / signal_px - 1) * (1 if sig["side"] == "LONG" else -1) if signal_px else 0.0   # + = paid worse
    if plan:
        plan.setdefault("context", {}).update(signal_price=signal_px, fill_price=price, slippage_pct=round(100 * slip, 3))
        try:
            journal.record_open(pos_id, c["mode"], plan, entry_price=price, stop_price=stop)
        except Exception as e:
            event("error", sym, f"journal: {e}", c["mode"])
    event("open", sym, f"Opened {sig['side']} {sym} at {price:.6g}, stop {stop:.6g} ({sig['stop_pct']:.1%}), "
                       f"${notional:,.0f} exposure, ${risk_usd:,.0f} at risk. {sig['why']}. Fill vs decision price: "
                       f"{100 * slip:+.2f}% ({'worse' if slip > 0 else 'better or equal'}).", c["mode"], push=True)
    return pos_id


def ensure_stops(c, client):
    """Watchdog (every scan): each open position that still exists on the exchange must have its stop order there.
    A missing stop is placed again; if that fails, the position is closed."""
    if client is None:
        return
    live = {(x.get("symbol"), x.get("positionSide")) for x in client.positions() if abs(float(x.get("positionAmt") or 0)) > 0}
    for p in open_positions(c["mode"]):
        if (p["symbol"], p["side"]) not in live:
            continue                                         # closed on the exchange: manage() records it
        try:
            ids = {str(o.get("orderId")) for o in client.open_orders(p["symbol"])}
            if p["stop_order_id"] and p["stop_order_id"] in ids:
                continue
            oid = _place_stop(client, p["symbol"], p["side"], p["qty"], p["stop"], _pmeta(p["symbol"], c)["pp"])
            if oid:
                _exec("UPDATE swing_positions SET stop_order_id=? WHERE id=?", (oid, p["id"]))
                event("stop", p["symbol"], f"SAFETY: the stop for {p['side']} {p['symbol']} was missing on BingX; "
                                           f"placed again at {p['stop']:.6g}.", c["mode"], push=True)
            else:
                _close(p, bingx.last_price(p["symbol"]) or p["entry"], "no_stop", c, client)
                event("error", p["symbol"], f"SAFETY: could not restore the stop for {p['side']} {p['symbol']}; "
                                            f"the position was closed.", c["mode"], push=True)
        except Exception as e:
            event("error", p["symbol"], f"stop check {p['symbol']}: {type(e).__name__}", c["mode"])


def _move_stop(p, new_gain, c, client=None):
    stop = _price_at(p["entry"], p["side"], new_gain)
    new_id = p["stop_order_id"]
    if client is not None:
        pp = _pmeta(p["symbol"], c).get("pp", 4)
        s = client.stop(p["symbol"], p["side"], p["qty"], round(stop, pp))      # place the new one first
        new_id = str((s or {}).get("order", {}).get("orderId") or "")
        if p["stop_order_id"]:
            try:
                client.cancel(p["symbol"], p["stop_order_id"])
            except Exception:
                pass
    _exec("UPDATE swing_positions SET stop=?, stop_gain=?, stop_order_id=? WHERE id=?", (stop, new_gain, new_id, p["id"]))
    event("stop", p["symbol"], f"Raised the stop on {p['side']} {p['symbol']} to {stop:.6g} "
                               f"({'+' if new_gain >= 0 else ''}{new_gain:.0%} from entry)", c["mode"], push=True)


def manage(c, client=None):
    """Every open position: closed by its stop? the best close so far, and the ladder."""
    live_pos = None
    if client is not None:
        live_pos = {(x.get("symbol"), x.get("positionSide")): x for x in client.positions()
                    if abs(float(x.get("positionAmt") or 0)) > 0}
    for p in open_positions(c["mode"]):
        try:
            if live_pos is not None and (p["symbol"], p["side"]) not in live_pos:
                _close(p, p["stop"], "exchange", c)                  # the exchange's stop closed it
                continue
            if p["kind"] == "fade":                                  # fixed stop + 6-hour exit: swing_fade_live.py
                continue
            # only days that began on or after the entry day: an older candle holds prices from
            # before the position existed and must never trigger its stop
            entry_day = int(p["entry_ts"] // 86400) * 86400_000
            since = max(entry_day, (p["last_check_ms"] or 0) - 86400_000)
            candles = [x for x in bingx.daily(p["symbol"], limit=60) if x[0] >= since]
            for t, o, h, l, cl in candles:
                if c["mode"] == "paper":                             # the stop, as the exchange would fill it
                    hit = (l <= p["stop"]) if p["side"] == "LONG" else (h >= p["stop"])
                    gap = (o <= p["stop"]) if p["side"] == "LONG" else (o >= p["stop"])
                    if gap or hit:
                        _close(p, o if gap else p["stop"], "gap" if gap else "stop", c)
                        break
                sg = 1 if p["side"] == "LONG" else -1
                fav, adv = ((h if sg == 1 else l) / p["entry"] - 1) * sg, ((l if sg == 1 else h) / p["entry"] - 1) * sg
                if fav > (p.get("mfe") or 0) or adv < (p.get("mae") or 0):
                    p["mfe"], p["mae"] = max(p.get("mfe") or 0, fav), min(p.get("mae") or 0, adv)
                    _exec("UPDATE swing_positions SET mfe=?, mae=? WHERE id=?", (p["mfe"], p["mae"], p["id"]))
                best = max(p["best_gain"] or 0, (cl / p["entry"] - 1) * (1 if p["side"] == "LONG" else -1))
                if best > (p["best_gain"] or 0):
                    _exec("UPDATE swing_positions SET best_gain=? WHERE id=?", (best, p["id"]))
                    p["best_gain"] = best
                lv = ladder_gain(best, p["kind"], p["atr_pct"] or 0.02, c)
                if lv is not None and lv > (p["stop_gain"] or -1) + 1e-9:
                    _move_stop(p, lv, c, client)
                    p["stop_gain"], p["stop"] = lv, _price_at(p["entry"], p["side"], lv)
            else:
                if candles:                                          # remember the last finished day looked at
                    _exec("UPDATE swing_positions SET last_check_ms=? WHERE id=?", (candles[-1][0] + 86400_000, p["id"]))
        except Exception as e:
            event("error", p["symbol"], f"Could not manage {p['symbol']}: {type(e).__name__}: {e}", c["mode"])


def intraday_paper_stops(c):
    """Paper mode between daily runs: a stop is hit when the live price reaches it."""
    if c["mode"] != "paper":
        return
    for p in open_positions("paper"):
        try:
            px = bingx.last_price(p["symbol"])
            if px and ((px <= p["stop"]) if p["side"] == "LONG" else (px >= p["stop"])):
                _close(p, px, "stop", c)
        except Exception:
            pass


def run_daily(snap, force=False):
    """Once a day after the daily candle closes (00:00 UTC): manage stops, then new trades."""
    c = settings()
    today = dt.datetime.utcnow().strftime("%Y-%m-%d")
    if not force and db.get_setting(f"swing_lastrun_{c['mode']}") == today:
        return dict(skipped="already ran today")
    client = None
    try:
        if c["mode"] in ("demo", "live"):
            client = bingx.Client(c["mode"])
        manage(c, client)
        eq = equity(c, client)
        stop_reasons = halts(c, eq, snap)
        reg = regime(snap)
        u = universe(c)
        opened, proposals, signals_seen, winds = [], [], [], {}
        held = {(p["symbol"]) for p in open_positions(c["mode"])}
        if not stop_reasons:
            for cls in ("index", "stock", "commodity", "crypto"):
                for sym in u[cls]:
                    if sym in held:
                        continue
                    try:
                        ind = indicators(sym)
                        if not ind:
                            continue
                        if ind.get("above200") is not None:
                            w = winds.setdefault(cls, dict(up=0, down=0))
                            w["up" if ind["above200"] else "down"] += 1
                        sig = signal(sym, cls, ind, reg, c)
                        if not sig:
                            continue
                        sig = _describe(sig)
                        signals_seen.append(dict(symbol=sym, cls=cls, **{k: sig[k] for k in ("side", "kind", "why")}))
                        pos = open_positions(c["mode"])
                        used = sum(p["notional"] for p in pos)
                        if len(pos) >= c["max_positions"]:
                            continue
                        notional = min(eq * sig["risk"] / sig["stop_pct"], eq * c["max_leverage"] - used)
                        meta = u["meta"][sym]
                        price = bingx.last_price(sym) or ind["close"]
                        qty = _round_down(notional / price, meta["qp"])
                        if qty < meta["min_qty"] or qty * price < max(meta["min_usdt"], 0.05 * eq * sig["risk"] / sig["stop_pct"]):
                            continue
                        notional = qty * price
                        risk_usd = notional * sig["stop_pct"]
                        plan = journal.make_plan(sym, cls, sig, price, notional, risk_usd, eq, c, ind)
                        if c["mode"] == "live":                      # real money waits for the user's APPROVE
                            _exec("INSERT INTO swing_pending(ts,symbol,cls,kind,side,qty,ref_price,stop_pct,atr_pct,risk_usd,"
                                  "notional,status,note,plan) VALUES (?,?,?,?,?,?,?,?,?,?,?,'waiting',?,?)",
                                  (time.time(), sym, cls, sig["kind"], sig["side"], qty, price, sig["stop_pct"],
                                   ind["atr_pct"], risk_usd, notional, sig["why"], json.dumps(plan)))
                            event("proposal", sym, f"APPROVAL NEEDED: {sig['side']} {sym} at about {price:.6g}, stop "
                                                   f"{sig['stop_pct']:.1%} away, ${risk_usd:,.0f} at risk. Open SWING BOT to approve.",
                                  c["mode"], push=True)
                            proposals.append(sym)
                        else:
                            _open(sym, cls, sig, price, qty, notional, risk_usd, ind["atr_pct"], c, client, plan=plan)
                            opened.append(sym)
                        held.add(sym)
                    except Exception as e:
                        event("error", sym, f"{sym}: {type(e).__name__}: {e}", c["mode"])
        else:
            event("halt", "", "No new trades today: " + "; ".join(stop_reasons), c["mode"],
                  push=not c.get("new_trades_paused"))               # a planned pause is no daily alarm
        db.set_setting(f"swing_lastrun_{c['mode']}", today)
        db.set_setting(f"swing_lastsignals_{c['mode']}", json.dumps(dict(day=today, signals=signals_seen, regime=reg, winds=winds)))
        return dict(opened=opened, proposals=proposals, halts=stop_reasons, signals=signals_seen)
    except Exception as e:
        event("error", "", f"Daily run failed: {type(e).__name__}: {e}", c["mode"], push=True)
        return dict(error=str(e), trace=traceback.format_exc(limit=3))


def approve(pid, yes=True):
    """LIVE only: the user's decision on a proposed trade. A proposal older than 24 hours, or
    whose price has moved more than 2% since, is refused rather than filled at a different trade."""
    c = settings()
    p = (_rows("SELECT * FROM swing_pending WHERE id=? AND status='waiting'", (pid,)) or [None])[0]
    if not p:
        return dict(error="no such proposal waiting")
    if not yes:
        _exec("UPDATE swing_pending SET status='rejected' WHERE id=?", (pid,))
        event("reject", p["symbol"], f"You rejected {p['side']} {p['symbol']}.", c["mode"])
        return dict(ok=True)
    if c["mode"] != "live":
        return dict(error="approvals are for LIVE mode")
    if time.time() - p["ts"] > 86400:
        _exec("UPDATE swing_pending SET status='expired' WHERE id=?", (pid,))
        return dict(error="this proposal is more than a day old; it expired")
    px = bingx.last_price(p["symbol"])
    if not px or abs(px / p["ref_price"] - 1) > 0.02:
        _exec("UPDATE swing_pending SET status='stale' WHERE id=?", (pid,))
        return dict(error=f"the price moved more than 2% since the proposal ({p['ref_price']:.6g} -> {px}); not filled")
    client = bingx.Client("live")
    sig = dict(side=p["side"], kind=p["kind"], stop_pct=p["stop_pct"], why="approved by you")
    plan = json.loads(p["plan"]) if p.get("plan") else None
    if plan:
        plan["approved"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    _open(p["symbol"], p["cls"], sig, px, p["qty"], p["qty"] * px, p["qty"] * px * p["stop_pct"], p["atr_pct"], c, client,
          plan=plan)
    _exec("UPDATE swing_pending SET status='approved' WHERE id=?", (pid,))
    return dict(ok=True)


# ================================================================ the page
def state(snap=None):
    c = settings()
    _ensure()
    out = dict(mode=c["mode"], keys=dict(demo=bingx.keys_present("demo"), live=bingx.keys_present("live")),
               kill=db.get_setting("swing_kill") == "1", rules=dict((k, c[k]) for k in (
                   "risk_per_trade", "blowoff_risk", "stop_pct", "stop_atr_mult", "stop_min", "stop_max",
                   "max_leverage", "max_positions", "ladder", "ladder_step",
                   "halt_drawdown", "halt_daily_loss", "blowoff_enabled", "blowoff_stretch")),
               last_run=db.get_setting(f"swing_lastrun_{c['mode']}"))
    try:
        out["last"] = json.loads(db.get_setting(f"swing_lastsignals_{c['mode']}") or "{}")
    except ValueError:
        out["last"] = {}
    pos = open_positions(c["mode"])
    for p in pos:
        try:
            px = bingx.last_price(p["symbol"])
        except Exception:
            px = None
        p["price"] = px
        p["gain"] = ((px / p["entry"] - 1) * (1 if p["side"] == "LONG" else -1)) if px else None
        p["pnl_open"] = p["gain"] * p["notional"] if p["gain"] is not None else None
        nxt = next(((t, s) for t, s in c["ladder"] if t > (p["best_gain"] or 0)), None)
        p["next_step"] = dict(at=nxt[0], stop=nxt[1]) if (nxt and p["kind"] == "trend") else None
    out["positions"] = pos
    out["pending"] = _rows("SELECT * FROM swing_pending WHERE status='waiting' ORDER BY ts DESC")
    for x in out["pending"]:
        x["plan"] = json.loads(x["plan"]) if x.get("plan") else None
    out["journal"] = journal.entries(c["mode"], 40)
    out["scorecard"] = journal.scorecard(c["mode"])
    out["events"] = _rows("SELECT * FROM swing_events WHERE mode=? ORDER BY id DESC LIMIT 40", (c["mode"],))
    closed = _rows("SELECT * FROM swing_positions WHERE mode=? AND status='closed' ORDER BY exit_ts DESC", (c["mode"],))
    wins = [x for x in closed if (x["pnl"] or 0) > 0]
    out["closed"] = closed[:30]
    out["stats"] = dict(n=len(closed), wins=len(wins), win_rate=round(100 * len(wins) / len(closed), 1) if closed else None,
                        pnl=round(sum(x["pnl"] or 0 for x in closed), 2))
    try:
        out["equity"] = equity(c) if c["mode"] == "paper" else None
    except Exception:
        out["equity"] = None
    out["exposure"] = sum(p["notional"] for p in pos)
    out["at_risk"] = sum(max(0.0, -(p["stop_gain"] or 0)) * p["notional"] for p in pos)
    try:
        u = universe(c)
        out["universe"] = {k: len(u[k]) for k in ("index", "stock", "commodity", "crypto")}
    except Exception:
        out["universe"] = None
    out["winds"] = (out.get("last") or {}).get("winds") or {}
    try:
        import swing_fade_live
        out["fade"] = swing_fade_live.status()
    except Exception as e:
        out["fade"] = dict(error=str(e))
    try:
        r = json.loads(open(__file__.replace("swingbot.py", "swing_research.json"), encoding="utf-8").read())
        best = next((x for x in r["rows"] if x["kind"] == "ema" and x["stop"] == "2atr" and x["trail"] == "late" and x["regime"]), None)
        out["evidence"] = best and dict(train=best["train"], test=best["test"], acct_test=best["acct_test"], acct_train=best["acct_train"])
    except Exception:
        out["evidence"] = None
    return out


def set_mode(mode, confirm=""):
    if mode not in ("paper", "demo", "live"):
        return dict(error="mode must be paper, demo or live")
    if mode == "demo" and settings().get("runs_online"):
        return dict(error="the bot runs online on GitHub in DEMO; this app stays PAPER so trades are not placed twice")
    if mode in ("demo", "live") and not bingx.keys_present(mode):
        return dict(error="add your BingX API key and secret to .env first (BINGX_API_KEY, BINGX_SECRET_KEY)")
    if mode == "live" and confirm != "LIVE":
        return dict(error="type LIVE to confirm real-money mode")
    db.set_setting("swing_mode", mode)
    event("mode", "", f"Mode set to {mode.upper()}.", mode)
    return dict(ok=True, mode=mode)


def set_kill(on):
    db.set_setting("swing_kill", "1" if on else "0")
    event("kill", "", "Kill switch ON: no new trades; open positions keep their stops." if on else "Kill switch OFF.", push=True)
    return dict(ok=True, kill=bool(on))
