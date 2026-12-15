"""FADE THE PUMP, live rule for the swing bot (13 Dec 2026). Research: swing_fade_tf.py, swing_fade_check.py.

  WHO      BingX USDT perpetuals ranked 1-200 by 24h volume, listed 30+ days. Until 15 Dec 2026 only ranks 51-200: but
           the rank is taken DURING the pump, when volume explodes, so that limit dropped 54% of the tested pumps (only
           20% of them were top-50 size two days before). Live rules, 2022-23 / 2024-26: account +13.3% / +16.6% with
           no limit, +10.0% / +8.1% with it; worst drop -1.2% / -2.7% vs -1.0% / -3.8%. LATE entries (still up 40%+,
           crossed over an hour ago) stay out: +0.76% / +0.23% per trade, and they doubled the worst drop or more.
  TRIGGER  up >= 40% over the last 24 hours (checked every 5 minutes)
  ENTRY    (14 Dec 2026, the user's idea: WAIT FOR WEAKNESS) after a fresh crossing, watch the coin for 1 hour; short
           when a closed 5-minute candle ends 3%+ below the highest price since the crossing. No such drop within
           1 hour = no trade (about 1 pump in 6).
  STOP     10% above the pump's high since the crossing (about 13% above entry), never more than 30% above entry,
           placed on the exchange with the order.
           Test (5-min candles, after fees and funding), 2022-23 / 2024-26, vs shorting at once with a 30% stop:
           account +10.3% / +12.3% (was +9.6% / +12.6%), worst drop -1.7% / -4.1% (was -2.1% / -5.1%),
           trades losing more than 25%: 0.5% (was 7.4%). Same profit, far fewer disasters. Waiting for 5% or for
           2-6 hours, and pausing after a bad streak of trades (10/20/40 trades, 14/30 days), were all worse.
  EXIT     whichever comes first: the stop, or 5 hours after entry (closed at the market). 14 Dec 2026: 6h -> 5h at
           the user's request for a 4-6h window; after fees and funding 5h was +4.24%/+1.33% per trade (2022-23/2024-26)
           vs 6h +3.68%/+1.33%; 8h, 12h, 24h and 'close on a bounce after 4h' were not better. Small differences.
  SIZE     by PUMP SPEED since 15 Dec 2026: 4% of the account when the coin rose 10%+ in the last hour before entry,
           2% when slower (or when the speed cannot be read). Was a flat 3%. Fast pumps earned money every year 2022-26
           (90% range +2.1% to +4.9% per trade), slow ones about zero. 2022-23 / 2024-26: account +16.5% / +21.9% vs
           +13.8% / +16.8% flat, same average size, worst drop -1.4% / -3.1% vs -1.1% / -2.6%; every cut-off from 5% to
           15% worked. 22 other facts (volume, buyers' share, funding, hour, BTC...) did not help. A full stop costs
           about 0.3-0.6% of the account,
           and never more than 1% at risk
  LIMITS   no daily limit (13 Dec 2026: the 2/day cap halved profit, +1.9% vs +3.9%/yr, same -10% worst fall); one position per coin; the bot's halts apply
           (kill switch, 15% below peak, 5% lost today); total exposure within max_leverage
  ADDED 14 Dec 2026 (swing_scenarios.py; each one better in BOTH 2022-23 and 2024-26):
    FRESH    only a pump that crossed 40% in the last 30 minutes, after 6+ hours below the line. Re-shorting a coin
             that is still up after a 6-hour close averaged about zero; entries 30+ minutes late lost.
    MAX 4    at most 4 fade shorts open at once. Shorts opened while 5+ were already open lost -1.8% each
             (crowded pump days = a market-wide mania). A BTC long hedge did not help (correlation -0.08).
    BULL     paused in a STEADY BULL MARKET: BTC 50-day average above its 200-day AND BTC up 20%+ over 90 days.
             Fades lost 4 quarters in a row in the 2024 bull. Riding the pump (long) instead was a lottery:
             median trade -10%, all profit from 5 coins. Not used.
    Together, 2024-26: +1.85%/trade (was +0.43%), +5.4%/yr (was +3.8%), worst drop -3.1% (was -9.2%), every year positive.
  ALSO 14 Dec 2026: funding. Pumped coins usually have NEGATIVE funding (shorts pay): -0.46%/trade on average,
             so the expected result is +1.26%/trade (2024-26) after funding, not +1.85%. Skipping very negative
             funding did not help (those trades still won after paying it). SPREAD: no entry if the order book's
             bid-ask gap is over 2% (a broken book, not a tested idea). Every trade records pump speed, funding,
             spread and slippage for the review. SCORECARD: live trades vs the test, warning on the phone if clearly worse.
  WATCH ONLY: PANIC BOUNCE (coin -35% in 24h while BTC -7%): logged, never traded. 7 events since 2022, 5 won;
             the 2022 half of the test lost. Collecting evidence.
Test, 2022-2026 after costs: 58% winners, +0.57% price per trade (+0.019R), 4 of 5 years positive (2024 lost),
5 coins made 79% of the profit. A thin edge: PAPER/DEMO first, judged in the trade journal after 30-50 trades.
"""
import datetime as dt
import json
import time

import bingx
import db
import swingbot as sb
import swing_journal as journal

FADE_DEFAULTS = dict(fade_enabled=True, fade_pump=0.40, fade_stop=0.30, fade_hold_hours=5.0, fade_position_pct=0.03,
                     fade_max_risk=0.01, fade_max_per_day=0, fade_rank_from=0, fade_rank_to=200, fade_min_age_days=30,
                     fade_max_open=4, fade_fresh_minutes=30, fade_bull_pause=True, fade_max_spread=0.02,
                     fade_fast_rise=0.10, fade_position_fast=0.04, fade_position_slow=0.02,
                     fade_weak_drop=0.03, fade_weak_minutes=60, fade_stop_above_high=0.10)
_REGIME = {}
_INFO = {}                                          # per symbol: pump speed from the last fresh_cross
RULES_SINCE = 1797267274                               # 14 Dec 2026: wait-for-weakness entry (the scorecard counts from here)
WATCH_KEY = "swing_fade_watch"                         # coins that crossed 40% and are watched for weakness

SETUP = dict(
    thesis="{sym} is up {rise:.0f}% in 24 hours. After a jump this big, coins more often give some of it back "
           "over the next few hours than keep going.",
    assumption="Part of the pump reverses within a few hours. PLANNED CLOSE: {close}, {hold:g} hours after entry, at the market, "
               "win or lose (earlier only if the stop is hit). In the test the price was usually lowest about 3 hours in "
               "(half the trades reached +10% or more); about 2 of 3 trades won. No profit target and no partial close: "
               "closing half at +10/15/20% won more often but earned less (+1.4/1.7/1.7% vs +1.85% per trade, "
               "2024-26), because the big drops are what pay for the stopped trades. Only the total over many trades counts.",
    entry_reason="A fresh pump (the 24-hour rise passed 40% {waited} minutes before entry), then the first sign of weakness: "
                 "a 5-minute close {drop:.1f}% below the pump's high of {high:.6g}. Fewer than 4 fade shorts open, no steady bull market.",
    stop_reason="10% above the pump's high ({stop:.6g}, {stop_pct:.1f}% above entry). If the price goes 10% past the top, "
                "the pump is still running. Tighter than the old 30% stop: in the test the big losses nearly disappeared.",
    invalidation="Price 10% above the pump's high: the pump is still running.",
)


def cfg():
    c = sb.settings()
    for k, v in FADE_DEFAULTS.items():
        c.setdefault(k, v)
    return c


def meta(sym, con=None):
    m = sb.universe().get("meta", {}).get(sym)
    if m:
        return m
    r = (con or bingx.contracts())[sym]
    return dict(qp=int(r.get("quantityPrecision") or 4), pp=int(r.get("pricePrecision") or 4),
                min_qty=float(r.get("tradeMinQuantity") or 0), min_usdt=float(r.get("tradeMinUSDT") or 0),
                name=r.get("displayName") or sym)


def candidates(c, con=None, tic=None):
    """The coins (by volume rank) up at least fade_pump over 24h right now: [(symbol, rise, rank)]."""
    con, tic = con or bingx.contracts(), tic or bingx.tickers()
    now = time.time() * 1000
    ok = [s for s, r in con.items() if str(r.get("apiStateOpen")).lower() == "true" and r.get("status") == 1
          and s.endswith("-USDT") and not s.startswith("NC") and s.split("-")[0] not in sb.STABLES and not s[0].isdigit()]
    vol = {s: float((tic.get(s) or {}).get("quoteVolume") or 0) for s in ok}
    ranked = sorted(ok, key=lambda s: -vol[s])
    out = []
    for rank, s in enumerate(ranked[int(c["fade_rank_from"]):int(c["fade_rank_to"])], start=int(c["fade_rank_from"]) + 1):
        rise = float((tic.get(s) or {}).get("priceChangePercent") or 0) / 100
        age_days = (now - float(con[s].get("launchTime") or now)) / 86400e3
        if rise >= c["fade_pump"]:
            out.append(dict(symbol=s, rise=rise, rank=rank, age_days=round(age_days), too_new=age_days < c["fade_min_age_days"]))
    return sorted(out, key=lambda x: -x["rise"])


def market_regime():
    """Bitcoin's mood from daily closes up to yesterday (cached for an hour). steady_bull pauses the fade rule."""
    if _REGIME.get("ts", 0) > time.time() - 3600:
        return _REGIME["v"]
    try:
        rows = bingx.public("/openApi/swap/v3/quote/klines", symbol="BTC-USDT", interval="1d", limit=260) or []
        cl = [float(r["close"]) for r in sorted(rows, key=lambda r: int(r["time"]))][:-1]     # drop today's open bar
        if len(cl) < 200:
            raise ValueError(f"only {len(cl)} daily bars")
        ma50, ma200, r90 = sum(cl[-50:]) / 50, sum(cl[-200:]) / 200, cl[-1] / cl[-91] - 1
        v = dict(btc=cl[-1], ma50=round(ma50), ma200=round(ma200), r90=round(r90, 3), above200=cl[-1] > ma200,
                 steady_bull=ma50 > ma200 and r90 > 0.20, error=None)
    except Exception as e:
        v = dict(steady_bull=False, error=f"{type(e).__name__}: {e}")                    # unknown: keep the base rule
    _REGIME.update(ts=time.time() if not v.get("error") else time.time() - 3300, v=v)
    return v


def fresh_cross(sym, thr, minutes):
    """(fresh, minutes_since_cross). Fresh = the 24h rise crossed thr within the last `minutes`, after 6+ hours below
    it: the events the test traded. Uses 5-minute candles over the last ~33 hours."""
    now = time.time() * 1000
    rows = bingx.public("/openApi/swap/v3/quote/klines", symbol=sym, interval="5m", startTime=int(now - 33 * 3600e3),
                        limit=420) or []
    bars = sorted((int(r["time"]), float(r["close"])) for r in rows)
    if len(bars) < 300:
        return None, None
    import bisect
    times = [t for t, _ in bars]
    above = []
    for t, cl in bars:
        k = bisect.bisect_right(times, t - 86400e3) - 1
        if k >= 0 and t >= now - 7 * 3600e3:
            above.append((t, cl / bars[k][1] - 1 >= thr))
    if not above or not above[-1][1]:
        return False, None
    first = above[-1][0]                                   # the start of the current run above the line
    for t, a in reversed(above):
        if not a:
            break
        first = t
    gap_ok = all(not a for t, a in above if first - 6 * 3600e3 <= t < first)
    k4 = bisect.bisect_right(times, bars[-1][0] - 4 * 3600e3) - 1
    _INFO[sym] = dict(up4h=round(bars[-1][1] / bars[k4][1] - 1, 3) if k4 >= 0 else None, first=first)
    since = (now - first) / 60e3
    return bool(gap_ok and since <= minutes + 5), round(since)          # +5: the 5-minute candle's own length


def weakness(sym, first_ms, drop, minutes):
    """The entry signal, as tested: among the 5-minute candles AFTER the crossing candle, the first closed one that
    ends `drop` below the highest high so far, within `minutes`. Returns dict(signal, expired, high, drop, waited)."""
    now = time.time() * 1000
    rows = bingx.public("/openApi/swap/v3/quote/klines", symbol=sym, interval="5m", startTime=int(first_ms),
                        limit=40) or []
    bars = sorted((int(r["time"]), float(r["high"]), float(r["close"])) for r in rows)
    after = [b for b in bars if b[0] > first_ms]
    n = int(minutes // 5)
    closed = [b for b in after if b[0] + 300e3 <= now][:n]
    hh = 0.0
    for t, hi, cl in closed:
        hh = max(hh, hi)
        if cl <= hh * (1 - drop):
            high = max([hi for _, hi, _ in after] or [hh])
            return dict(signal=True, expired=False, high=high, drop=1 - cl / hh, waited=round((t + 300e3 - first_ms) / 60e3))
    high = max([hi for _, hi, _ in after] or [0.0]) or None
    return dict(signal=False, expired=len(closed) >= n or now - first_ms > (minutes + 15) * 60e3, high=high, drop=None,
                waited=round((now - first_ms) / 60e3))


def rise_1h(sym):
    """The coin's rise over the last hour, from the last CLOSED 5-minute candle to the one 12 candles earlier, as
    tested. None when it cannot be read (then the smaller position is used)."""
    now = time.time() * 1000
    try:
        rows = bingx.public("/openApi/swap/v3/quote/klines", symbol=sym, interval="5m", startTime=int(now - 100 * 60e3),
                            limit=30) or []
        cl = {int(r["time"]): float(r["close"]) for r in rows if int(r["time"]) + 300e3 <= now}
        last = max(cl)
        if now - last > 20 * 60e3:
            return None
        return cl[last] / cl[last - 3600000] - 1
    except Exception:
        return None


def _watch(data=None):
    if data is None:
        try:
            return json.loads(db.get_setting(WATCH_KEY) or "{}")
        except ValueError:
            return {}
    db.set_setting(WATCH_KEY, json.dumps(data))


def bounce_watch(c, con, tic):
    """WATCH ONLY: a coin down 35%+ in 24h while BTC is down 7%+ (the panic-bounce idea). Logged once per coin per day."""
    btc = float((tic.get("BTC-USDT") or {}).get("priceChangePercent") or 0) / 100
    if btc > -0.07:
        return []
    try:
        seen = json.loads(db.get_setting("swing_bounce_watch") or "{}")
    except ValueError:
        seen = {}
    ranked = sorted([s for s in con if s.endswith("-USDT")], key=lambda s: -float((tic.get(s) or {}).get("quoteVolume") or 0))
    out = []
    for rank, s in enumerate(ranked[:200], start=1):
        ch = float((tic.get(s) or {}).get("priceChangePercent") or 0) / 100
        if ch <= -0.35 and seen.get(s, 0) < time.time() - 86400:
            px = float((tic.get(s) or {}).get("lastPrice") or 0)
            seen[s] = time.time()
            out.append(s)
            sb.event("watch", s, f"PANIC BOUNCE (watch only, not traded): {s} {100 * ch:.0f}% in 24h while BTC "
                                  f"{100 * btc:.0f}%, price {px:.6g}, volume rank {rank}. Test: long, stop 25%, "
                                  f"close after 24h.", c["mode"])
    db.set_setting("swing_bounce_watch", json.dumps({k: v for k, v in seen.items() if v > time.time() - 3 * 86400}))
    return out


def book(sym):
    """Bid-ask spread and the funding rate right now (for the safety check and the journal)."""
    out = {}
    try:
        d = bingx.public("/openApi/swap/v2/quote/depth", symbol=sym, limit=5) or {}
        bid, ask = float(d["bids"][0][0]), float(d["asks"][0][0])
        out["spread"] = round((ask - bid) / ((ask + bid) / 2), 5)
    except Exception:
        out["spread"] = None
    try:
        p = bingx.public("/openApi/swap/v2/quote/premiumIndex", symbol=sym) or {}
        out.update(funding=float(p.get("lastFundingRate") or 0), funding_hours=p.get("fundingIntervalHours"))
    except Exception:
        pass
    return out


def scorecard(c):
    """Live fade trades (current rules) against the test: is the edge still there, or is it bad luck?"""
    exp = sb._expected("fade") or {}
    m0, sd = (exp.get("avg_move_recent_pct") or exp.get("avg_move_pct") or 0) / 100, (exp.get("sd_move_pct") or 15) / 100
    rows = sb._rows("SELECT pnl, notional FROM swing_positions WHERE kind='fade' AND status='closed' AND mode=? AND entry_ts>=?",
                    (c["mode"], RULES_SINCE))
    mv = [r["pnl"] / r["notional"] for r in rows if r["notional"]]
    n = len(mv)
    out = dict(n=n, expected_pct=round(100 * m0, 2), avg_pct=round(100 * sum(mv) / n, 2) if n else None,
               win_pct=round(100 * sum(1 for x in mv if x > 0) / n) if n else None, expected_win=exp.get("win"))
    if n < 10:
        out.update(state="early", text=f"{n} trades under the current rules: too early to judge (needs 10+, best 30-50).")
    else:
        z = (sum(mv) / n - m0) / (sd / n ** 0.5)
        out["z"] = round(z, 2)
        out["state"] = "warning" if z < -2 else "below" if z < -1 else "ok"
        out["text"] = {"warning": f"WARNING: {n} trades averaged {out['avg_pct']:+.2f}% vs {out['expected_pct']:+.2f}% expected. "
                                  f"That is worse than bad luck explains (z {z:.1f}): the edge may be gone. Review before trading on.",
                       "below": f"Below the test ({out['avg_pct']:+.2f}% vs {out['expected_pct']:+.2f}% per trade over {n} trades), "
                                f"but still within normal bad luck.",
                       "ok": f"In line with the test: {out['avg_pct']:+.2f}% vs {out['expected_pct']:+.2f}% per trade over {n} trades."}[out["state"]]
    prev = db.get_setting("swing_fade_score_state")
    if out["state"] == "warning" and prev != "warning":
        sb.event("warning", None, "FADE SCORECARD " + out["text"], c["mode"], push=True)
    if out["state"] != prev:
        db.set_setting("swing_fade_score_state", out["state"])
    return out


def opened_today(mode):
    day0 = dt.datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0).replace(tzinfo=dt.timezone.utc).timestamp()
    n = sb._rows("SELECT COUNT(*) AS n FROM swing_positions WHERE kind='fade' AND mode=? AND entry_ts>=?", (mode, day0))[0]["n"]
    n += sb._rows("SELECT COUNT(*) AS n FROM swing_pending WHERE kind='fade' AND ts>=? AND status IN ('waiting','approved')",
                  (day0,))[0]["n"] if mode == "live" else 0
    return n


def _klines(sym, since_ms):
    rows = bingx.public("/openApi/swap/v3/quote/klines", symbol=sym, interval="5m", startTime=int(since_ms), limit=100) or []
    out = [(int(r["time"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])) for r in rows]
    return sorted(out)


def manage(c, client=None):
    """Open fade shorts: stop (paper: from 5-minute highs; demo/live: the exchange's order), extremes for the
    journal, and the 6-hour time exit."""
    live_pos = None
    if client is not None:
        live_pos = {(x.get("symbol"), x.get("positionSide")) for x in client.positions()
                    if abs(float(x.get("positionAmt") or 0)) > 0}
    for p in [x for x in sb.open_positions(c["mode"]) if x["kind"] == "fade"]:
        try:
            if live_pos is not None and (p["symbol"], p["side"]) not in live_pos:
                sb._close(p, p["stop"], "exchange", c)             # the exchange's stop closed it
                continue
            bars = [b for b in _klines(p["symbol"], p["entry_ts"] * 1000) if b[0] >= int(p["entry_ts"] * 1000) - 300_000]
            closed = False
            for t, o, h, l, cl in bars:
                if c["mode"] == "paper" and h >= p["stop"]:          # a short's stop: the price rises to it
                    sb._close(p, max(o, p["stop"]), "gap" if o >= p["stop"] else "stop", c)
                    closed = True
                    break
                fav, adv = 1 - l / p["entry"], 1 - h / p["entry"]
                if fav > (p.get("mfe") or 0) or adv < (p.get("mae") or 0):
                    p["mfe"], p["mae"] = max(p.get("mfe") or 0, fav), min(p.get("mae") or 0, adv)
                    sb._exec("UPDATE swing_positions SET mfe=?, mae=? WHERE id=?", (p["mfe"], p["mae"], p["id"]))
            if closed:
                continue
            if time.time() >= p["entry_ts"] + c["fade_hold_hours"] * 3600:
                px = bingx.last_price(p["symbol"]) or (bars[-1][4] if bars else p["entry"])
                due = p["entry_ts"] + c["fade_hold_hours"] * 3600
                late = time.time() - due > 1800                      # the app was off: not the planned exit
                sb._close(p, px, "time_late" if late else "time", c, client)   # market close first...
                if client is not None and p.get("stop_order_id"):
                    try:
                        client.cancel(p["symbol"], p["stop_order_id"])   # ...then remove its stop order
                    except Exception:
                        pass
        except Exception as e:
            sb.event("error", p["symbol"], f"fade manage {p['symbol']}: {type(e).__name__}: {e}", c["mode"])


def run(snap=None):
    """One scan: manage open fade shorts, then open new ones. Called every 5 minutes by the server."""
    c = cfg()
    if not c.get("fade_enabled"):
        return dict(skipped="fade rule is off")
    client = bingx.Client(c["mode"]) if c["mode"] in ("demo", "live") else None
    manage(c, client)
    sb.reconcile(c, client)                                  # results as BingX booked them, not as assumed
    sb.ensure_stops(c, client)                               # every position must have its stop on BingX
    try:
        score = scorecard(c)
    except Exception as e:
        score = dict(state="error", text=f"scorecard: {type(e).__name__}: {e}")
    con, tic = bingx.contracts(), bingx.tickers()
    cands = candidates(c, con, tic)
    eq = sb.equity(c, client)
    stops = sb.halts(c, eq, snap)
    held = {p["symbol"] for p in sb.open_positions(c["mode"])}
    waiting = {p["symbol"] for p in sb._rows("SELECT symbol FROM swing_pending WHERE status='waiting'")}
    reg = market_regime()
    try:
        watch = bounce_watch(c, con, tic)
    except Exception as e:
        watch = []
        sb.event("error", None, f"bounce watch: {type(e).__name__}: {e}", c["mode"])
    opened, notes = [], []
    watch_list = _watch()
    for x in cands:
        sym = x["symbol"]
        if x["too_new"]:
            notes.append(f"{sym}: listed only {x['age_days']} days ago (the test covered coins with history)")
            continue
        if sym in held or sym in waiting or sym in watch_list:
            continue
        if stops:
            notes.append(f"{sym}: no new trades ({'; '.join(stops)})")
            continue
        if c["fade_bull_pause"] and reg.get("steady_bull"):
            notes.append(f"{sym}: paused, steady bull market (BTC 50-day above 200-day, {100 * reg['r90']:+.0f}% in 90 days): "
                         f"fades lost in the 2024 bull")
            continue
        n_open = sum(1 for p in sb.open_positions(c["mode"]) if p["kind"] == "fade")
        if c["fade_max_open"] and n_open >= c["fade_max_open"]:
            notes.append(f"{sym}: {n_open} fade shorts already open (max {c['fade_max_open']}): a crowded pump day")
            continue
        try:
            fresh, since = fresh_cross(sym, c["fade_pump"], c["fade_fresh_minutes"])
        except Exception as e:
            fresh, since = None, None
            sb.event("error", sym, f"fade fresh check {sym}: {type(e).__name__}: {e}", c["mode"])
        if fresh and sym in watch_list:
            continue
        if fresh:
            watch_list[sym] = dict(first=(_INFO.get(sym) or {}).get("first"), x=x, since=since, n_open=n_open,
                                   up4h=(_INFO.get(sym) or {}).get("up4h"), added=time.time())
            notes.append(f"{sym}: fresh pump, watching for weakness (a 5-min close {100 * c['fade_weak_drop']:.0f}% below "
                         f"its high, within {c['fade_weak_minutes']} min)")
            continue
        if not fresh:
            notes.append(f"{sym}: " + ("price history unavailable, skipped to be safe" if fresh is None else
                                       f"not a fresh pump (crossed 40% {since} min ago or was above it in the last 6 hours)"
                                       if since is not None else "not a fresh pump (was above 40% earlier)"))
            continue
    for sym, w in list(watch_list.items()):                    # the watched coins: open on the first weakness
        x, since, n_open = w["x"], w.get("since"), w.get("n_open")
        if sym in held or sym in waiting or not w.get("first"):
            watch_list.pop(sym, None)
            continue
        try:
            wk = weakness(sym, w["first"], c["fade_weak_drop"], c["fade_weak_minutes"])
        except Exception as e:
            sb.event("error", sym, f"fade weakness check {sym}: {type(e).__name__}: {e}", c["mode"])
            continue
        if not wk["signal"]:
            if wk["expired"]:
                watch_list.pop(sym, None)
                sb.event("watch", sym, f"{sym}: no sign of weakness within {c['fade_weak_minutes']} min of the pump "
                                       f"(high {wk['high']}): not traded", c["mode"])
            else:
                notes.append(f"{sym}: watching for weakness ({wk['waited']} of {c['fade_weak_minutes']} min, high {wk['high']})")
            continue
        watch_list.pop(sym, None)                               # one decision per pump
        if stops:
            notes.append(f"{sym}: weakness, but no new trades ({'; '.join(stops)})")
            continue
        if c["fade_bull_pause"] and reg.get("steady_bull"):
            continue
        n_open = sum(1 for p in sb.open_positions(c["mode"]) if p["kind"] == "fade")
        if c["fade_max_open"] and n_open >= c["fade_max_open"]:
            notes.append(f"{sym}: weakness, but {n_open} fade shorts already open (max {c['fade_max_open']})")
            continue
        bk = book(sym)
        if bk.get("spread") is not None and bk["spread"] > c["fade_max_spread"]:
            notes.append(f"{sym}: order book too thin (bid-ask gap {100 * bk['spread']:.1f}%), skipped")
            continue
        _INFO[sym] = dict(up4h=w.get("up4h"))
        if c["fade_max_per_day"] and opened_today(c["mode"]) >= c["fade_max_per_day"]:      # 0 = no limit
            notes.append(f"{sym}: today's limit of {c['fade_max_per_day']} fade shorts is used")
            continue
        try:
            m = meta(sym, con)
            price = bingx.last_price(sym)
            high = max(wk["high"] or price, price)
            stop_pct = min(c["fade_stop"], high * (1 + c["fade_stop_above_high"]) / price - 1)
            used = sum(p["notional"] for p in sb.open_positions(c["mode"]))
            r1 = rise_1h(sym)
            fast = r1 is not None and r1 >= c["fade_fast_rise"]
            size = c["fade_position_fast"] if fast else c["fade_position_slow"]
            notional = min(eq * size, eq * c["fade_max_risk"] / stop_pct, eq * c["max_leverage"] - used)
            qty = sb._round_down(notional / price, m["qp"])
            if qty < m["min_qty"] or qty * price < m["min_usdt"]:
                notes.append(f"{sym}: below BingX's minimum order size")
                continue
            notional = qty * price
            risk_usd = notional * stop_pct
            due = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=float(c["fade_hold_hours"]))
            f = dict(sym=sym.replace("-USDT", ""), rise=100 * x["rise"],
                     close=f"{due:%d %b %H:%M} UTC ({due + dt.timedelta(hours=3):%H:%M} Turkey time)",
                     hold=float(c["fade_hold_hours"]), waited=wk["waited"], drop=100 * wk["drop"], high=high,
                     stop=price * (1 + stop_pct), stop_pct=100 * stop_pct)
            sig = dict(side="SHORT", kind="fade", setup="fade", stop_pct=stop_pct,
                       why=f"up {100 * x['rise']:.0f}% in 24h (volume rank {x['rank']}): fade the pump. "
                           + (f"{'FAST' if fast else 'Slow'} pump ({100 * r1:+.0f}% in the last hour)" if r1 is not None else
                              "Pump speed unknown") + f": {100 * size:g}% position",
                       expected=sb._expected("fade"), time_limit_h=c["fade_hold_hours"],
                       exits=[f"STOP at {price * (1 + stop_pct):.6g} ({stop_pct:.1%} above entry, 10% above the pump's high): "
                              f"a full planned loss of ${risk_usd:,.0f} (1R).",
                              f"TIME: closed at the market at {f['close']}, {c['fade_hold_hours']:g} hours after entry, "
                              f"win or lose.",
                              "No profit target, no partial close, no moving stop: all tested (swing_scenarios, 14 Dec "
                              "re-test: closing at +1/2/3% won 76-92% of trades but lost money on average), all earned "
                              "less than holding to the time limit."],
                       **{k: v.format(**f) for k, v in SETUP.items()})
            plan = journal.make_plan(sym, "crypto", sig, price, notional, risk_usd, eq, c)
            plan["context"] = dict(rise_24h=round(x["rise"], 3), volume_rank=x["rank"], listed_days=x["age_days"],
                                   minutes_since_cross=since, fade_open_before=n_open, btc_above_200d=reg.get("above200"),
                                   btc_90d=reg.get("r90"), up_last_4h=(_INFO.get(sym) or {}).get("up4h"),
                                   spread=bk.get("spread"), funding=bk.get("funding"), funding_hours=bk.get("funding_hours"),
                                   entry="weakness", minutes_waited=wk["waited"], pump_high=high, drop_from_high=round(wk["drop"], 4),
                                   stop_pct=round(stop_pct, 4), rise_1h=None if r1 is None else round(r1, 4), fast=fast,
                                   position_pct=size)
            if c["mode"] == "live":                                  # real money waits for the user's APPROVE
                sb._exec("INSERT INTO swing_pending(ts,symbol,cls,kind,side,qty,ref_price,stop_pct,atr_pct,risk_usd,"
                         "notional,status,note,plan) VALUES (?,?,?,?,?,?,?,?,?,?,?,'waiting',?,?)",
                         (time.time(), sym, "crypto", "fade", "SHORT", qty, price, stop_pct, None, risk_usd,
                          notional, sig["why"], json.dumps(plan)))
                sb.event("proposal", sym, f"APPROVAL NEEDED (fade, decide within minutes): SHORT {sym} at about "
                                          f"{price:.6g}, stop {stop_pct:.0%} above, ${risk_usd:,.0f} at risk.", c["mode"], push=True)
            else:
                sb._open(sym, "crypto", sig, price, qty, notional, risk_usd, None, c, client, plan=plan, meta=m)
            opened.append(sym)
            held.add(sym)
        except Exception as e:
            sb.event("error", sym, f"fade {sym}: {type(e).__name__}: {e}", c["mode"])
    _watch(watch_list)
    last = dict(ts=time.time(), mode=c["mode"], candidates=cands[:10], opened=opened, notes=notes[:10],
                today=opened_today(c["mode"]), max_per_day=c["fade_max_per_day"], halts=stops, regime=reg,
                open_now=sum(1 for p in sb.open_positions(c["mode"]) if p["kind"] == "fade"), max_open=c["fade_max_open"],
                bounce_watch=watch, score=score,
                watching=[dict(symbol=k, since=round((time.time() * 1000 - v["first"]) / 60e3) if v.get("first") else None)
                          for k, v in watch_list.items()])
    db.set_setting("swing_fade_last", json.dumps(last))
    return last


def status():
    c = cfg()
    try:
        last = json.loads(db.get_setting("swing_fade_last") or "{}")
    except ValueError:
        last = {}
    return dict(enabled=bool(c["fade_enabled"]), rules={k: c[k] for k in FADE_DEFAULTS}, last=last,
                expected=sb._expected("fade"))
