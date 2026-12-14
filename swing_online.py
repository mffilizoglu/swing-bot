"""The swing bot, online (GitHub Actions). One job runs for about 5h40m, checking every 2 minutes, then saves
its records and starts the next job (.github/workflows/bot.yml).

  every 2 min   FADE THE PUMP scan (swing_fade_live.run): new shorts, 30% stops, 6-hour closes
  once a day    the trend rule (swingbot.run_daily) after 00:10 UTC
  records       state/swing.db, stored in the repository ENCRYPTED (state/swing.db.enc, key = secret STATE_KEY)

Secrets (GitHub > Settings > Secrets and variables > Actions): BINGX_API_KEY, BINGX_SECRET_KEY, STATE_KEY,
optional NTFY_TOPIC (phone alerts via the ntfy app), optional DASH_PASSWORD (the phone page: branch phone-page on GitHub Pages, every 3 min). Variable BOT_MODE: paper or demo (default demo).
LIVE is refused here on purpose: real-money trades need the user's APPROVE, which only the local app offers.
The public log prints no trades, balances or keys; details are in the encrypted records and the phone alerts.
"""
import datetime as dt
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).parent
STATE = HERE / "state" / "swing.db"
ENC = HERE / "state" / "swing.db.enc"
os.environ["COMPASS_DB"] = str(STATE)                 # before db is imported

import db                                               # noqa: E402
import swingbot                                         # noqa: E402
import swing_fade_live                                  # noqa: E402

INTERVAL = int(os.environ.get("SCAN_SECONDS", 120))
RUN_MINUTES = float(os.environ.get("RUN_MINUTES", 340))
PAGE_SECONDS = int(os.environ.get("PAGE_SECONDS", 180))         # the phone page (branch phone-page)
SAVE_SECONDS = 1800                                             # records at least this often, and at every real change


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), msg, flush=True)


def setup():
    for k in ("BINGX_API_KEY", "BINGX_SECRET_KEY", "STATE_KEY"):
        if not os.environ.get(k):
            log(f"missing secret {k}: add it under Settings > Secrets and variables > Actions")
            sys.exit(2)
    mode = (os.environ.get("BOT_MODE") or "demo").strip().lower()
    if mode not in ("paper", "demo"):
        log("BOT_MODE must be paper or demo; LIVE is only allowed from the local app (every trade needs APPROVE)")
        sys.exit(2)
    db.set_setting("swing_mode", mode)
    topic = os.environ.get("NTFY_TOPIC")
    db.set_setting("alerts_cfg", json.dumps(dict(enabled=bool(topic), topic=topic or "")))
    caps = json.loads((HERE / "stock_caps.json").read_text())          # which stocks are big enough
    db.all_cached_fundamentals = lambda **k: {t: {"market_cap": v} for t, v in caps.items() if v}
    swingbot.db.all_cached_fundamentals = db.all_cached_fundamentals
    return mode


def signature():
    """Changes when anything worth keeping changed (not the every-scan bookkeeping)."""
    c = sqlite3.connect(STATE)
    try:
        parts = []
        for sql in ("SELECT id,status,stop,exit,pnl FROM swing_positions",       # not mfe/mae: they move every scan
                    "SELECT id,status FROM swing_pending", "SELECT id,review,note FROM swing_journal",
                    "SELECT MAX(id) FROM swing_events"):
            try:
                parts.append(c.execute(sql).fetchall())
            except sqlite3.Error:
                parts.append(None)
    finally:
        c.close()
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def save(reason):
    tmp = STATE.with_suffix(".copy")
    src, dst = sqlite3.connect(STATE), sqlite3.connect(tmp)
    try:
        src.backup(dst)                                                 # a consistent copy
    finally:
        dst.close()
        src.close()
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt", "-pass", "env:STATE_KEY",
                    "-in", str(tmp), "-out", str(ENC)], check=True)
    tmp.unlink()
    subprocess.run(["git", "add", str(ENC)], check=True, cwd=HERE)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=HERE).returncode == 0:
        return
    subprocess.run(["git", "commit", "-q", "-m", f"records: {reason}"], check=True, cwd=HERE)
    for _ in range(3):
        if subprocess.run(["git", "push", "-q"], cwd=HERE).returncode == 0:
            return
        subprocess.run(["git", "pull", "-q", "--rebase"], cwd=HERE)
    log("could not push the records (will retry at the next save)")


def main():
    mode = setup()
    if mode == "demo":                                   # can GitHub's server reach the demo account?
        import bingx
        t = bingx.test_connection("demo")
        if not t.get("ok"):
            log(f"BingX connection FAILED: {t.get('error')}  (an IP limit on the API key is the usual cause)")
            sys.exit(3)
        log(f"BingX demo connected; hedge mode {'on' if t.get('hedge_mode') else 'OFF (needed for shorts)'}")
    log(f"bot started, mode {mode.upper()}, checking every {INTERVAL}s for {RUN_MINUTES:.0f} minutes")
    end = time.time() + RUN_MINUTES * 60
    last_sig, last_save, scans, errors, last_page = signature(), time.time(), 0, 0, 0.0
    while time.time() < end:
        t0 = time.time()
        try:
            c = swingbot.settings()
            swingbot.intraday_paper_stops(c)
            now = dt.datetime.utcnow()
            if now.hour > 0 or now.minute >= 10:
                swingbot.run_daily(None)                # once a day; skips itself after that
            swing_fade_live.run()
            scans += 1
        except Exception as e:
            errors += 1
            log(f"scan error: {type(e).__name__}")       # no details in the public log
            if os.environ.get("DEBUG_TRACE"):
                traceback.print_exc()
        sig = signature()
        if sig != last_sig or time.time() - last_save > SAVE_SECONDS:
            try:
                save("trade activity" if sig != last_sig else "regular")
                last_sig, last_save = sig, time.time()
            except Exception as e:
                log(f"save error: {type(e).__name__}")
        if time.time() - last_page > PAGE_SECONDS:
            last_page = time.time()
            try:
                import dashboard
                dashboard.publish()
            except Exception as e:
                log(f"phone page error: {type(e).__name__}")
        if scans and scans % 30 == 0:
            log(f"alive: {scans} scans, {errors} errors")
        time.sleep(max(5, INTERVAL - (time.time() - t0)))
    save("end of run")
    log(f"run finished: {scans} scans, {errors} errors")


if __name__ == "__main__":
    main()
