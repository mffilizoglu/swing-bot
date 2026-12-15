"""The SWING BOT trade journal (13 Dec 2026).

Every position gets a written PLAN before the order goes in:
  why we trade it (the setup and the thesis), what we assume, why this entry, why this stop, every way
  the trade can end, what it risks, and what this setup did in the tests (so the result can be judged).
Every closed position gets a REVIEW:
  did we stick to the plan, the result in R (multiples of the risk), the best and worst points it reached,
  how much of the best move we kept, better / as planned / worse than the plan, and WHY - a lesson tag.
And a SCORECARD over all trades, to keep us honest:
  live results against the tests (with the range luck alone allows for the number of trades so far),
  losing streaks against what is normal for the win rate, plan adherence, and results by setup,
  direction and market type. One trade is one of a thousand; the scorecard is what we judge.
"""
import json
import math
import time

import db

LESSONS = {
    "planned_loss": "Planned loss: the market reached the price where the plan said the idea was wrong.",
    "no_followthrough": "No follow-through: it went against us almost at once. Many of these = entries too late or in chop.",
    "time_exit": "Time rule: it did not move our way in time, so it was closed small before it could become a full loss.",
    "scratch": "Scratch: the stop had been raised to break-even, then the market came back.",
    "gave_back": "Gave back: it was well in profit but the raised stop locked in little of it. Many of these = trail too loose.",
    "small_win": "Win, smaller than the setup's average winner.",
    "big_win": "Big win: the trend ran as hoped. These pay for the planned losses.",
    "gap": "Gap: the price jumped past the stop, so the loss was bigger than planned.",
    "off_plan": "Off plan: closed by hand or by an outside event, not by the plan's rules.",
}


def _ensure():
    with db.conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS swing_journal (id INTEGER PRIMARY KEY AUTOINCREMENT, pos_id INTEGER, "
                  "mode TEXT, symbol TEXT, side TEXT, setup TEXT, opened_ts REAL, plan TEXT, closed_ts REAL, "
                  "review TEXT, note TEXT)")


def _rows(sql, args=()):
    _ensure()
    with db.conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


def _exec(sql, args=()):
    _ensure()
    with db.conn() as c:
        return c.execute(sql, args).lastrowid


def _px(entry, side, gain):
    return entry * (1 + gain) if side == "LONG" else entry * (1 - gain)


# ================================================================ before the order
def make_plan(sym, cls, sig, price, notional, risk_usd, equity, c, ind=None):
    """Written before the order. `sig` carries the setup's own words: setup, thesis, assumption,
    entry_reason, exits (list), invalidation, expected (test statistics), time_limit_h."""
    side, sp = sig["side"], sig["stop_pct"]
    stop = _px(price, side, -sp)
    ladder = [] if sig.get("kind") == "blowoff" else [
        f"at {trig:+.0%} the stop moves to {st:+.0%} ({_px(price, side, st):.6g})" for trig, st in c.get("ladder", [])]
    exits = list(sig.get("exits") or [])
    if not exits:
        exits = [f"STOP at {stop:.6g} ({sp:.1%} away): a full planned loss of ${risk_usd:,.0f} (1R)."]
        if ladder:
            exits.append("RAISED STOP as it works: " + "; ".join(ladder) + f"; then {c.get('ladder_step', 0.05):.0%} below each further step.")
        if sig.get("time_limit_h"):
            exits.append(f"TIME: closed if not in profit after {sig['time_limit_h']} hours.")
        exits.append("No profit target: a winner runs until the raised stop is hit.")
    return dict(
        setup=sig.get("setup") or sig.get("kind") or "trend", side=side, symbol=sym, cls=cls,
        written=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        thesis=sig.get("thesis") or sig.get("why") or "",
        assumption=sig.get("assumption") or (
            "The move that just started continues for a while in the same direction as the bigger trend. "
            "We do not know which trades will work: most lose a little, a few win a lot."),
        entry=dict(price=price, reason=sig.get("entry_reason") or sig.get("why") or ""),
        stop=dict(price=stop, pct=sp, reason=sig.get("stop_reason") or (
            f"{sp:.1%} away = about {c.get('stop_atr_mult', 2):g}x this market's normal daily move, so ordinary noise "
            f"should not reach it; if the price gets there, the trend idea is wrong for now.")),
        invalidation=sig.get("invalidation") or f"Price at {stop:.6g} or worse.",
        exits=exits,
        risk=dict(usd=round(risk_usd, 2), pct_account=round(100 * risk_usd / equity, 2) if equity else None,
                  notional=round(notional, 2), leverage=round(notional / equity, 2) if equity else None),
        expected=sig.get("expected"),
        context={k: ind[k] for k in ("atr_pct", "above200", "stretch") if ind and k in ind} if ind else {},
    )


def record_open(pos_id, mode, plan, entry_price=None, stop_price=None):
    if entry_price:                                   # the real fill, if it differs from the planned price
        plan["entry"]["filled"] = entry_price
        if stop_price:
            plan["stop"]["placed"] = stop_price
    return _exec("INSERT INTO swing_journal(pos_id,mode,symbol,side,setup,opened_ts,plan) VALUES (?,?,?,?,?,?,?)",
                 (pos_id, mode, plan["symbol"], plan["side"], plan["setup"], time.time(), json.dumps(plan)))


# ================================================================ after the close
def review(p, exit_price, reason, pnl, plan=None, now=None):
    """p: the position row (entry, side, init_stop_pct, best_gain, mfe, mae, stop_gain, entry_ts)."""
    now = now or time.time()
    sign = 1 if p["side"] == "LONG" else -1
    sd = p.get("init_stop_pct") or 0.03
    move = sign * (exit_price / p["entry"] - 1)
    r = (pnl / p["risk_usd"]) if p.get("risk_usd") else move / sd
    mfe = max(p.get("mfe") or 0, p.get("best_gain") or 0) / sd
    mae = (p.get("mae") or 0) / sd
    hours = (now - (p.get("entry_ts") or now)) / 3600
    planned = reason in ("stop", "gap", "exchange", "time", "trail", "target")
    exp = (plan or {}).get("expected") or {}
    avg_win_r = exp.get("avg_win_r") or 2.5
    slip_r = None
    if reason in ("stop", "gap", "exchange"):
        planned_gain = p.get("stop_gain") if p.get("stop_gain") is not None else -sd
        slip_r = round((move - planned_gain) / sd, 2)
    if not planned:
        tag, verdict = "off_plan", "OFF PLAN"
    elif reason == "gap" and r < -1.15:
        tag, verdict = "gap", "WORSE THAN PLANNED"
    elif reason == "time":
        tag, verdict = "time_exit", "AS PLANNED"
    elif r <= -0.5:
        tag = "no_followthrough" if mfe < 0.3 else "planned_loss"
        verdict = "AS PLANNED" if r >= -1.15 else "WORSE THAN PLANNED"
    elif r < 0.25:
        tag = "gave_back" if mfe >= 1.5 else "scratch"
        verdict = "WORSE THAN HOPED" if tag == "gave_back" else "AS PLANNED"
    elif mfe >= 2 and r < 0.4 * mfe:
        tag, verdict = "gave_back", "WORKED, BUT GAVE BACK"
    elif r >= avg_win_r:
        tag, verdict = "big_win", "BETTER THAN AVERAGE"
    else:
        tag, verdict = "small_win", "WORKED"
    why = LESSONS[tag]
    if tag in ("planned_loss", "no_followthrough"):
        why += f" It went {mfe:.1f}R our way at best before turning."
    if tag in ("gave_back", "small_win", "big_win"):
        why += f" Best point +{mfe:.1f}R, kept {r:+.1f}R ({(r / mfe if mfe > 0 else 0):.0%} of it)."
    return dict(exit=dict(price=exit_price, reason=reason, at=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))),
                result=dict(pct=round(100 * move, 2), usd=round(pnl, 2), r=round(r, 2)),
                hours=round(hours, 1), mfe_r=round(mfe, 2), mae_r=round(mae, 2), slippage_r=slip_r,
                followed_plan=planned, verdict=verdict, tag=tag, why=why)


def record_close(p, exit_price, reason, pnl, now=None):
    now = now or time.time()
    j = (_rows("SELECT * FROM swing_journal WHERE pos_id=? ORDER BY id DESC LIMIT 1", (p["id"],)) or [None])[0]
    plan = json.loads(j["plan"]) if j and j.get("plan") else None
    rv = review(p, exit_price, reason, pnl, plan, now)
    if j:
        _exec("UPDATE swing_journal SET closed_ts=?, review=? WHERE id=?", (now, json.dumps(rv), j["id"]))
    else:                                             # a position from before the journal existed
        _exec("INSERT INTO swing_journal(pos_id,mode,symbol,side,setup,opened_ts,plan,closed_ts,review) VALUES (?,?,?,?,?,?,?,?,?)",
              (p["id"], p["mode"], p["symbol"], p["side"], p.get("kind") or "trend", p.get("entry_ts"), None,
               now, json.dumps(rv)))
    return rv


def set_note(jid, text):
    _exec("UPDATE swing_journal SET note=? WHERE id=?", ((text or "")[:2000], int(jid)))
    return dict(ok=True)


def entries(mode, limit=40):
    out = []
    for j in _rows("SELECT * FROM swing_journal WHERE mode=? ORDER BY id DESC LIMIT ?", (mode, limit)):
        j["plan"] = json.loads(j["plan"]) if j.get("plan") else None
        j["review"] = json.loads(j["review"]) if j.get("review") else None
        out.append(j)
    return out


# ================================================================ the scorecard
def _normal_streak(win, n):
    """The longest losing streak that is normal in n trades at this win rate (about 50% chance to see it)."""
    q = 1 - win
    if q <= 0 or q >= 1 or n < 2:
        return None
    return max(1, round(math.log(n * win) / math.log(1 / q)))


def scorecard(mode):
    rows = [j for j in entries(mode, 100000) if j["review"]]
    rows.reverse()                                    # oldest first
    n = len(rows)
    out = dict(n=n)
    if not n:
        return out
    R = [j["review"]["result"]["r"] for j in rows]
    wins = [x for x in R if x > 0]
    out.update(win=round(100 * len(wins) / n, 1), avg_r=round(sum(R) / n, 2), total_r=round(sum(R), 1),
               avg_win_r=round(sum(wins) / len(wins), 2) if wins else None,
               avg_loss_r=round(sum(x for x in R if x <= 0) / max(1, n - len(wins)), 2),
               followed=round(100 * sum(1 for j in rows if j["review"]["followed_plan"]) / n),
               off_plan=sum(1 for j in rows if not j["review"]["followed_plan"]))
    streak = cur = 0
    for x in R:
        cur = cur + 1 if x <= 0 else 0
        streak = max(streak, cur)
    out["losing_streak_now"], out["losing_streak_max"] = cur, streak
    # what the tests promised, for the setups actually traded
    exp = [j["plan"]["expected"] for j in rows if j.get("plan") and j["plan"].get("expected")]
    if exp:
        e_r = sum(e["exp_r"] for e in exp) / len(exp)
        p = sum(e["win"] for e in exp) / len(exp) / 100
        w, l = sum(e["avg_win_r"] for e in exp) / len(exp), sum(e["avg_loss_r"] for e in exp) / len(exp)
        sd = math.sqrt(max(1e-9, p * w * w + (1 - p) * l * l - e_r * e_r))
        band = 1.96 * sd / math.sqrt(n)
        out["tested"] = dict(win=round(100 * p, 1), exp_r=round(e_r, 2), low=round(e_r - band, 2), high=round(e_r + band, 2),
                             normal_streak=_normal_streak(p, max(n, 100)))
        if n < 30:
            out["judgement"] = (f"TOO EARLY: {n} trades. Luck alone can move the average anywhere between "
                                f"{e_r - band:+.2f}R and {e_r + band:+.2f}R per trade now; about 30 trades are needed.")
        elif out["avg_r"] < e_r - band:
            out["judgement"] = ("WORSE THAN THE TESTS, beyond what luck explains. Read the lesson counts below before "
                                "changing anything; consider the kill switch.")
        elif out["avg_r"] > e_r + band:
            out["judgement"] = "BETTER THAN THE TESTS. Probably partly luck: do not raise the risk because of it."
        else:
            out["judgement"] = "IN LINE WITH THE TESTS. Losses inside this range are the cost of the winners."
    else:
        out["judgement"] = "No test figures recorded for these setups yet."
    groups = {}
    for j in rows:
        for key in (("setup", j["setup"]), ("side", j["side"]), ("market", (j.get("plan") or {}).get("cls") or "?")):
            g = groups.setdefault(key, [])
            g.append(j["review"]["result"]["r"])
    out["by"] = [dict(group=k[0], name=k[1], n=len(v), win=round(100 * sum(1 for x in v if x > 0) / len(v)),
                      avg_r=round(sum(v) / len(v), 2)) for k, v in sorted(groups.items())]
    tags = {}
    for j in rows:
        tags[j["review"]["tag"]] = tags.get(j["review"]["tag"], 0) + 1
    out["lessons"] = [dict(tag=t, n=k, pct=round(100 * k / n), text=LESSONS[t]) for t, k in sorted(tags.items(), key=lambda x: -x[1])]
    return out
