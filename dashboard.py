"""The phone page (docs/index.html on GitHub Pages): an ENCRYPTED summary of the bot's records, docs/data.json.

It lives on its own branch, phone-page (GitHub Pages serves that branch), rewritten as ONE commit each time with
--force, so the every-few-minutes updates never pile up history. publish() does that; the bot calls it every 3 min.

The repository is public, so the summary is encrypted with the user's own password (secret DASH_PASSWORD):
AES-256-GCM, key from PBKDF2-HMAC-SHA256 (600,000 rounds, random salt). The page asks for the password and
decrypts in the phone's browser (WebCrypto); the password never leaves the phone. Without DASH_PASSWORD
nothing is written.
"""
import base64
import json
import os
import subprocess
import time
from pathlib import Path

import db
import swingbot

HERE = Path(__file__).parent
OUT = HERE / "state" / "page_data.json"          # local only (state/ holds no other plain files in git)
BRANCH = "phone-page"
ROUNDS = 600_000
START_BALANCE = 100000.0                     # BingX demo accounts start with 100,000 VST


def _num(x, nd=6):
    try:
        return None if x is None else round(float(x), nd)
    except (TypeError, ValueError):
        return None


def build():
    s = swingbot.state()
    c = swingbot.settings()
    acct = dict(start=START_BALANCE)
    if s.get("mode") == "demo":
        try:
            import bingx
            b = bingx.Client("demo").balance()
            acct.update(equity=_num(b.get("equity"), 2), available=_num(b.get("available"), 2))
        except Exception as e:
            acct["error"] = type(e).__name__
    else:
        acct["equity"] = _num(s.get("equity"), 2)
    hold = (s.get("fade") or {}).get("rules", {}).get("fade_hold_hours") or 5
    pos = [dict(symbol=p["symbol"], side=p["side"], kind=p["kind"], entry=_num(p["entry"]), entry_ts=p["entry_ts"],
                price=_num(p.get("price")), gain=_num(p.get("gain"), 4), pnl=_num(p.get("pnl_open"), 2), stop=_num(p["stop"]),
                notional=_num(p["notional"], 2), close_ts=(p["entry_ts"] + hold * 3600) if p["kind"] == "fade" else None)
           for p in s.get("positions") or []]
    closed = swingbot._rows("SELECT symbol, side, kind, entry, exit, entry_ts, exit_ts, pnl, notional, reason, mfe, mae "
                            "FROM swing_positions WHERE mode=? AND status='closed' ORDER BY exit_ts DESC LIMIT 150", (c["mode"],))
    for x in closed:
        for k in ("entry", "exit", "mfe", "mae"):
            x[k] = _num(x[k])
        x["pnl"], x["notional"] = _num(x["pnl"], 2), _num(x["notional"], 2)
    journal = []
    for j in (s.get("journal") or [])[:25]:
        plan, rev = j.get("plan") or {}, j.get("review") or {}
        journal.append(dict(symbol=j.get("symbol"), side=j.get("side"), setup=j.get("setup"), opened_ts=j.get("opened_ts"),
                            closed_ts=j.get("closed_ts"), thesis=plan.get("thesis"), assumption=plan.get("assumption"),
                            exits=plan.get("exits"), verdict=rev.get("verdict") if isinstance(rev, dict) else None,
                            lesson=rev.get("why") if isinstance(rev, dict) else None,
                            r=_num(rev.get("r"), 2) if isinstance(rev, dict) else None))
    fl = ((s.get("fade") or {}).get("last") or {})
    return dict(
        updated=time.time(), mode=s.get("mode"), account=acct, stats=s.get("stats"),
        exposure=_num(s.get("exposure"), 2), at_risk=_num(s.get("at_risk"), 2), positions=pos, closed=closed,
        journal=journal, winds=s.get("winds"), kill=s.get("kill"),
        fade=dict(regime=fl.get("regime"), open_now=fl.get("open_now"), max_open=fl.get("max_open"), score=fl.get("score"),
                  candidates=fl.get("candidates"), notes=fl.get("notes"), last_scan=fl.get("ts"), halts=fl.get("halts"),
                  bounce_watch=fl.get("bounce_watch"), hold_hours=hold,
                  watching=fl.get("watching")),
        events=[dict(ts=e["ts"], kind=e["kind"], text=e["text"]) for e in (s.get("events") or [])[:30]],
    )


def encrypt(data, password):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ROUNDS).derive(password.encode("utf-8"))
    ct = AESGCM(key).encrypt(iv, json.dumps(data, default=str, separators=(",", ":")).encode("utf-8"), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return dict(v=1, rounds=ROUNDS, salt=b64(salt), iv=b64(iv), ct=b64(ct))


def write():
    """Returns the path written, or None when no DASH_PASSWORD is set."""
    pw = os.environ.get("DASH_PASSWORD")
    if not pw:
        return None
    OUT.parent.mkdir(exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(encrypt(build(), pw)), encoding="utf-8")
    os.replace(tmp, OUT)
    return OUT


def publish():
    """Writes the data and force-pushes the branch phone-page = index.html + data.json, one commit, no history.
    Returns True when pushed. Uses the repository's own git credentials; never touches the working tree."""
    if not write():
        return False
    git = lambda *a, inp=None: subprocess.run(["git", *a], cwd=HERE, input=inp, capture_output=True, text=True, check=True).stdout.strip()
    blobs = dict([("index.html", git("hash-object", "-w", str(HERE / "docs" / "index.html"))),
                 ("data.json", git("hash-object", "-w", str(OUT)))])
    blobs[".nojekyll"] = git("hash-object", "-w", "--stdin", inp="")
    tree = git("mktree", "-z", inp="".join(f"100644 blob {h}\t{n}\0" for n, h in sorted(blobs.items())))
    commit = git("commit-tree", tree, "-m", "phone page")
    subprocess.run(["git", "push", "-q", "-f", "origin", f"{commit}:refs/heads/{BRANCH}"], cwd=HERE, check=True,
                   capture_output=True)
    return True
