"""SQLite persistence layer for Market Compass.

Everything the platform learns is stored here so history accumulates
across months and years. The file lives next to the code (compass.db).
"""
import json
import os
import sqlite3
import time
from pathlib import Path

# COMPASS_DB lets a test run use a copy, so test clicks never touch real records
DB_PATH = Path(os.environ.get("COMPASS_DB") or (Path(__file__).parent / "compass.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS pulse_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    headline REAL,
    payload TEXT            -- full JSON snapshot of every metric that run
);
CREATE TABLE IF NOT EXISTS metric_history (
    ts REAL NOT NULL,
    metric TEXT NOT NULL,
    raw REAL,
    score REAL,
    band TEXT
);
CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY,
    bucket TEXT,             -- fortress | frontier | picks_shovels | unsorted
    thesis TEXT,
    bear_case TEXT,
    kill_criteria TEXT,
    added_ts REAL,
    active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    trade_date TEXT NOT NULL,   -- YYYY-MM-DD
    side TEXT NOT NULL,         -- BUY | SELL
    shares REAL NOT NULL,
    price REAL NOT NULL,
    fees REAL DEFAULT 0,
    note TEXT
);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    ticker TEXT,
    action TEXT,             -- BUY / SELL / ADD_WATCH / REVIEW / NOTE
    reasoning TEXT
);
CREATE TABLE IF NOT EXISTS filings_seen (
    accession TEXT PRIMARY KEY,
    ticker TEXT,
    form TEXT,
    filed TEXT,
    title TEXT,
    url TEXT,
    ts_seen REAL
);
CREATE TABLE IF NOT EXISTS snapshots (
    ts REAL NOT NULL,
    ticker TEXT NOT NULL,
    shares REAL,
    price REAL,
    value REAL
);
CREATE TABLE IF NOT EXISTS fundamentals_cache (
    ticker TEXT PRIMARY KEY,
    fetched_ts REAL,
    payload TEXT             -- JSON of key stats used by the screener
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS baselines (
    ticker TEXT PRIMARY KEY,
    ts REAL,
    payload TEXT            -- checklist state when you bought / first health check
);
CREATE TABLE IF NOT EXISTS alerts_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL,
    kind TEXT,
    message TEXT
);
"""


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)   # sweep stages now write concurrently
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


# ---------- settings ----------
def get_setting(key, default=None):
    with conn() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with conn() as c:
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


# ---------- pulse ----------
def save_pulse_run(headline, payload: dict):
    now = time.time()
    with conn() as c:
        c.execute(
            "INSERT INTO pulse_runs(ts, headline, payload) VALUES(?,?,?)",
            (now, headline, json.dumps(payload)),
        )
        for m in payload.get("metrics", []):
            c.execute(
                "INSERT INTO metric_history(ts, metric, raw, score, band) VALUES(?,?,?,?,?)",
                (now, m["key"], m.get("raw"), m.get("score"), m.get("band")),
            )


def last_pulse_run():
    with conn() as c:
        row = c.execute(
            "SELECT * FROM pulse_runs ORDER BY ts DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


def pulse_history(limit=500):
    with conn() as c:
        rows = c.execute(
            "SELECT ts, headline FROM pulse_runs ORDER BY ts ASC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def metric_series(metric, limit=1000):
    with conn() as c:
        rows = c.execute(
            "SELECT ts, raw, score, band FROM metric_history WHERE metric=? "
            "ORDER BY ts ASC LIMIT ?",
            (metric, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- watchlist ----------
def add_watch(ticker, bucket, thesis, bear_case, kill_criteria):
    with conn() as c:
        c.execute(
            "INSERT INTO watchlist(ticker,bucket,thesis,bear_case,kill_criteria,added_ts,active) "
            "VALUES(?,?,?,?,?,?,1) ON CONFLICT(ticker) DO UPDATE SET "
            "bucket=excluded.bucket, thesis=excluded.thesis, bear_case=excluded.bear_case, "
            "kill_criteria=excluded.kill_criteria, active=1",
            (ticker.upper(), bucket, thesis, bear_case, kill_criteria, time.time()),
        )


def remove_watch(ticker):
    with conn() as c:
        c.execute("UPDATE watchlist SET active=0 WHERE ticker=?", (ticker.upper(),))


def get_watchlist(active_only=True):
    q = "SELECT * FROM watchlist" + (" WHERE active=1" if active_only else "")
    with conn() as c:
        return [dict(r) for r in c.execute(q).fetchall()]


# ---------- transactions / portfolio ----------
def add_transaction(ticker, trade_date, side, shares, price, fees=0.0, note=""):
    with conn() as c:
        c.execute(
            "INSERT INTO transactions(ticker,trade_date,side,shares,price,fees,note) "
            "VALUES(?,?,?,?,?,?,?)",
            (ticker.upper(), trade_date, side.upper(), shares, price, fees, note),
        )


def get_transactions():
    with conn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM transactions ORDER BY trade_date ASC, id ASC"
            ).fetchall()
        ]


def delete_transaction(txn_id):
    with conn() as c:
        c.execute("DELETE FROM transactions WHERE id=?", (txn_id,))


def save_snapshot(rows):
    now = time.time()
    with conn() as c:
        for r in rows:
            c.execute(
                "INSERT INTO snapshots(ts,ticker,shares,price,value) VALUES(?,?,?,?,?)",
                (now, r["ticker"], r["shares"], r["price"], r["value"]),
            )


def snapshot_history():
    with conn() as c:
        rows = c.execute(
            "SELECT ts, SUM(value) AS total FROM snapshots GROUP BY ts ORDER BY ts ASC"
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- journal ----------
def add_journal(ticker, action, reasoning):
    with conn() as c:
        c.execute(
            "INSERT INTO journal(ts,ticker,action,reasoning) VALUES(?,?,?,?)",
            (time.time(), (ticker or "").upper(), action, reasoning),
        )


def get_journal(ticker=None, limit=200):
    with conn() as c:
        if ticker:
            rows = c.execute(
                "SELECT * FROM journal WHERE ticker=? ORDER BY ts DESC LIMIT ?",
                (ticker.upper(), limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM journal ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


# ---------- filings ----------
def filing_seen(accession):
    with conn() as c:
        return (
            c.execute(
                "SELECT 1 FROM filings_seen WHERE accession=?", (accession,)
            ).fetchone()
            is not None
        )


def mark_filing(accession, ticker, form, filed, title, url):
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO filings_seen(accession,ticker,form,filed,title,url,ts_seen) "
            "VALUES(?,?,?,?,?,?,?)",
            (accession, ticker, form, filed, title, url, time.time()),
        )


def recent_filings(limit=50):
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM filings_seen ORDER BY filed DESC, ts_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- fundamentals cache ----------
def _stale_shape(payload):
    """True when a cached row was written by a code path that no longer exists.

    ETFs and funds were cached by the old company-only fetcher, which produced a
    row with no sector, no ratios and no fund fields either — an empty husk that
    every screen skipped in silence. Rows like that must be refetched so they go
    through the fund path, not served from cache forever.
    """
    if payload.get("is_fund"):
        return False
    # All three must be absent. A loss-making company has no P/E and an obscure
    # listing may have no sector, but every real company reports revenue — so
    # requiring all three keeps this rule off legitimate rows.
    return (payload.get("sector") is None and payload.get("pe") is None
            and payload.get("revenue") is None)


DURATION_TTL_DAYS = 30       # a fund's rate sensitivity drifts slowly; remeasure monthly


def cache_fundamentals(ticker, payload: dict):
    # Measured duration costs ~4s of network per holding and is not part of a
    # normal fundamentals fetch, so carry it across a refresh rather than
    # letting every sweep pay for it again. It still expires, because a fund's
    # sensitivity moves as its holdings roll.
    if payload.get("duration") is None:
        prev = None
        with conn() as c:
            row = c.execute("SELECT payload FROM fundamentals_cache WHERE ticker=?",
                            (ticker.upper(),)).fetchone()
        if row:
            try:
                prev = json.loads(row["payload"])
            except (ValueError, TypeError):
                prev = None
        if prev and prev.get("duration") is not None:
            age = time.time() - (prev.get("duration_ts") or 0)
            if age < DURATION_TTL_DAYS * 86400:
                payload = dict(payload)
                for k in ("duration", "duration_r2", "duration_ts"):
                    payload[k] = prev.get(k)

    with conn() as c:
        c.execute(
            "INSERT INTO fundamentals_cache(ticker,fetched_ts,payload) VALUES(?,?,?) "
            "ON CONFLICT(ticker) DO UPDATE SET fetched_ts=excluded.fetched_ts, "
            "payload=excluded.payload",
            (ticker.upper(), time.time(), json.dumps(payload)),
        )


def get_cached_fundamentals(ticker, max_age_days=7):
    with conn() as c:
        row = c.execute(
            "SELECT * FROM fundamentals_cache WHERE ticker=?", (ticker.upper(),)
        ).fetchone()
    if not row:
        return None
    if time.time() - row["fetched_ts"] > max_age_days * 86400:
        return None
    payload = json.loads(row["payload"])
    # Rows cached before the canonical-units fix hold raw API values whose
    # conventions are ambiguous. Treat them as missing so they get refetched
    # rather than silently mixing unit systems.
    if payload.get("schema", 1) < 2:
        return None
    if _stale_shape(payload):
        return None
    return payload


def all_cached_fundamentals(max_age_days=14):
    cutoff = time.time() - max_age_days * 86400
    with conn() as c:
        rows = c.execute(
            "SELECT ticker, payload FROM fundamentals_cache WHERE fetched_ts > ?",
            (cutoff,),
        ).fetchall()
    out = {}
    for r in rows:
        payload = json.loads(r["payload"])
        if payload.get("schema", 1) >= 2 and not _stale_shape(payload):
            out[r["ticker"]] = payload
    return out


# ---------- alerts ----------
def log_alert(kind, message):
    with conn() as c:
        c.execute(
            "INSERT INTO alerts_log(ts,kind,message) VALUES(?,?,?)",
            (time.time(), kind, message),
        )


def recent_alerts(limit=50):
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM alerts_log ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def recent_pulse_runs(n=2):
    """Most recent pulse runs, payloads parsed, newest first."""
    with conn() as c:
        rows = c.execute("SELECT * FROM pulse_runs ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        out.append(d)
    return out


def cache_age_map():
    """Days since each cached fundamental was fetched — the freshness truth."""
    now = time.time()
    with conn() as c:
        rows = c.execute("SELECT ticker, fetched_ts FROM fundamentals_cache").fetchall()
    return {r["ticker"]: (now - r["fetched_ts"]) / 86400 for r in rows}


def get_baseline(ticker):
    with conn() as c:
        row = c.execute("SELECT * FROM baselines WHERE ticker=?", (ticker.upper(),)).fetchone()
    if not row:
        return None
    d = dict(row); d["payload"] = json.loads(d["payload"]); return d


def set_baseline(ticker, payload: dict):
    with conn() as c:
        c.execute("INSERT INTO baselines(ticker,ts,payload) VALUES(?,?,?) "
                  "ON CONFLICT(ticker) DO NOTHING",
                  (ticker.upper(), time.time(), json.dumps(payload)))


def unseen_alerts():
    """Alerts logged since the last time the Overview page was opened."""
    last = float(get_setting("last_visit_ts") or 0)
    with conn() as c:
        rows = c.execute("SELECT * FROM alerts_log WHERE ts > ? ORDER BY ts DESC", (last,)).fetchall()
    return [dict(r) for r in rows]


def mark_visited():
    set_setting("last_visit_ts", time.time())


def all_settings():
    with conn() as c:
        rows = c.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def delete_setting(key):
    with conn() as c:
        c.execute("DELETE FROM settings WHERE key=?", (key,))
