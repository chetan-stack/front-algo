import asyncio
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import certifi
import pandas as pd
import requests
from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from tvDatafeed import TvDatafeed, Interval

import ai_chat as claude_ai  # all AI (chat tab + chart assistant) via Claude Code
import auth
import crypto_live_feed
import live_feed

load_dotenv()
auth.init_db()

# This Python (framework build) ships no CA trust store of its own, so raw ssl.SSLContext
# (what tvDatafeed's websocket connection uses) fails cert verification even though
# requests works fine (it bundles certifi separately). Point ssl's default lookup at
# certifi's bundle so both paths trust the same CAs.
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["https://app.tradesmartai.in", "http://localhost:5173"], allow_methods=["*"], allow_headers=["*"])


@app.post("/api/auth/login")
def login(payload: dict = Body(...)):
    user = auth.authenticate(payload.get("username", ""), payload.get("password", ""))
    if user is None:
        if auth.signup_password_ok(payload.get("username", ""), payload.get("password", "")):
            raise HTTPException(403, "Your account is waiting for approval. Please try again later.")
        raise HTTPException(401, "invalid username or password")
    token = auth.create_session(user["id"])
    return {"success": True, "token": token, "username": user["username"], "is_admin": bool(user["is_admin"])}


# Website "Create account". Only stores the login; no files, ports or bots
# until an admin approves it (admin_approve_signup), so anonymous signups can't
# use up this Mac's memory. The username becomes a folder name, hence the strict pattern.
USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
MAX_PENDING_SIGNUPS = 20  # ponytail: global cap instead of per-IP limits; enough while an admin reviews by hand


@app.post("/api/auth/signup")
def signup(payload: dict = Body(...)):
    username = str(payload.get("username") or "").strip().lower()
    password = payload.get("password")
    if not USERNAME_RE.match(username):
        raise HTTPException(400, "Username: 3-20 characters, only a-z, 0-9 and _")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise HTTPException(400, "Password must be 8-128 characters")
    if auth.username_taken(username) or (SMARTAPI_DIR / "accounts" / username).exists():
        raise HTTPException(409, "That username is taken")
    if len(auth.list_signups()) >= MAX_PENDING_SIGNUPS:
        raise HTTPException(429, "Too many accounts are waiting for approval. Please try again later.")
    auth.create_signup(username, password)
    return {"success": True, "pending": True}


@app.post("/api/auth/logout")
def logout(authorization: str = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        auth.delete_session(authorization.removeprefix("Bearer "))
    return {"success": True}


@app.get("/api/auth/me")
def me(user=Depends(auth.get_current_user)):
    return {"success": True, "username": user["username"], "is_admin": bool(user["is_admin"])}


# Lets an admin view/trade on another user's account — every trading/crypto
# route below takes an optional ?as_user=<username>, resolved here instead of
# to the caller's own row. Non-admins passing as_user get a 403; anyone
# passing their own username (or nothing) gets their own account, unchanged.
# This is real access: an admin acting as another user can place and exit
# real orders on that user's real broker account, not just view it.
def get_effective_user(as_user: str = None, user=Depends(auth.get_current_user)):
    if not as_user or as_user == user["username"]:
        return user
    if not user["is_admin"]:
        raise HTTPException(403, "only admins can act as another user")
    target = next((u for u in auth.list_users() if u["username"] == as_user), None)
    if target is None:
        raise HTTPException(404, f"no such user {as_user!r}")
    return target


# Admin screen: create a new user's app login + their SmartApi account
# directory (accounts/<username>/document.py + auto_trade.json), then start
# their two bot processes. Lives in the SmartApi repo, a sibling directory —
# see SmartApi/new_account.sh, which this mirrors as an HTTP-driven version.
SMARTAPI_DIR = Path(os.environ.get("SMARTAPI_DIR", str(Path.home() / "PycharmProjects/pythonProject/SmartApi")))
SMARTAPI_VENV_PYTHON = SMARTAPI_DIR.parent / "venv" / "bin" / "python"
CRYPTO_DIR = SMARTAPI_DIR / "crypto"


def _port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("localhost", port)) != 0


def _next_ports():
    existing = auth.list_users()
    base = max([u["webview_port"] for u in existing], default=4090) + 10
    while not (_port_free(base) and _port_free(base + 4)):
        base += 10
    return base, base + 4  # webview_port, ai_port


def _next_crypto_port(preferred):
    port = preferred
    while not _port_free(port):
        port += 10
    return port


def _telegram_document_py_lines(telegram):
    # telegram bot_token is per-account (Telegram only allows one active
    # poller per token, so accounts can't share one) — chatids stays empty
    # until the account's real owner is confirmed: telegrambot.py replies to
    # their first /start with their chat id instead of assuming the bot
    # token's holder is legitimate, and an admin pastes it in here.
    if not telegram or not telegram.get("bot_token"):
        return "chatids = []\n"
    return (
        f"bot_token = {json.dumps(telegram.get('bot_token', ''))}\n"
        f"chatids = {json.dumps(telegram.get('chatids') or [])}\n"
    )


def _document_py_content(angelone, telegram=None):
    if not angelone:
        return (
            "# Demo account — no broker login, no credentials needed.\n"
            "demo_mode = True\n"
        ) + _telegram_document_py_lines(telegram)
    return (
        f"api_key = {json.dumps(angelone.get('api_key', ''))}\n"
        f"user_id = {json.dumps(angelone.get('user_id', ''))}\n"
        f"password = {json.dumps(angelone.get('password', ''))}\n"
        f"totp = {json.dumps(angelone.get('totp', ''))}\n"
    ) + _telegram_document_py_lines(telegram)


def _crypto_document_py_content(deltaex):
    if not deltaex:
        return (
            "# Demo account — no DeltaEx credentials needed.\n"
            "demo_mode = True\n"
        )
    return (
        f"api_key = {json.dumps(deltaex.get('api_key', ''))}\n"
        f"api_secret = {json.dumps(deltaex.get('api_secret', ''))}\n"
    )


# stetergy.py reads several of these keys with bare fetch['key'] (no .get()
# fallback) and crashes the whole always-on process on the first scheduled
# tick if they're missing (confirmed — a fresh account seeded with just
# {"withmoney": False} crashed on fetch['stop_loss'] within 30s of starting).
# auto_place_order defaults off so a new account never auto-trades before
# someone reviews its settings.
CRYPTO_DEFAULT_CONFIG = {
    "withmoney": False, "auto_place_order": False, "stop_loss": "0", "lotsize": "1",
    "target_points": "0", "loss_points": "0", "trade_range_min": None, "trade_range_max": None,
    # None here means stetergy.py's placeorder logic never matches either
    # branch — a confirmed signal silently drops. Same root-cause bug found
    # and fixed for INDIA_DEFAULT_CONFIG's buy_or_sell/buy_or_sell_side.
    "buy_or_sell": "BUY",
    "BTCUSD": True, "ETHUSD": True,
}

# Same reasoning as CRYPTO_DEFAULT_CONFIG — storesupportzone.py/store_exit.py
# (the always-on india auto-strategy watchers) read several of these with
# bare fetch['key'], and crash on the first scheduled tick if missing
# (verified directly). Every new india account gets this full shape, not
# just ones with the strategy enabled, since the manual/AI dashboard config
# form would eventually write the same keys anyway.
INDIA_DEFAULT_CONFIG = {
    "withmoney": False, "auto_place_order": False, "lotsize": 1, "stop_loss": "0",
    "target_points": "0", "loss_points": "0", "check_all_level": False, "set_otm": "0",
    "send_alert": False,
    # None here means ce_format()/pe_format()/placeoptionsellorder() never
    # match either branch — a confirmed buy/sell signal is silently dropped
    # regardless of check_all_level or auto_place_order. Confirmed as the
    # actual blocker for testuser/paras/kamal/pulkit early on, fixed by hand
    # for those 4 at the time but never fixed here — so every account
    # created since (vijay) inherited the same silent block.
    "buy_or_sell": "BUY", "buy_or_sell_side": "BOTH",
    # storesupportzone.py reads load_data()['storeorder'] with a bare access
    # (storesupportzone.py:2718) — normally created lazily the first time an
    # order is tracked, but a brand-new account has never done that, so it's
    # missing until seeded here. Confirmed as the actual crash trigger for
    # every account except chetan's (old enough to have accumulated one).
    "storeorder": [],
}


def _start_bot_process(script_name, script_dir, account_dir, port=None):
    log_dir = SMARTAPI_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(log_dir / f"{account_dir.name}_{script_name.removesuffix('.py')}.log", "w")
    env = {**os.environ}
    if port is not None:
        env["PORT"] = str(port)
    proc = subprocess.Popen(
        [str(SMARTAPI_VENV_PYTHON), str(script_dir / script_name)],
        cwd=str(account_dir), env=env,
        stdout=log_file, stderr=subprocess.STDOUT,
    )
    log_file.close()  # Popen already duped the fd for the child; safe to close our handle
    if port is None:
        # No listening port to probe for liveness later (stetergy.py is a
        # headless loop, not a Flask server) — remember the PID instead.
        (account_dir / f"{script_name.removesuffix('.py')}.pid").write_text(str(proc.pid))
    return proc


def _pid_alive(account_dir, script_name):
    pid_file = account_dir / f"{script_name.removesuffix('.py')}.pid"
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
    except ValueError:
        return False
    # os.kill(pid, 0) succeeds for a zombie too (confirmed — a crashed
    # stetergy.py stayed "alive" by that check until reaped), so check the
    # actual process state instead.
    state = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _kill_port(port):
    result = subprocess.run(["lsof", "-tiTCP:" + str(port), "-sTCP:LISTEN"], capture_output=True, text=True)
    for pid in result.stdout.split():
        try:
            os.kill(int(pid), 15)  # SIGTERM
        except ProcessLookupError:
            pass
    if result.stdout.strip():
        time.sleep(1)


def _kill_pid(account_dir, script_name):
    pid_file = account_dir / f"{script_name.removesuffix('.py')}.pid"
    if not pid_file.exists():
        return
    try:
        os.kill(int(pid_file.read_text().strip()), 15)  # SIGTERM
        time.sleep(1)
    except (ProcessLookupError, ValueError):
        pass


# document.py is a plain data module written by _document_py_content() below —
# exec'ing it back is the simplest way to read whatever it currently holds,
# no bespoke parser needed.
def _read_document_py(account_dir):
    path = account_dir / "document.py"
    if not path.exists():
        return None
    ns = {}
    exec(path.read_text(), ns)
    return {
        "demo_mode": bool(ns.get("demo_mode", False)),
        "api_key": ns.get("api_key", ""),
        "user_id": ns.get("user_id", ""),
        "password": ns.get("password", ""),
        "totp": ns.get("totp", ""),
        "bot_token": ns.get("bot_token", ""),
        "chatids": ns.get("chatids", []),
    }


def _read_crypto_document_py(account_dir):
    path = account_dir / "document.py"
    if not path.exists():
        return None
    ns = {}
    exec(path.read_text(), ns)
    return {
        "demo_mode": bool(ns.get("demo_mode", False)),
        "api_key": ns.get("api_key", ""),
        "api_secret": ns.get("api_secret", ""),
    }


# bot key -> (base dir, script filename stem). Covers every long-running
# process a user can have, india and crypto, for the log-viewer endpoint
# below and for the "any recent errors?" flags in the users list.
LOG_BOTS = {
    "webview": (SMARTAPI_DIR, "webviewdataapi"),
    "ai": (SMARTAPI_DIR, "ai_order_service"),
    "storesupportzone": (SMARTAPI_DIR, "storesupportzone"),
    "store_exit": (SMARTAPI_DIR, "store_exit"),
    "telegram": (SMARTAPI_DIR, "telegrambot"),
    "crypto_webview": (CRYPTO_DIR, "webviewdataapi"),
    "crypto_strategy": (CRYPTO_DIR, "stetergy"),
    "crypto_exit": (CRYPTO_DIR, "stetergy_exit"),
    "custom_strategy": (SMARTAPI_DIR, "custom_strategy"),  # My Strategies paper engine (strategy_engine.py), one log per user
}
# "error" with a negative lookahead for "code" so AngelOne's routine
# {'errorcode': ''} success-response field doesn't get flagged as an error.
ERROR_RE = re.compile(r"traceback|error(?!code)|exception|critical", re.IGNORECASE)


def _managed_account_dir(base_dir, username):
    # accounts/{username} is created by admin_create_user() for every
    # admin-managed account. If it doesn't exist, this isn't a managed
    # account at all — it's a legacy root account (chetan) running from
    # base_dir itself. (Checking existence, not just falling back blindly,
    # keeps a managed user who hasn't started their bot yet from being
    # misattributed to chetan's shared root files.)
    account_dir = base_dir / "accounts" / username
    return account_dir if account_dir.exists() else base_dir


def _log_candidates(username, bot):
    base_dir, script = LOG_BOTS[bot]
    # _start_bot_process() always writes to SMARTAPI_DIR/logs, india and
    # crypto bots alike — base_dir here is only where the script itself lives
    # (SMARTAPI_DIR vs CRYPTO_DIR), not where its log ends up. Using base_dir
    # for log_dir too used to silently point crypto bots at crypto/logs/,
    # a directory nothing actually writes to, making the Logs tab show
    # "(empty)" for every crypto bot.
    log_dir = SMARTAPI_DIR / "logs"
    # _start_bot_process() names the log file after account_dir.name, not the
    # username — for a normal managed account those are the same, but for
    # chetan's legacy root account (no accounts/chetan/ dir) account_dir IS
    # base_dir, so its .name is "SmartApi" (india) or "crypto" (crypto) rather
    # than "chetan". Resolve the same way _start_bot_process's caller does so
    # this always matches the file that's actually on disk.
    if bot == "custom_strategy":  # written by the backend's own engine thread, named by username
        return [log_dir / f"{username}_custom_strategy.log"]
    account_dir_name = _managed_account_dir(base_dir, username).name
    # {script}.log (no prefix) is a legacy path from before _start_bot_process
    # existed, kept as a last-resort fallback.
    candidates = [log_dir / f"{account_dir_name}_{script}.log", log_dir / f"{script}.log"]
    if bot == "storesupportzone":
        # storesupportzone.py also writes its own logging.basicConfig output
        # to optionsorderlog2.log in its cwd — often more useful than the
        # stdout capture since it logs actual trade decisions, not just crashes.
        candidates.append(_managed_account_dir(base_dir, username) / "optionsorderlog2.log")
    return candidates


def _tail_lines(path, n=200):
    if not path.exists():
        return None
    with open(path, "r", errors="replace") as f:
        lines = f.readlines()
    return [line.rstrip("\n") for line in lines[-n:]]


def _log_has_error(lines):
    return any(ERROR_RE.search(line) for line in lines[-50:])


def _find_log(username, bot, n=200):
    for path in _log_candidates(username, bot):
        lines = _tail_lines(path, n)
        if lines is not None:
            return path, lines
    return None, []


@app.get("/api/admin/users")
def admin_list_users(admin=Depends(auth.require_admin)):
    users = []
    for u in auth.list_users():
        account_dir = _managed_account_dir(SMARTAPI_DIR, u["username"])
        entry = {
            "username": u["username"], "webview_port": u["webview_port"], "ai_port": u["ai_port"],
            "crypto_port": u["crypto_port"], "is_admin": bool(u["is_admin"]),
            "webview_alive": not _port_free(u["webview_port"]),
            "ai_alive": not _port_free(u["ai_port"]),
            "storesupportzone_alive": _pid_alive(account_dir, "storesupportzone.py"),
            "store_exit_alive": _pid_alive(account_dir, "store_exit.py"),
            "telegram_alive": _pid_alive(account_dir, "telegrambot.py"),
        }
        entry["errors"] = {
            bot: _log_has_error(_find_log(u["username"], bot, n=50)[1])
            for bot in ("webview", "ai", "storesupportzone", "store_exit", "telegram")
        }
        if u["crypto_port"] is not None:
            entry["crypto_dashboard_alive"] = not _port_free(u["crypto_port"])
            crypto_account_dir = _managed_account_dir(CRYPTO_DIR, u["username"])
            entry["crypto_strategy_alive"] = _pid_alive(crypto_account_dir, "stetergy.py")
            entry["crypto_exit_alive"] = _pid_alive(crypto_account_dir, "stetergy_exit.py")
            for bot in ("crypto_webview", "crypto_strategy", "crypto_exit"):
                entry["errors"][bot] = _log_has_error(_find_log(u["username"], bot, n=50)[1])
        users.append(entry)
    return {"success": True, "users": users}


@app.get("/api/admin/users/{username}/logs/{bot}")
def admin_get_log(username: str, bot: str, admin=Depends(auth.require_admin)):
    if bot not in LOG_BOTS:
        raise HTTPException(404, "unknown bot")
    path, lines = _find_log(username, bot)
    return {"success": True, "bot": bot, "path": str(path) if path else None, "lines": lines, "has_error": _log_has_error(lines)}


# "order" is broad by design — every order-placement/rejection message across
# storesupportzone.py/store_exit.py/ai_order_service.py/stetergy.py contains
# it (surveyed the actual message strings), so this catches order status,
# rejections, and demo-trade fallbacks without needing a bespoke pattern per
# call site. ERROR_RE (above) covers crashes/tracebacks the same way it
# already does for the per-user error flags in admin_list_users.
ORDER_RE = re.compile(r"order|reject", re.IGNORECASE)
NOTIFICATION_TIMESTAMP_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]")
# Flask/Werkzeug's own HTTP access log line ('127.0.0.1 - - [date] "GET
# /api/pending_orders HTTP/1.1" 200 -') matches ORDER_RE on the route name
# alone — filter it out so real order-status/error messages aren't drowned
# out by every request to an "...order..." endpoint.
ACCESS_LOG_RE = re.compile(r'"\w+ \S+ HTTP/\d')


def _notifications_for_user(user_row, n=40):
    items = []
    bots = list(LOG_BOTS.keys()) if user_row["crypto_port"] is not None else [b for b in LOG_BOTS if not b.startswith("crypto_")]
    for bot in bots:
        _, lines = _find_log(user_row["username"], bot, n=n)
        for line in lines:
            if ACCESS_LOG_RE.search(line):
                continue
            is_error = bool(ERROR_RE.search(line))
            is_order = bool(ORDER_RE.search(line))
            if not (is_error or is_order):
                continue
            m = NOTIFICATION_TIMESTAMP_RE.match(line)
            items.append({
                "username": user_row["username"], "bot": bot,
                "category": "error" if is_error else "order",
                "timestamp": m.group(1) if m else None,
                "line": line,
            })
    return items


@app.get("/api/admin/notifications")
def admin_notifications(admin=Depends(auth.require_admin)):
    items = [it for u in auth.list_users() for it in _notifications_for_user(u)]
    # Most recent first. Falls back to "" (sorts last) for the rare line with
    # no timestamp prefix rather than crashing the sort on None comparisons.
    items.sort(key=lambda it: it["timestamp"] or "", reverse=True)
    return {"success": True, "items": items[:300]}


# analyst.py's read-only market/account analysis log. Admin-only, and the file
# lives outside the repo because Vite's dev server would otherwise serve it
# (tunnel included) to anyone without a login.
ANALYSIS_DIR = Path(os.environ.get("ANALYSIS_DIR", str(Path.home() / "tradingview-analysis")))
ANALYSIS_FILES = {"india": "analysis_log.txt", "crypto": "crypto_analysis_log.txt"}


@app.get("/api/admin/analysis")
def admin_analysis(market: str = "india", admin=Depends(auth.require_admin)):
    name = ANALYSIS_FILES.get(market)
    if name is None:
        raise HTTPException(404, "unknown market")
    path = ANALYSIS_DIR / name
    return {"success": True, "path": str(path), "lines": _tail_lines(path, 3000) or []}


# Start / stop / restart the read-only analysis job from the app -- one process PER
# MARKET (analyst.py --market india|crypto) so each runs on its own schedule. It never
# touches a bot or config, so this only controls whether new analysis and alerts get
# written. Found by process pattern, not a pid file, so a copy started from start.sh or
# a terminal is controlled too, and restart can never leave two copies of a market.
ANALYST_MARKETS = ("india", "crypto")


def _analyst_pids(market):
    # [Pp]: macOS names the venv's interpreter "Python" (capital P) in the process list, "python3" for the
    # system one -- a lowercase-only pattern made started copies invisible (stop did nothing, start duplicated).
    out = subprocess.run(["pgrep", "-f", rf"[Pp]ython[0-9.]* analyst\.py --market {market}$"], capture_output=True, text=True).stdout.split()
    return [int(p) for p in out]


def _analyst_status(market):
    pids = _analyst_pids(market)
    uptime = subprocess.run(["ps", "-o", "etime=", "-p", str(pids[0])], capture_output=True, text=True).stdout.strip() if pids else None
    return {"success": True, "market": market, "running": bool(pids), "pid": pids[0] if pids else None, "uptime": uptime}


@app.get("/api/admin/analyst/{market}")
def analyst_status(market: str, admin=Depends(auth.require_admin)):
    if market not in ANALYST_MARKETS:
        raise HTTPException(404, "unknown market")
    return _analyst_status(market)


@app.post("/api/admin/analyst/{market}/{action}")
def analyst_control(market: str, action: str, admin=Depends(auth.require_admin)):
    if market not in ANALYST_MARKETS or action not in ("start", "stop", "restart"):
        raise HTTPException(404, "unknown market or action")
    if action in ("stop", "restart"):
        for pid in _analyst_pids(market):
            os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not _analyst_pids(market):
                break
            time.sleep(0.1)
    if action in ("start", "restart") and not _analyst_pids(market):
        ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
        out = open(ANALYSIS_DIR / f"analyst_{market}.out", "a")
        subprocess.Popen([sys.executable, "analyst.py", "--market", market], cwd=str(Path(__file__).resolve().parent),
                         stdout=out, stderr=out, start_new_session=True)  # survives a backend restart
        time.sleep(1)
    return _analyst_status(market)


# Stored alert feed (trending / near a move / trend coming, both markets), newest
# first. analyst.py keeps 7 days of them so they can be looked back at later.
@app.get("/api/admin/alerts")
def admin_alerts(limit: int = 300, admin=Depends(auth.require_admin)):
    items = []
    for line in reversed(_tail_lines(ANALYSIS_DIR / "alerts.jsonl", min(max(limit, 1), 2000)) or []):
        try:
            items.append(json.loads(line))
        except ValueError:
            pass
    return {"success": True, "items": items}


# A logged-in user's own alerts: their OWN order alerts (never another user's — that's
# the whole point) plus market alerts (trending/near-move/etc, no owning user) for
# symbols enabled in THEIR OWN account, india or crypto. Same shape as /api/admin/alerts,
# just filtered, so the same Alerts.jsx renders both. Uses get_effective_user so an admin
# "acting as" someone sees that user's alerts, same as every other trading route already does.
# Current per-index state (SIDEWAYS / TRENDING_UP / ... + outlook) from analyst.py's latest
# cycle, for the index checkboxes in the Trading panel. Market data, not account data,
# so any logged-in user may read it (the full report stays admin-only).
# Chart status bar: what this user's India auto-strategy is doing right now (storesupportzone.py
# writes strategy_status.json each tick), its mode flags, whether the bots run, open positions,
# and analyst.py's view of each index. Read-only.
@app.get("/api/strategy-status")
def strategy_status(user=Depends(get_effective_user)):
    acct = _managed_account_dir(SMARTAPI_DIR, user["username"])

    def read(path):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
    st, cfg = read(acct / "strategy_status.json"), read(acct / "auto_trade.json")
    try:
        with sqlite3.connect(f"file:{acct / 'database.db'}?mode=ro", uri=True) as c:
            open_rows = [r[0] for r in c.execute(
                "SELECT symbol FROM ordertoken WHERE CAST(lotsize AS REAL) > 0 AND profit IN (0, '0')")]
    except sqlite3.Error:
        open_rows = []
    market = read(ANALYSIS_DIR / "india_market_state.json").get("symbols", {})
    try:
        age = (datetime.now() - datetime.strptime(st["ts"], "%Y-%m-%d %H:%M:%S")).total_seconds()
    except (KeyError, ValueError):
        age = None
    return {
        "ts": st.get("ts"), "age_s": age, "indexes": st.get("indexes", {}),
        "mode": {k: bool(cfg.get(k)) for k in ("withmoney", "auto_place_order", "confirm_orders")},
        "enabled": [k for k in ("NIFTY", "BANKNIFTY", "SENSEX") if cfg.get(k)],
        "bots": {b: _pid_alive(acct, b + ".py") for b in ("storesupportzone", "store_exit")},
        "open": open_rows,
        "market": {k: {"state": v.get("state"), "notes": [w for w in v.get("why", []) if w.startswith("Strong")][:2]}
                   for k, v in market.items()},
    }


@app.get("/api/market-state")
def market_state(market: str = "india", user=Depends(auth.get_current_user)):
    if market not in ("india", "crypto"):
        raise HTTPException(400, "market must be india or crypto")
    try:
        data = json.loads((ANALYSIS_DIR / f"{market}_market_state.json").read_text())
    except (OSError, ValueError):
        data = {"ts": None, "symbols": {}}
    # Newest market alert today per index, for EVERY index (ticked or not) — /api/alerts
    # only returns alerts for the user's enabled symbols, which is right for the Alerts
    # tab but hid them from unticked checkboxes here.
    today = datetime.now().strftime("%Y-%m-%d")
    for line in _tail_lines(ANALYSIS_DIR / "alerts.jsonl", 2000) or []:
        try:
            al = json.loads(line)
        except ValueError:
            continue
        if al.get("user") is None and al.get("market") == market and al.get("ts", "") >= today:
            sym = data["symbols"].setdefault(al.get("symbol"), {})
            if al["ts"] > sym.get("alert", {}).get("ts", ""):
                sym["alert"] = al
    return {"success": True, **data}


# Market Analysis tab (market_scan.py): market data + Claude's plan, same for every user.
@app.get("/api/market-scan")
def market_scan(user=Depends(auth.get_current_user)):
    try:
        data = json.loads((ANALYSIS_DIR / "market_scan.json").read_text())
    except (OSError, ValueError):
        data = None
    running = bool(subprocess.run(["pgrep", "-f", r"[Pp]ython[0-9.]* market_scan\.py$"], capture_output=True).stdout.strip())
    return {"success": True, "running": running, "asked": (ANALYSIS_DIR / "market_scan.ask").exists(), "data": data}


# "Ask Claude now": the scanner wakes within 5s and runs Claude this cycle. Admin-only,
# so users can't burn the Claude plan's usage by clicking.
@app.post("/api/admin/market-scan/ask")
def market_scan_ask(admin=Depends(auth.require_admin)):
    ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
    (ANALYSIS_DIR / "market_scan.ask").touch()
    return {"success": True}


@app.get("/api/alerts")
def my_alerts(limit: int = 300, user=Depends(get_effective_user)):
    username = user["username"]
    checks = [(SMARTAPI_DIR, "auto_trade.json", ("NIFTY", "BANKNIFTY", "SENSEX"))]
    # user["crypto_port"] is None for an account with no crypto setup at all (kamal, vijay) --
    # without this guard, _managed_account_dir's "no accounts/<user> dir -> fall back to the
    # legacy root" rule would misattribute chetan's own BTC/ETH flags to every such user.
    if user["crypto_port"] is not None:
        checks.append((CRYPTO_DIR, "auto_trade_crypto.json", (("BTC", "BTCUSD"), ("ETH", "ETHUSD"), ("XAUT", "XAUTUSD"))))
    symbols = set()
    for base, cfg_name, flags in checks:
        try:
            cfg = json.loads((_managed_account_dir(base, username) / cfg_name).read_text())
        except (OSError, ValueError):
            continue
        for f in flags:
            name, key = f if isinstance(f, tuple) else (f, f)
            if cfg.get(key):
                symbols.add(name)
    items = []
    for line in reversed(_tail_lines(ANALYSIS_DIR / "alerts.jsonl", 2000) or []):
        try:
            a = json.loads(line)
        except ValueError:
            continue
        if a.get("user") == username or (a.get("user") is None and a.get("symbol") in symbols):
            items.append(a)
        if len(items) >= min(max(limit, 1), 2000):
            break
    return {"success": True, "items": items}


# "Ask me before each order" (confirm_orders): a strategy bot waiting for the user's OK
# writes confirm_request.json in its account dir (SmartApi/order_confirm.py); the app
# polls this, pops it up, and the answer goes back as confirm_decision.json.
CONFIRM_BASES = {"india": SMARTAPI_DIR, "crypto": CRYPTO_DIR}


def _confirm_dir(user, market):
    if market not in CONFIRM_BASES:
        raise HTTPException(404, f"unknown market {market!r}")
    if market == "crypto" and user["crypto_port"] is None:  # else it falls back to chetan's root
        return None
    return _managed_account_dir(CONFIRM_BASES[market], user["username"])


@app.get("/api/order-confirm")
def pending_order_confirms(user=Depends(get_effective_user)):
    items, history = [], []
    for market in CONFIRM_BASES:
        d = _confirm_dir(user, market)
        if d is None:
            continue
        for line in _tail_lines(d / "confirm_history.jsonl", 100) or []:  # outcomes: confirmed/rejected/missed
            try:
                history.append({**json.loads(line), "market": market})
            except ValueError:
                pass
        try:
            req = json.loads((d / "confirm_request.json").read_text())
        except (OSError, ValueError, TypeError):
            continue
        if req.get("expires", 0) > time.time():
            items.append({**req, "market": market, "now": time.time()})
    history.sort(key=lambda h: h.get("created", 0), reverse=True)
    return {"success": True, "items": items, "history": history[:100]}


@app.post("/api/order-confirm/{market}/{rid}")
def answer_order_confirm(market: str, rid: str, payload: dict = Body(...), user=Depends(get_effective_user)):
    d = _confirm_dir(user, market)
    try:
        req = json.loads((d / "confirm_request.json").read_text())
    except (OSError, ValueError, TypeError):
        req = {}
    if req.get("id") != rid or req.get("expires", 0) <= time.time():
        raise HTTPException(409, "this order request has expired - the bot already skipped it")
    tmp = d / "confirm_decision.json.tmp"
    tmp.write_text(json.dumps({"id": rid, "approve": bool(payload.get("approve"))}))
    os.replace(tmp, d / "confirm_decision.json")
    return {"success": True}


# Any logged-in user's own notifications — same error/order scan as the admin
# feed above, just scoped to one account instead of every user. Uses
# get_effective_user so an admin "acting as" someone sees that user's
# notifications, same as every other trading route already does.
@app.get("/api/notifications")
def my_notifications(user=Depends(get_effective_user)):
    items = _notifications_for_user(user)
    items.sort(key=lambda it: it["timestamp"] or "", reverse=True)
    return {"success": True, "items": items[:300]}


@app.post("/api/admin/users")
def admin_create_user(payload: dict = Body(...), admin=Depends(auth.require_admin)):
    username = payload.get("username")
    password = payload.get("password")
    if not username or not password:
        raise HTTPException(400, "username and password required")

    account_dir = SMARTAPI_DIR / "accounts" / username
    if account_dir.exists():
        raise HTTPException(409, f"account directory already exists for {username!r}")

    angelone = payload.get("angelone")  # {api_key, user_id, password, totp} or falsy for demo mode
    telegram = payload.get("telegram")  # {bot_token, chatids} or falsy to skip
    webview_port, ai_port = _next_ports()
    account_dir.mkdir(parents=True)
    (account_dir / "document.py").write_text(_document_py_content(angelone, telegram))
    (account_dir / "auto_trade.json").write_text(json.dumps(INDIA_DEFAULT_CONFIG, indent=4))

    include_crypto = bool(payload.get("include_crypto"))
    crypto_port = None
    crypto_account_dir = None
    if include_crypto:
        deltaex = payload.get("deltaex")  # {api_key, api_secret} or falsy for demo mode
        crypto_port = _next_crypto_port(webview_port + 1)
        crypto_account_dir = CRYPTO_DIR / "accounts" / username
        crypto_account_dir.mkdir(parents=True)
        (crypto_account_dir / "document.py").write_text(_crypto_document_py_content(deltaex))
        (crypto_account_dir / "auto_trade_crypto.json").write_text(json.dumps(CRYPTO_DEFAULT_CONFIG, indent=4))

    auth.create_user(username, password, webview_port, ai_port, crypto_port=crypto_port)

    # Real broker logins get rate-limited by AngelOne if fired too close together
    # (confirmed — "Access denied because of exceeding access rate") — stagger
    # them. Demo accounts skip the broker login entirely, so no need to wait.
    # DeltaEx (crypto) has no such login step, so no staggering needed there.
    webview_proc = _start_bot_process("webviewdataapi.py", SMARTAPI_DIR, account_dir, webview_port)
    time.sleep(1.5 if not angelone else 8)
    webview_alive = webview_proc.poll() is None

    ai_proc = _start_bot_process("ai_order_service.py", SMARTAPI_DIR, account_dir, ai_port)
    time.sleep(1.5 if not angelone else 3)
    ai_alive = ai_proc.poll() is None

    result = {
        "success": True, "username": username, "webview_port": webview_port, "ai_port": ai_port,
        "webview_alive": webview_alive, "ai_alive": ai_alive,
    }

    if payload.get("include_india_strategy"):
        storesupportzone_proc = _start_bot_process("storesupportzone.py", SMARTAPI_DIR, account_dir)
        time.sleep(1.5 if not angelone else 8)
        store_exit_proc = _start_bot_process("store_exit.py", SMARTAPI_DIR, account_dir)
        time.sleep(1.5 if not angelone else 8)
        result.update({
            "storesupportzone_alive": storesupportzone_proc.poll() is None,
            "store_exit_alive": store_exit_proc.poll() is None,
        })

    if telegram and telegram.get("bot_token"):
        telegram_proc = _start_bot_process("telegrambot.py", SMARTAPI_DIR / "treadingbot", account_dir)
        time.sleep(3)
        result["telegram_alive"] = telegram_proc.poll() is None

    if include_crypto:
        crypto_dashboard_proc = _start_bot_process("webviewdataapi.py", CRYPTO_DIR, crypto_account_dir, crypto_port)
        time.sleep(1.5)
        crypto_strategy_proc = _start_bot_process("stetergy.py", CRYPTO_DIR, crypto_account_dir)
        time.sleep(1.5)
        crypto_exit_proc = _start_bot_process("stetergy_exit.py", CRYPTO_DIR, crypto_account_dir)
        time.sleep(1.5)
        result.update({
            "crypto_port": crypto_port,
            "crypto_dashboard_alive": crypto_dashboard_proc.poll() is None,
            "crypto_strategy_alive": crypto_strategy_proc.poll() is None,
            "crypto_exit_alive": crypto_exit_proc.poll() is None,
        })

    return result


@app.get("/api/admin/signups")
def admin_list_signups(admin=Depends(auth.require_admin)):
    return {"success": True, "signups": [dict(r) for r in auth.list_signups()]}


# Approve = what admin_create_user does for a demo account with no crypto and
# no auto-strategy: account dir + paper config, then the dashboard and AI bots.
# The user turns on strategy/crypto/live keys themselves afterwards.
@app.post("/api/admin/signups/{username}/approve")
def admin_approve_signup(username: str, admin=Depends(auth.require_admin)):
    account_dir = SMARTAPI_DIR / "accounts" / username
    if not USERNAME_RE.match(username) or account_dir.exists():
        raise HTTPException(409, f"can't create an account directory for {username!r}")
    webview_port, ai_port = _next_ports()
    if not auth.approve_signup(username, webview_port, ai_port):
        raise HTTPException(404, f"no pending signup {username!r}")
    account_dir.mkdir(parents=True)
    (account_dir / "document.py").write_text(_document_py_content(None))
    (account_dir / "auto_trade.json").write_text(json.dumps(INDIA_DEFAULT_CONFIG, indent=4))
    webview_proc = _start_bot_process("webviewdataapi.py", SMARTAPI_DIR, account_dir, webview_port)
    time.sleep(1.5)
    ai_proc = _start_bot_process("ai_order_service.py", SMARTAPI_DIR, account_dir, ai_port)
    time.sleep(1.5)
    return {"success": True, "username": username, "webview_alive": webview_proc.poll() is None, "ai_alive": ai_proc.poll() is None}


@app.delete("/api/admin/signups/{username}")
def admin_reject_signup(username: str, admin=Depends(auth.require_admin)):
    if not auth.delete_signup(username):
        raise HTTPException(404, f"no pending signup {username!r}")
    return {"success": True}


# "Broker Account" tab: users add their own AngelOne / Delta Exchange keys.
# Same save + bot-restart path as the admin Manage screen, but the browser
# never gets secrets back (only whether they're set), and the user's Telegram
# settings are carried over untouched. Saving keys alone never trades real
# money: withmoney in the trading settings stays off until the user turns it on.
def _secret_fields(payload, names):
    vals = {n: payload.get(n) for n in names}
    if not all(isinstance(v, str) and v.strip() and len(v) <= 200 for v in vals.values()):
        raise HTTPException(400, "Fill in every field")
    return {n: v.strip() for n, v in vals.items()}


def _mask(v):
    return f"••••{v[-4:]}" if v else ""


@app.get("/api/account/broker")
def my_broker(user=Depends(get_effective_user)):
    india = _read_document_py(_managed_account_dir(SMARTAPI_DIR, user["username"])) or {"demo_mode": True}
    crypto = None
    if user["crypto_port"] is not None:
        crypto = _read_crypto_document_py(_managed_account_dir(CRYPTO_DIR, user["username"]))
    return {
        "success": True,
        "india": {"live": not india["demo_mode"], "user_id": india.get("user_id", ""), "api_key": _mask(india.get("api_key", ""))},
        "crypto": {"live": bool(crypto) and not crypto["demo_mode"], "provisioned": crypto is not None,
                   "api_key": _mask((crypto or {}).get("api_key", ""))},
    }


@app.put("/api/account/broker/india")
def my_broker_india(payload: dict = Body(...), user=Depends(get_effective_user)):
    account_dir = _managed_account_dir(SMARTAPI_DIR, user["username"])
    doc = _read_document_py(account_dir)
    if doc is None:
        raise HTTPException(404, "no India account for this user")
    angelone = _secret_fields(payload, ("api_key", "user_id", "password", "totp")) if payload.get("live") else None
    return admin_update_credentials(user["username"], {
        "angelone": angelone,
        "telegram": {"bot_token": doc["bot_token"], "chatids": doc["chatids"]},
        # a running strategy only reads document.py at startup: restart it so it uses the new keys
        "enable_strategy": _pid_alive(account_dir, "storesupportzone.py"),
    }, admin=None)


@app.put("/api/account/broker/crypto")
def my_broker_crypto(payload: dict = Body(...), user=Depends(get_effective_user)):
    deltaex = _secret_fields(payload, ("api_key", "api_secret")) if payload.get("live") else None
    return admin_update_crypto_credentials(user["username"], {"deltaex": deltaex}, admin=None)


# AngelOne credentials are stored in plaintext in document.py by necessity —
# the broker login needs the real password — so unlike the app login (hashed,
# unrecoverable), an admin who already has filesystem access to that file can
# just as well view/edit it here. Used both to fill in a demo account's real
# credentials later and to rotate an existing account's password/TOTP secret.
@app.get("/api/admin/users/{username}/credentials")
def admin_get_credentials(username: str, admin=Depends(auth.require_admin)):
    creds = _read_document_py(_managed_account_dir(SMARTAPI_DIR, username))
    if creds is None:
        raise HTTPException(404, f"no account directory for {username!r}")
    return {"success": True, **creds}


@app.put("/api/admin/users/{username}/credentials")
def admin_update_credentials(username: str, payload: dict = Body(...), admin=Depends(auth.require_admin)):
    account_dir = _managed_account_dir(SMARTAPI_DIR, username)
    if not account_dir.exists():
        raise HTTPException(404, f"no account directory for {username!r}")
    user_row = next((u for u in auth.list_users() if u["username"] == username), None)
    if user_row is None:
        raise HTTPException(404, f"no such user {username!r}")

    angelone = payload.get("angelone")
    telegram = payload.get("telegram")
    (account_dir / "document.py").write_text(_document_py_content(angelone, telegram))

    # document.py is only read at process startup, so the bots need restarting
    # for new/changed credentials (or a demo <-> live switch) to take effect.
    _kill_port(user_row["webview_port"])
    _kill_port(user_row["ai_port"])
    webview_proc = _start_bot_process("webviewdataapi.py", SMARTAPI_DIR, account_dir, user_row["webview_port"])
    time.sleep(1.5 if not angelone else 8)
    webview_alive = webview_proc.poll() is None

    ai_proc = _start_bot_process("ai_order_service.py", SMARTAPI_DIR, account_dir, user_row["ai_port"])
    time.sleep(1.5 if not angelone else 3)
    ai_alive = ai_proc.poll() is None

    result = {"success": True, "webview_alive": webview_alive, "ai_alive": ai_alive}

    # Explicit opt-in only — a credentials-only update (e.g. just rotating a
    # password) shouldn't silently start a real-money auto-strategy loop.
    if payload.get("enable_strategy"):
        _kill_pid(account_dir, "storesupportzone.py")
        _kill_pid(account_dir, "store_exit.py")
        storesupportzone_proc = _start_bot_process("storesupportzone.py", SMARTAPI_DIR, account_dir)
        time.sleep(1.5 if not angelone else 8)
        store_exit_proc = _start_bot_process("store_exit.py", SMARTAPI_DIR, account_dir)
        time.sleep(1.5 if not angelone else 8)
        result.update({
            "storesupportzone_alive": storesupportzone_proc.poll() is None,
            "store_exit_alive": store_exit_proc.poll() is None,
        })

    # Same explicit opt-in as enable_strategy above — restarting picks up a
    # newly-added/changed bot_token or chatids (document.py is only read at
    # process startup), but shouldn't happen just because credentials were
    # saved for an unrelated reason.
    if payload.get("enable_telegram") and telegram and telegram.get("bot_token"):
        _kill_pid(account_dir, "telegrambot.py")
        telegram_proc = _start_bot_process("telegrambot.py", SMARTAPI_DIR / "treadingbot", account_dir)
        time.sleep(3)
        result["telegram_alive"] = telegram_proc.poll() is None

    return result


# DeltaEx (crypto) credentials work the same way as AngelOne's above — plaintext
# by necessity, viewable/editable by an admin who already has filesystem access.
# Unlike the india side, a user might not have a crypto account at all yet
# (crypto_port is NULL) — GET reports that instead of 404ing, so the frontend
# can render an empty "not set up" form rather than an error.
@app.get("/api/admin/users/{username}/crypto-credentials")
def admin_get_crypto_credentials(username: str, admin=Depends(auth.require_admin)):
    user_row = next((u for u in auth.list_users() if u["username"] == username), None)
    if user_row is None or user_row["crypto_port"] is None:
        return {"success": True, "provisioned": False, "demo_mode": True, "api_key": "", "api_secret": ""}
    # _managed_account_dir falls back to CRYPTO_DIR itself for chetan's legacy
    # root crypto account (no accounts/chetan/ dir) — same resolution every
    # other admin bot-management endpoint already uses. Gated on crypto_port
    # being set (not just directory existence) so a genuinely new user with no
    # crypto folder yet never falls back to reading chetan's document.py.
    creds = _read_crypto_document_py(_managed_account_dir(CRYPTO_DIR, username))
    if creds is None:
        return {"success": True, "provisioned": False, "demo_mode": True, "api_key": "", "api_secret": ""}
    return {"success": True, "provisioned": True, **creds}


@app.put("/api/admin/users/{username}/crypto-credentials")
def admin_update_crypto_credentials(username: str, payload: dict = Body(...), admin=Depends(auth.require_admin)):
    user_row = next((u for u in auth.list_users() if u["username"] == username), None)
    if user_row is None:
        raise HTTPException(404, f"no such user {username!r}")

    deltaex = payload.get("deltaex")
    is_new = user_row["crypto_port"] is None

    if is_new:
        crypto_account_dir = CRYPTO_DIR / "accounts" / username
        crypto_port = _next_crypto_port(user_row["webview_port"] + 1)
        crypto_account_dir.mkdir(parents=True, exist_ok=True)
        (crypto_account_dir / "auto_trade_crypto.json").write_text(json.dumps(CRYPTO_DEFAULT_CONFIG, indent=4))
        auth.set_crypto_port(username, crypto_port)
    else:
        # crypto_port already set here, so this can only be a real managed
        # account or chetan's legacy root — safe to fall back to CRYPTO_DIR
        # itself (see admin_get_crypto_credentials above for why that fallback
        # would be unsafe for a genuinely brand-new, not-yet-provisioned user).
        crypto_account_dir = _managed_account_dir(CRYPTO_DIR, username)
        crypto_port = user_row["crypto_port"]
        _kill_port(crypto_port)
        _kill_pid(crypto_account_dir, "stetergy.py")
        _kill_pid(crypto_account_dir, "stetergy_exit.py")

    (crypto_account_dir / "document.py").write_text(_crypto_document_py_content(deltaex))

    dashboard_proc = _start_bot_process("webviewdataapi.py", CRYPTO_DIR, crypto_account_dir, crypto_port)
    time.sleep(1.5)
    strategy_proc = _start_bot_process("stetergy.py", CRYPTO_DIR, crypto_account_dir)
    time.sleep(1.5)
    # stetergy_exit.py does `from stetergy import ...`, so it needs stetergy.py's
    # module-level setup (DeltaEx client, etc.) to finish first — same 1.5s gap
    # as between the dashboard and strategy starts above.
    exit_proc = _start_bot_process("stetergy_exit.py", CRYPTO_DIR, crypto_account_dir)
    time.sleep(1.5)

    return {
        "success": True, "crypto_port": crypto_port,
        "crypto_dashboard_alive": dashboard_proc.poll() is None,
        "crypto_strategy_alive": strategy_proc.poll() is None,
        "crypto_exit_alive": exit_proc.poll() is None,
    }


# The always-on auto-trading loops only — dashboards/AI-order bots restart
# as a side effect of saving credentials above, but these three place/exit
# real trades on their own, so an admin needs to stop or restart just one of
# them without touching credentials at all.
STRATEGY_BOTS = {
    "storesupportzone": (SMARTAPI_DIR, "storesupportzone.py"),
    "store_exit": (SMARTAPI_DIR, "store_exit.py"),
    "crypto_strategy": (CRYPTO_DIR, "stetergy.py"),
    "crypto_exit": (CRYPTO_DIR, "stetergy_exit.py"),
}


@app.post("/api/admin/users/{username}/bots/{bot}/stop")
def admin_stop_strategy_bot(username: str, bot: str, admin=Depends(auth.require_admin)):
    if bot not in STRATEGY_BOTS:
        raise HTTPException(404, "unknown bot")
    base_dir, script_name = STRATEGY_BOTS[bot]
    account_dir = _managed_account_dir(base_dir, username)
    _kill_pid(account_dir, script_name)
    return {"success": True, "alive": _pid_alive(account_dir, script_name)}


@app.post("/api/admin/users/{username}/bots/{bot}/restart")
def admin_restart_strategy_bot(username: str, bot: str, admin=Depends(auth.require_admin)):
    if bot not in STRATEGY_BOTS:
        raise HTTPException(404, "unknown bot")
    base_dir, script_name = STRATEGY_BOTS[bot]
    account_dir = _managed_account_dir(base_dir, username)
    if not account_dir.exists():
        raise HTTPException(404, f"no account directory for {username!r}")
    _kill_pid(account_dir, script_name)
    proc = _start_bot_process(script_name, base_dir, account_dir)
    time.sleep(2)
    return {"success": True, "alive": proc.poll() is None}


# One click for every user's auto-strategy + auto-exit (Admin → Users → "Restart all
# strategy + exit bots", ?market=india, the default; "... crypto ..." buttons send
# ?market=crypto). Same steps as the per-bot Restart above: kill the tracked PID first,
# so a restart never leaves a duplicate. A real India account logs in to AngelOne on
# start (login limit ~1/s), so its bots are spaced 8s apart like start.sh; demo and
# crypto accounts 2s. Accounts without that market's settings file are skipped.
BULK_BOTS = {
    "india": (SMARTAPI_DIR, "auto_trade.json", ("storesupportzone", "store_exit")),
    "crypto": (CRYPTO_DIR, "auto_trade_crypto.json", ("crypto_strategy", "crypto_exit")),
}


def _bulk_accounts(market):
    """(username, account_dir) for every account that trades `market`, each folder once.
    Crypto: only users with a crypto account. _managed_account_dir falls back to the
    shared root (chetan's) for a user without one, which would restart chetan's bots
    once per such user."""
    if market not in BULK_BOTS:
        raise HTTPException(400, "market must be india or crypto")
    base_dir, cfg_file, _ = BULK_BOTS[market]
    seen = set()
    for u in auth.list_users():
        if market == "crypto" and u["crypto_port"] is None:
            continue
        account_dir = _managed_account_dir(base_dir, u["username"])
        if account_dir in seen or not (account_dir / cfg_file).exists():
            continue
        seen.add(account_dir)
        yield u["username"], account_dir


@app.post("/api/admin/bots/restart-all")
def admin_restart_all_strategy_bots(market: str = "india", users: str = None, admin=Depends(auth.require_admin)):
    # users = comma list from the Admin "choose users" dialog; omitted = every account.
    only = set(users.split(",")) if users is not None else None
    results = []
    for username, account_dir in _bulk_accounts(market):
        if only is not None and username not in only:
            continue
        doc = _read_document_py(account_dir) if market == "india" else None
        gap = 8 if doc and not doc["demo_mode"] else 2
        for bot in BULK_BOTS[market][2]:
            base_dir, script_name = STRATEGY_BOTS[bot]
            _kill_pid(account_dir, script_name)
            proc = _start_bot_process(script_name, base_dir, account_dir)
            time.sleep(gap)
            results.append({"user": username, "bot": bot, "alive": proc.poll() is None})
    return {"success": True, "market": market, "results": results}


# Admin → Users → "Stop all ... strategy + exit bots": the per-bot Stop above, for
# every account of that market. Open positions stay in the database and are picked
# up again by the next start, but nothing watches them meanwhile.
@app.post("/api/admin/bots/stop-all")
def admin_stop_all_strategy_bots(market: str = "india", admin=Depends(auth.require_admin)):
    results = []
    for username, account_dir in _bulk_accounts(market):
        for bot in BULK_BOTS[market][2]:
            base_dir, script_name = STRATEGY_BOTS[bot]
            _kill_pid(account_dir, script_name)
            results.append({"user": username, "bot": bot, "alive": _pid_alive(account_dir, script_name)})
    return {"success": True, "market": market, "results": results}


@app.post("/api/admin/users/{username}/reset-password")
def admin_reset_password(username: str, payload: dict = Body(...), admin=Depends(auth.require_admin)):
    new_password = payload.get("password")
    if not new_password:
        raise HTTPException(400, "password required")
    auth.set_password(username, new_password)
    auth.delete_sessions_for_user(username)  # force re-login with the new password
    return {"success": True}


# get_hist() opens a websocket on whatever instance calls it. A single shared
# instance across concurrent requests races on the same connection and
# corrupts data (confirmed); a fresh instance per request with no cap fixes
# that but opens too many simultaneous anonymous websockets and TradingView
# starts dropping them ("Connection to remote host was lost", confirmed).
# Bounded concurrency avoids both: cap simultaneous connections, still allow
# multiple chart panes to load in parallel instead of one queue.
# ponytail: fixed ceiling of 4, tune (or make a queue) if panes/users grow.
tv_slots = threading.Semaphore(4)

# With multiple users' storesupportzone.py/stetergy.py strategy loops now all
# polling /api/quote independently, several accounts asking for the same
# symbol (NIFTY, a shared option strike, ...) within the same few seconds is
# common — confirmed directly: this saturated tv_slots and caused TradingView
# connection timeouts even for plain NSE:NIFTY. A short cache collapses that
# redundant demand into one real fetch per symbol per window, without
# touching tv_slots' own limit (raising that risks the exact connection-drop
# failure it exists to prevent).
_quote_cache = {}  # symbol -> (fetched_at, response_dict)
QUOTE_CACHE_TTL = 3


def _cached_quote(symbol):
    cached = _quote_cache.get(symbol)
    if cached and time.time() - cached[0] < QUOTE_CACHE_TTL:
        return cached[1]
    df = fetch(symbol, "1", 1)
    ts, r = df.index[-1], df.iloc[-1]
    result = {"success": True, "time": epoch(ts), "open": r.open, "high": r.high, "low": r.low, "close": r.close}
    _quote_cache[symbol] = (time.time(), result)
    return result

RESOLUTIONS = {
    "1": Interval.in_1_minute,
    "5": Interval.in_5_minute,
    "15": Interval.in_15_minute,
    "60": Interval.in_1_hour,
    "240": Interval.in_4_hour,
    "D": Interval.in_daily,
}


SEARCH_URL = "https://symbol-search.tradingview.com/symbol_search/?text={}&hl=1&exchange={}&lang=en&type={}&domain=production"
# tvDatafeed's own search_symbol() omits these and TradingView 403s without them.
SEARCH_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://www.tradingview.com/",
    "Origin": "https://www.tradingview.com",
}


def parse_symbol(symbol: str):
    exchange, sep, sym = symbol.partition(":")
    return (exchange, sym) if sep else ("NSE", symbol)


def epoch(ts):
    # tvDatafeed builds naive local-time datetimes, but pandas.Timestamp.timestamp()
    # treats naive timestamps as UTC (unlike stdlib datetime) — silently shifting every
    # bar by the local UTC offset. to_pydatetime() interprets it as local time correctly.
    return int(ts.to_pydatetime().timestamp())


# AngelOne's own real-time data for anything the shared broker session can
# resolve (indices, their options, NSE/BSE equities) — instead of
# TvDatafeed's anonymous no-login feed, confirmed via /api/quote to run
# ~15 minutes behind wall-clock time (the SEBI-mandated delay for
# unlicensed real-time redistribution). Reuses live_feed.resolve() (already
# used for live tick websockets) to turn any TradingView-format symbol
# string into Angel One's own (exchange_type, token), then the same
# get_historical_candles() the bots' demo-account data already goes
# through. Only "240" (4-hour) has no native AngelOne interval and no
# resampling layer here — that one resolution still falls back to
# TvDatafeed below, everything else prefers this.
ANGEL_INTERVAL = {"1": "ONE_MINUTE", "5": "FIVE_MINUTE", "15": "FIFTEEN_MINUTE", "60": "ONE_HOUR", "D": "ONE_DAY"}
ANGEL_MINUTES = {"1": 1, "5": 5, "15": 15, "60": 60, "D": 1440}
_EXCHANGE_TYPE_REV = {v: k for k, v in {**live_feed.EXCHANGE_TYPE, **live_feed.EXCHANGE_TYPE_FO}.items()}


def _fetch_angel(symbol: str, resolution: str, n_bars: int):
    angel_interval = ANGEL_INTERVAL.get(resolution)
    if angel_interval is None:
        return None
    resolved = live_feed.resolve(symbol)
    if resolved is None:
        return None
    exchange_type, token = resolved
    exch_seg = _EXCHANGE_TYPE_REV.get(exchange_type)
    if exch_seg is None:
        return None
    to_date = datetime.now()
    # x2 alone covers ~1 trading day of 1m bars: after a weekend/holiday the chart got 167, not 500.
    from_date = to_date - max(timedelta(minutes=ANGEL_MINUTES[resolution] * n_bars * 2), timedelta(days=7))
    try:
        data = live_feed.get_historical_candles(
            exch_seg, token, angel_interval,
            from_date.strftime("%Y-%m-%d %H:%M"), to_date.strftime("%Y-%m-%d %H:%M"),
        )
    except Exception:
        return None
    if not data:
        return None
    df = pd.DataFrame(data, columns=["datetime", "open", "high", "low", "close", "volume"]).tail(n_bars)
    df["datetime"] = pd.to_datetime(df["datetime"])
    df.set_index("datetime", inplace=True)
    return df


def fetch(symbol: str, resolution: str, n_bars: int):
    angel_df = _fetch_angel(symbol, resolution, n_bars)
    if angel_df is not None and not angel_df.empty:
        return angel_df
    interval = RESOLUTIONS.get(resolution)
    if interval is None:
        raise HTTPException(400, f"unsupported resolution '{resolution}'")
    exchange, sym = parse_symbol(symbol)
    with tv_slots:
        df = TvDatafeed().get_hist(symbol=sym, exchange=exchange, interval=interval, n_bars=n_bars)
    if df is None or df.empty:
        raise HTTPException(502, "no data returned")
    return df


# DeltaEx's own option contracts (e.g. "C-BTC-80000-290826") aren't listed
# on TradingView at all (it only has CME's unrelated bitcoin options), so
# /api/ohlcv and /api/quote route these to DeltaEx's own public candle/ticker
# API instead of fetch()/TvDatafeed — same public data crypto/stetergy.py
# already reads directly, no login needed.
DELTA_OPTION_RE = re.compile(r"^[CP]-(BTC|ETH)-\d+-\d{6}$")
# The crypto bot's futures ("Trade in: Futures") trade DeltaEx's own perpetuals;
# the chart opens them as DELTA:BTCUSD / DELTA:ETHUSD (their own candles, not Binance's).
DELTA_PERPETUALS = {"DELTA:BTCUSD": "BTCUSD", "DELTA:ETHUSD": "ETHUSD", "DELTA:XAUTUSD": "XAUTUSD"}  # XAUT = gold


def _delta_symbol(symbol):
    """DeltaEx symbol to fetch for a chart symbol, or None for everything else."""
    return symbol if DELTA_OPTION_RE.match(symbol) else DELTA_PERPETUALS.get(symbol)
DELTA_RESOLUTION_MAP = {"1": "1m", "5": "5m", "15": "15m", "60": "1h", "240": "4h", "D": "1d"}
DELTA_RESOLUTION_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


def _fetch_delta_ohlcv(symbol, resolution, count):
    delta_res = DELTA_RESOLUTION_MAP.get(resolution)
    if delta_res is None:
        raise HTTPException(400, f"unsupported resolution '{resolution}'")
    end = int(time.time())
    start = end - DELTA_RESOLUTION_SECONDS[delta_res] * count
    resp = requests.get("https://cdn.india.deltaex.org/v2/history/candles", params={
        "resolution": delta_res, "symbol": symbol, "start": start, "end": end,
    }, timeout=15)
    data = resp.json()
    if not data.get("success"):
        raise HTTPException(502, "delta candle fetch failed")
    return sorted(data.get("result", []), key=lambda c: c["time"])


@app.get("/api/ohlcv")
def ohlcv(symbol: str = "NSE:NIFTY", resolution: str = "1", count: int = 500):
    if _delta_symbol(symbol):
        candles = _fetch_delta_ohlcv(_delta_symbol(symbol), resolution, count)
        bars = [{"time": c["time"], "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]} for c in candles]
        return {"success": True, "bars": bars}
    df = fetch(symbol, resolution, count)
    bars = [
        {"time": epoch(ts), "open": r.open, "high": r.high, "low": r.low, "close": r.close}
        for ts, r in df.iterrows()
    ]
    return {"success": True, "bars": bars}


@app.get("/api/quote")
def quote(symbol: str = "NSE:NIFTY"):
    if _delta_symbol(symbol):
        resp = requests.get(f"https://cdn.india.deltaex.org/v2/tickers/{_delta_symbol(symbol)}", timeout=10)
        result = resp.json().get("result")
        if not result:
            raise HTTPException(502, "no data returned")
        return {
            "success": True, "time": int(time.time()),
            "open": result.get("open"), "high": result.get("high"),
            "low": result.get("low"), "close": result.get("close"),
        }
    return _cached_quote(symbol)


# Historical candles for demo accounts' get_pre_historical_data()/
# get_historical_data() (storesupportzone.py/store_exit.py) — they have no
# broker session of their own, and anonymous TradingView doesn't resolve
# NFO/BFO option contracts. Backed by the same shared Angel One session
# live_feed.py already authenticates for live ticks (see its
# get_historical_candles()). Cached briefly since several demo accounts can
# ask for the same/overlapping window within seconds of each other, and
# AngelOne's own historical API is rate-limited per second.
# Kept short so the newest (still-forming) candle is at most a few seconds
# old. Live prices never come from here (ltpData / the tick websocket).
# One lock per key: bots asking for the same candles at the same moment wait
# for the first fetch instead of each calling AngelOne.
# One fetch per contract, not per window: the entry bot asks from yesterday
# 09:15 and the exit bot from today 09:15, which used to be two AngelOne calls.
# The cache holds the widest window asked for (within 2 days) and each caller
# gets its slice.
_candle_cache = {}  # (exch_seg, token, interval) -> (fetched_at, from_date, candles)
_candle_key_locks = {}
_candle_key_locks_lock = threading.Lock()
CANDLE_CACHE_TTL = 5


def _candles_since(candles, from_date):
    # candle time "2026-10-05T09:15:00+05:30" vs from_date "2026-10-05 09:15"
    if not candles:
        return candles  # None = AngelOne had no data, passed on as before
    return [c for c in candles if str(c[0])[:16].replace("T", " ") >= from_date[:16]]


@app.get("/api/historical-candle")
def historical_candle(exch_seg: str, token: str, interval: str, from_date: str, to_date: str):
    key = (exch_seg, token, interval)
    with _candle_key_locks_lock:
        key_lock = _candle_key_locks.setdefault(key, threading.Lock())
    with key_lock:
        cached = _candle_cache.get(key)
        if cached and time.time() - cached[0] < CANDLE_CACHE_TTL and cached[1] <= from_date:
            return {"success": True, "data": _candles_since(cached[2], from_date)}
        start = from_date
        if cached and cached[1] < from_date and cached[1][:10] >= (
                datetime.strptime(from_date[:10], "%Y-%m-%d") - timedelta(days=2)).strftime("%Y-%m-%d"):
            start = cached[1]  # keep fetching the wider window the other bot needs
        try:
            candles = live_feed.get_historical_candles(exch_seg, token, interval, start, to_date)
        except Exception as e:
            raise HTTPException(502, f"historical candle fetch failed: {e}")
        _candle_cache[key] = (time.time(), start, candles)
    return {"success": True, "data": _candles_since(candles, from_date)}


# REST LTP on the shared AngelOne session, for an exit bot whose websocket tick
# is missing or stale (store_exit.get_ltp_data -> live_ltp_client.get_rest_ltp):
# better a fresh REST price than exiting on an old tick. Cached 2s per token so a
# feed outage, with every demo bot falling back at once, stays under ltpData's ~10/s.
_ltp_cache = {}  # token -> (fetched_at, ltp)
LTP_CACHE_TTL = 2
_ltp_stats = {"ws": 0, "rest": 0}  # where /api/ltp answers came from, see /api/ltp/stats


@app.get("/api/ltp/stats")
def ltp_stats():
    return {**_ltp_stats, "subscribed": len(live_feed._subs), "connected": live_feed._sws is not None,
            "last_msg_age": round(time.time() - live_feed._last_msg, 1) if live_feed._last_msg else None}


@app.get("/api/ltp")
def rest_ltp(exch_seg: str, symbol: str, token: str):
    cached = _ltp_cache.get(token)
    if cached and time.time() - cached[0] < LTP_CACHE_TTL:
        return {"success": True, "ltp": cached[1]}
    try:  # shared websocket first (no REST call); None = not trustworthy yet -> REST below
        price = live_feed.price(exch_seg, token)
    except Exception as e:
        print("live feed price failed:", e)
        price = None
    if price is not None:
        _ltp_stats["ws"] += 1
        _ltp_cache[token] = (time.time(), price)
        return {"success": True, "ltp": price}
    _ltp_stats["rest"] += 1
    try:
        price = float(live_feed._get_rest_session().ltpData(exch_seg, symbol, token)["data"]["ltp"])
    except Exception as e:
        raise HTTPException(502, f"ltp fetch failed: {e}")
    _ltp_cache[token] = (time.time(), price)
    return {"success": True, "ltp": price}


# Live ticks via SmartAPI's websocket, for the chart's "Live" toggle. If the
# symbol isn't resolvable on SmartAPI (resolve() returns None — e.g. crypto,
# unlisted contracts) try Delta Exchange's public ticker feed instead; if
# that isn't resolvable either the socket closes and the frontend falls back
# to polling /api/quote as before. Both feeds are shared/anonymous market
# data, unrelated to any user's own account.
@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket, symbol: str = "NSE:NIFTY"):
    await websocket.accept()
    resolved = await asyncio.to_thread(live_feed.resolve, symbol)
    if resolved is not None:
        exchange_type, token = resolved
        queue = await live_feed.subscribe(exchange_type, token)
        try:
            while True:
                tick = await queue.get()
                await websocket.send_json({
                    "price": tick["last_traded_price"] / 100,
                    "time": tick["exchange_timestamp"] // 1000,
                })
        except WebSocketDisconnect:
            pass
        finally:
            live_feed.unsubscribe(token, queue)
        return

    delta_symbol = crypto_live_feed.resolve(symbol)
    if delta_symbol is None:
        await websocket.close(code=4004)
        return
    queue = await crypto_live_feed.subscribe(delta_symbol)
    try:
        while True:
            tick = await queue.get()
            await websocket.send_json(tick)
    except WebSocketDisconnect:
        pass
    finally:
        crypto_live_feed.unsubscribe(delta_symbol, queue)


# For callers that already have Angel One's own (exch_seg, token) — the bot
# scripts always do, from their own scrip-master lookups — rather than a
# TradingView symbol string. Skips live_feed.resolve() entirely, so there's
# no TradingView symbol-format/exchange-prefix guessing (that mismatch is
# what made the /api/quote-based fallback unreliable for option contracts).
@app.websocket("/ws/live-token")
async def ws_live_token(websocket: WebSocket, exch_seg: str, token: str):
    await websocket.accept()
    exchange_type = live_feed.EXCHANGE_TYPE_FO.get(exch_seg) or live_feed.EXCHANGE_TYPE.get(exch_seg)
    if exchange_type is None:
        await websocket.close(code=4004)
        return
    queue = await live_feed.subscribe(exchange_type, token)
    try:
        while True:
            tick = await queue.get()
            await websocket.send_json({
                "price": tick["last_traded_price"] / 100,
                "time": tick["exchange_timestamp"] // 1000,
            })
    except WebSocketDisconnect:
        pass
    finally:
        live_feed.unsubscribe(token, queue)


@app.get("/api/search")
def search(query: str, exchange: str = "", type: str = ""):
    if not query:
        return {"success": True, "results": []}
    url = SEARCH_URL.format(query, exchange, type)
    resp = requests.get(url, headers=SEARCH_HEADERS, timeout=10)
    if resp.status_code != 200:
        raise HTTPException(502, "symbol search failed")
    results = [
        {
            "symbol": item["symbol"].replace("<em>", "").replace("</em>", ""),
            "description": item.get("description", "").replace("<em>", "").replace("</em>", ""),
            "exchange": item.get("exchange", ""),
            "type": item.get("type", ""),
        }
        for item in resp.json()
    ]
    return {"success": True, "results": results}


# TradingView doesn't list DeltaEx's own option contracts at all (it only has
# CME's bitcoin options — a different, unrelated product), so this hits
# DeltaEx's own public product listing instead of the TradingView search
# above. No login needed — same public market data every account already
# uses for LTP/candles.
DELTA_PRODUCTS_URL = "https://cdn.india.deltaex.org/v2/products"


@app.get("/api/crypto/search")
def crypto_search(query: str = "", underlying: str = "BTC"):
    resp = requests.get(DELTA_PRODUCTS_URL, params={
        "contract_types": "call_options,put_options",
        "underlying_asset_symbols": underlying,
    }, timeout=10)
    if resp.status_code != 200:
        raise HTTPException(502, "crypto symbol search failed")
    query = query.strip().lower()
    results = []
    for p in resp.json().get("result", []):
        if p.get("state") != "live":
            continue
        if query and query not in p["symbol"].lower() and query not in str(p.get("strike_price", "")):
            continue
        results.append({
            "symbol": p["symbol"],
            "description": p.get("description", ""),
            "type": "call" if p.get("contract_type") == "call_options" else "put",
            "strike": p.get("strike_price"),
            "expiry": p.get("settlement_time"),
        })
    results.sort(key=lambda r: (r["expiry"], float(r["strike"])))
    return {"success": True, "results": results[:100]}


# TradingView's search only returns individual strikes, not a chain listing —
# there's no "give me the whole chain" endpoint. So: find the nearest expiry
# by searching one ATM strike, then generate the rest of the ladder ourselves
# and fetch each leg's price directly, same as /api/quote does per-symbol.
# ponytail: hardcoded step per index; unlisted underlyings default to 50.
STRIKE_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "FINNIFTY": 50, "SENSEX": 100, "MIDCPNIFTY": 25}


@app.get("/api/option-chain")
def option_chain(underlying: str = "NIFTY", exchange: str = "NSE", strikes: int = 5):
    spot_df = fetch(f"{exchange}:{underlying}", "1", 1)
    spot = float(spot_df.iloc[-1].close)

    step = STRIKE_STEP.get(underlying, 50)
    atm = round(spot / step) * step

    probe_url = SEARCH_URL.format(f"{underlying} {atm} CE", exchange, "options")
    resp = requests.get(probe_url, headers=SEARCH_HEADERS, timeout=10)
    items = resp.json() if resp.status_code == 200 else []
    if not items:
        raise HTTPException(404, f"no listed options found for {underlying} on {exchange}")
    probe_symbol = items[0]["symbol"].replace("<em>", "").replace("</em>", "")
    match = re.search(r"[CP]\d+$", probe_symbol)
    prefix = probe_symbol[: match.start()]

    strike_list = [atm + i * step for i in range(-strikes, strikes + 1)]

    def leg(strike, side):
        symbol = f"{prefix}{side}{strike}"
        try:
            df = fetch(f"{exchange}:{symbol}", "1", 1)
            r = df.iloc[-1]
            return {"symbol": symbol, "ltp": r.close, "volume": r.volume}
        except HTTPException:
            return {"symbol": symbol, "ltp": None, "volume": None}

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            (strike, side): pool.submit(leg, strike, side)
            for strike in strike_list
            for side in ("C", "P")
        }
        legs = {k: f.result() for k, f in futures.items()}

    chain = [
        {"strike": strike, "ce": legs[(strike, "C")], "pe": legs[(strike, "P")]}
        for strike in strike_list
    ]
    return {"success": True, "underlying": underlying, "spot": spot, "atm": atm, "chain": chain}


# Proxy for the live trading bot's dashboard API (localhost:4100, a separate
# Flask app in ~/PycharmProjects/pythonProject/SmartApi). It has no CORS
# headers, so the browser can't call it directly from this app's origin —
# route through here instead of touching that project's file. Each logged-in
# user has their own webviewdataapi.py process (own broker session, own
# auto_trade.json/database.db) on their own port — see auth.py's users table
# and SmartApi/new_account.sh — so the base URL is derived per-request from
# whoever's actually logged in, not a single fixed host.
def trading_api(user):
    return f"http://localhost:{user['webview_port']}"


@app.get("/api/trading/dashboard")
def trading_dashboard(date: str = None, selectclient: str = None, month: str = None, user=Depends(get_effective_user)):
    params = {k: v for k, v in {"date": date, "selectclient": selectclient, "month": month}.items() if v}
    resp = requests.get(f"{trading_api(user)}/api/dashboard", params=params, timeout=20)
    return resp.json()


@app.post("/api/trading/config")
def trading_config(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{trading_api(user)}/api/dashboard/config", json=payload, timeout=20)
    return resp.json()


@app.post("/api/trading/order")
def trading_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{trading_api(user)}/api/update_order", json=payload, timeout=20)
    return resp.json()


@app.post("/api/trading/delete-order")
def trading_delete_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{trading_api(user)}/api/delete_order", json=payload, timeout=20)
    return resp.json()


@app.post("/api/trading/adopt-position")
def trading_adopt_position(payload: dict = Body(...), user=Depends(get_effective_user)):
    # "Manage" on a position placed manually in the AngelOne app (webviewdataapi.adopt_position)
    resp = requests.post(f"{trading_api(user)}/api/adopt_position", json=payload, timeout=60)
    return resp.json()


@app.post("/api/trading/exit-order")
def trading_exit_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{trading_api(user)}/api/exit_order", json=payload, timeout=20)
    return resp.json()


@app.get("/api/trading/pending-orders")
def trading_pending_orders(selectclient: str = None, user=Depends(get_effective_user)):
    params = {"selectclient": selectclient} if selectclient else {}
    resp = requests.get(f"{trading_api(user)}/api/pending_orders", params=params, timeout=20)
    return resp.json()


@app.get("/api/trading/orderbook")
def trading_orderbook(user=Depends(get_effective_user)):
    resp = requests.get(f"{trading_api(user)}/api/orderbook", timeout=20)
    return resp.json()


@app.get("/api/trading/funds")
def trading_funds(user=Depends(get_effective_user)):
    resp = requests.get(f"{trading_api(user)}/api/funds", timeout=20)
    return resp.json()


@app.get("/api/trading/positions")
def trading_positions(user=Depends(get_effective_user)):
    resp = requests.get(f"{trading_api(user)}/api/positions", timeout=20)
    return resp.json()


@app.get("/api/trading/failed-orders")
def trading_failed_orders(user=Depends(get_effective_user)):
    resp = requests.get(f"{trading_api(user)}/api/failed-orders", timeout=20)
    return resp.json()


# Proxy for ai_order_service.py (a brand-new, standalone script in the SmartApi
# project — see that file's docstring). Runs as its own process with its own
# broker session per user, same per-user-port pattern as trading_api() above.
def ai_order_api(user):
    return f"http://localhost:{user['ai_port']}"


@app.post("/api/trading/ai-enter-order")
def trading_ai_enter_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{ai_order_api(user)}/api/ai/enter-order", json=payload, timeout=30)
    return resp.json()


@app.post("/api/trading/ai-exit-order")
def trading_ai_exit_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{ai_order_api(user)}/api/ai/exit-order", json=payload, timeout=30)
    return resp.json()


@app.post("/api/trading/ai-enter-option-order")
def trading_ai_enter_option_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{ai_order_api(user)}/api/ai/enter-option-order", json=payload, timeout=30)
    return resp.json()


# "Live test" tab: real pending LIMIT order + cancel on the account's own broker
# session (SmartApi/live_test.py in ai_order_service). Cancel can take ~25s (waits for
# the exchange, sells back anything that filled), hence the long timeout.
@app.post("/api/live-test/{action}")
def live_test(action: str, payload: dict = Body(default={}), market: str = "india", user=Depends(get_effective_user)):
    if action not in ("check", "place", "status", "cancel"):
        raise HTTPException(404, "unknown action")
    # market=crypto: DeltaEx, served by the account's crypto webviewdataapi (crypto/live_test_crypto.py)
    base = crypto_api(user) if market == "crypto" else ai_order_api(user)
    try:
        resp = requests.post(f"{base}/api/live-test/{action}", json=payload, timeout=60)
    except requests.RequestException as e:
        raise HTTPException(502, f"order service not reachable: {e}")
    try:
        data = resp.json()
    except ValueError:
        raise HTTPException(502, f"order service answered {resp.status_code} without JSON (restart ai_order_service?)")
    return JSONResponse(data, status_code=resp.status_code)


# Same proxy pattern, for the crypto counterpart bot
# (~/PycharmProjects/pythonProject/SmartApi/crypto/webviewdataapi.py) — each
# user has their own instance on their own crypto_port, same as trading_api()
# above. crypto_port is NULL for a user with no crypto account provisioned yet
# (e.g. created before crypto support existed, or india-only by choice).
def crypto_api(user):
    if user["crypto_port"] is None:
        raise HTTPException(404, "no crypto account provisioned for this user")
    return f"http://localhost:{user['crypto_port']}"


@app.get("/api/crypto/trading/dashboard")
def crypto_trading_dashboard(date: str = None, month: str = None, user=Depends(get_effective_user)):
    params = {k: v for k, v in {"date": date, "month": month}.items() if v}
    resp = requests.get(f"{crypto_api(user)}/api/dashboard", params=params, timeout=20)
    return resp.json()


@app.post("/api/crypto/trading/config")
def crypto_trading_config(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{crypto_api(user)}/api/dashboard/config", json=payload, timeout=20)
    return resp.json()


@app.post("/api/crypto/trading/order")
def crypto_trading_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{crypto_api(user)}/api/update_order", json=payload, timeout=20)
    return resp.json()


@app.post("/api/crypto/trading/delete-order")
def crypto_trading_delete_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{crypto_api(user)}/api/delete_order", json=payload, timeout=20)
    return resp.json()


# Crypto chart's Long / Short buttons -> crypto/webviewdataapi.py enter_order
# (futures or options by the saved "Trade in"; paper or real by "With money").
@app.post("/api/crypto/trading/enter-order")
def crypto_trading_enter_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{crypto_api(user)}/api/enter_order", json=payload, timeout=60)
    return resp.json()


# Trading panel "Margin needed per order (now)": each dashboard prices the next order
# the strategy would place (webviewdataapi.py / crypto/webviewdataapi.py margin_estimate).
@app.get("/api/trading/margin-estimate")
def trading_margin_estimate(user=Depends(get_effective_user)):
    return requests.get(f"{trading_api(user)}/api/margin_estimate", timeout=30).json()


@app.get("/api/crypto/trading/margin-estimate")
def crypto_trading_margin_estimate(user=Depends(get_effective_user)):
    return requests.get(f"{crypto_api(user)}/api/margin_estimate", timeout=30).json()


@app.post("/api/crypto/trading/exit-order")
def crypto_trading_exit_order(payload: dict = Body(...), user=Depends(get_effective_user)):
    resp = requests.post(f"{crypto_api(user)}/api/exit_order", json=payload, timeout=20)
    return resp.json()


@app.get("/api/crypto/trading/pending-orders")
def crypto_trading_pending_orders(user=Depends(get_effective_user)):
    resp = requests.get(f"{crypto_api(user)}/api/pending_orders", timeout=20)
    return resp.json()


# Chat with an AI about the chart on screen: browser sends a screenshot
# (lightweight-charts' own takeScreenshot(), no client-side rendering lib needed)
# plus recent candles as text context, this relays it to Claude (via the Claude Code
# CLI on this machine, see ai_chat.py) and returns the reply.
AI_SYSTEM_PROMPT = (
    "You are a trading assistant looking at a live chart (screenshot and/or OHLCV data "
    "may be attached), for an Indian index options trader. Reply in under 100 words, "
    "plain text, no headers or markdown. Cover: market regime (trending up/down, or "
    "sideways/range-bound), entry, target, stoploss (numbers if derivable), and the "
    "options play that fits — buy CE, buy PE, sell/write a strike (e.g. iron condor or "
    "credit spread on range-bound premium decay), or stay out — with one line why. "
    "In a sideways market favor selling/theta strategies over directional buying, and say "
    "so. Skip disclaimers and pleasantries. If asked a plain question instead, answer it "
    "directly in 1-3 sentences. If the user explicitly asks to place/buy an order on a "
    "specific contract right now (e.g. 'place order on 24400 call in nifty', 'buy "
    "BANKNIFTY 54000 PE'), reply with ONLY one line: ORDER {\"underlying\": \"NIFTY|BANKNIFTY|SENSEX\", "
    "\"strike\": number, \"right\": \"CE|PE\"} — only do this when they clearly want the "
    "order placed immediately, not when they're just asking for an opinion."
)
ORDER_LINE_RE = re.compile(r"^ORDER\s*(\{.*\})\s*$", re.M)


@app.post("/api/ai/chat")
def ai_chat(payload: dict = Body(...), user=Depends(auth.get_current_user)):
    messages = [m for m in payload.get("messages") or [] if isinstance(m.get("content"), str)]
    if not messages:
        raise HTTPException(400, "messages required")
    transcript = "\n\n".join(f"{m.get('role', 'user').upper()}: {m['content']}" for m in messages[:-1])
    prompt = (f"Conversation so far:\n{transcript}\n\n" if transcript else "") + messages[-1]["content"]
    reply = claude_ai.ask_claude(user, prompt, AI_SYSTEM_PROMPT, payload.get("image")).strip()
    match = ORDER_LINE_RE.search(reply)
    if match:
        try:
            args = json.loads(match.group(1))
            assert args["underlying"] in ("NIFTY", "BANKNIFTY", "SENSEX") and args["right"] in ("CE", "PE")
            strike = str(int(float(args["strike"])))
        except (ValueError, KeyError, TypeError, AssertionError):
            return {"success": True, "reply": "I couldn't read that order — say the index, strike and CE/PE again."}
        # ai_order_service.py expects strike as a string (same as every other caller
        # of this proxy, e.g. AiOrderControls.jsx).
        order = trading_ai_enter_option_order({"underlying": args["underlying"], "strike": strike, "right": args["right"]}, user)
        reply = (
            f"Order placed: {order['symbol']} x{order['lotsize']} @ {order['ltp']} (id {order['orderId']})"
            if order.get("status") == "success"
            else f"Order failed: {order.get('message', 'unknown error')}"
        )
    return {"success": True, "reply": reply}


# One-shot "professional read": same screenshot+candles input as /api/ai/chat,
# but forces JSON mode so the reply is structured levels + a trade plan the
# frontend can draw as price lines, instead of prose meant for a chat bubble.
AI_ANALYZE_SYSTEM_PROMPT = (
    "You are a professional technical analyst reviewing a live trading chart (screenshot and OHLCV candles "
    "attached) for an Indian index options trader. Identify 3-6 key support/resistance levels, using actual "
    "price values derived from the candle data provided (recent swing highs/lows, round numbers, areas of "
    "consolidation) — not from the screenshot alone. Judge the market regime (trending up, trending down, or "
    "sideways/range-bound) and give ONE professional trading idea: if trending, a directional options play "
    "(buy_ce or buy_pe) with entry, target and stoploss derived from the levels; if range-bound, favor a "
    "theta/selling strategy (sell_ce, sell_pe, credit_spread, iron_condor) and say so explicitly; or "
    "'stay_out' if no clean setup exists. Respond with ONLY a JSON object, no markdown, in this exact shape: "
    '{"bias": "bullish|bearish|sideways", "summary": "one or two professional sentences on the regime and '
    'reasoning", "levels": [{"price": number, "type": "support|resistance", "label": "short label e.g. Prior '
    'swing high"}], "trade": {"direction": "buy_ce|buy_pe|sell_ce|sell_pe|credit_spread|iron_condor|stay_out", '
    '"entry": number|null, "target": number|null, "stoploss": number|null, "reason": "one sentence why"}}'
)


@app.post("/api/ai/analyze")
def ai_analyze(payload: dict = Body(...), user=Depends(auth.get_current_user)):
    image = payload.get("image")
    context = payload.get("context") or ""
    if not image and not context:
        raise HTTPException(400, "image or context required")
    text = claude_ai.ask_claude(user, f"Analyze this chart.{context}", AI_ANALYZE_SYSTEM_PROMPT, image)
    try:
        analysis = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        raise HTTPException(502, "Claude returned an unparseable analysis")
    return {"success": True, **analysis}


# Proxies to sendAlert() in webviewdataapi.py (the same trading-bot Flask app
# trading_api() already points at) — reuses its bot token/chatids instead of
# duplicating them here.
@app.post("/api/telegram/alert")
def telegram_alert(payload: dict = Body(...), user=Depends(get_effective_user)):
    text = payload.get("text")
    if not text:
        raise HTTPException(400, "text required")
    resp = requests.post(f"{trading_api(user)}/api/send_alert", json={"message": text}, timeout=20)
    return resp.json()


app.include_router(claude_ai.router)  # the "AI Chat" tab

import strategy_builder  # "My Strategies" tab: plain-words strategy -> validated spec
app.include_router(strategy_builder.make_router(
    str(SMARTAPI_DIR), get_effective_user, india_ltp=lambda exch, sym, tok: rest_ltp(exch, sym, tok)["ltp"],
    india_candles=live_feed.get_historical_candles, scrip_rows=live_feed._fetch_scrip_master,
    india_margin=lambda positions: live_feed._get_rest_session().getMarginApi({"positions": positions})["data"]["totalMarginRequired"]))

import tts  # human-sounding voice for AI Chat (Kokoro, local)
app.include_router(tts.router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=4001)
