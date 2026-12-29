"""Bridges Angel One SmartAPI's tick websocket into per-symbol asyncio
queues so server.py's /ws/live endpoint can forward live ticks to the
browser. resolve() returns None for any symbol not found in the scrip
master (e.g. crypto, unlisted contracts) — the caller then falls back to
the existing polling approach.
"""
import asyncio
import datetime
import json
import os
import re
import threading
import time

import pyotp
import requests
from dotenv import load_dotenv
from SmartApi import SmartConnect
from SmartApi.smartWebSocketV2 import SmartWebSocketV2

load_dotenv()

SCRIP_MASTER_URL = "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json"
SCRIP_MASTER_CACHE = os.path.join(os.path.dirname(__file__), ".scrip_master_cache.json")
SCRIP_MASTER_TTL = 24 * 3600

EXCHANGE_TYPE = {"NSE": SmartWebSocketV2.NSE_CM, "BSE": SmartWebSocketV2.BSE_CM}

# Indices are listed in the scrip master under a display name ("Nifty 50"),
# not their ticker, so fuzzy-matching isn't worth it — map the handful the
# chart actually offers directly.
INDEX_TOKENS = {
    ("NSE", "NIFTY"): "99926000",
    ("NSE", "BANKNIFTY"): "99926009",
    ("NSE", "FINNIFTY"): "99926037",
    ("NSE", "MIDCPNIFTY"): "99926074",
    # Missing entirely until now — resolve("BSE:SENSEX") fell through to
    # the scrip-master equity lookup (which only matches "-EQ" stocks, not
    # indices) and returned None, so server.py's _fetch_angel() silently
    # fell back to TvDatafeed for every SENSEX chart, the one thing this
    # fix was supposed to eliminate. Both spellings mapped since TradingView
    # uses "BSX" for the options underlying (see OPTION_UNDERLYING above)
    # but may list the cash index itself as "SENSEX" — cheap to cover both.
    ("BSE", "SENSEX"): "99919000",
    ("BSE", "BSX"): "99919000",
}

EXCHANGE_TYPE_FO = {"NFO": SmartWebSocketV2.NSE_FO, "BFO": SmartWebSocketV2.BSE_FO, "MCX": SmartWebSocketV2.MCX_FO}

# TradingView's option symbol (e.g. "NIFTY260818C25000", "BSX260820C81000")
# spells the underlying, expiry (YYMMDD), right and strike unambiguously —
# far more reliable to parse than trying to reverse-engineer Angel's own
# symbol strings, which drop the day for monthly contracts. Map straight to
# Angel's (exch_seg, name) and rebuild the expiry/strike into their format
# instead.
OPTION_UNDERLYING = {
    ("NSE", "NIFTY"): ("NFO", "NIFTY"),
    ("NSE", "BANKNIFTY"): ("NFO", "BANKNIFTY"),
    ("NSE", "FINNIFTY"): ("NFO", "FINNIFTY"),
    ("NSE", "MIDCPNIFTY"): ("NFO", "MIDCPNIFTY"),
    ("BSE", "BSX"): ("BFO", "SENSEX"),
}
OPTION_SYMBOL_RE = re.compile(r"^([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d+)$")
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

_raw_scrip_data = None
_scrip_by_key = None  # (exch_seg, symbol-without-"-EQ") -> token
_options_by_key = None  # (exch_seg, name, expiry "DDMMMYYYY", strike-in-paise, "C"/"P") -> token


def _fetch_scrip_master():
    global _raw_scrip_data
    if _raw_scrip_data is not None:
        return _raw_scrip_data
    if os.path.exists(SCRIP_MASTER_CACHE) and time.time() - os.path.getmtime(SCRIP_MASTER_CACHE) < SCRIP_MASTER_TTL:
        with open(SCRIP_MASTER_CACHE) as f:
            data = json.load(f)
    else:
        data = requests.get(SCRIP_MASTER_URL, timeout=30).json()
        with open(SCRIP_MASTER_CACHE, "w") as f:
            json.dump(data, f)
    _raw_scrip_data = data
    return data


def _load_scrip_master():
    global _scrip_by_key
    if _scrip_by_key is not None:
        return _scrip_by_key
    by_key = {}
    for row in _fetch_scrip_master():
        sym = row.get("symbol", "")
        if sym.endswith("-EQ"):
            by_key[(row["exch_seg"], sym[:-3])] = row["token"]
    _scrip_by_key = by_key
    return by_key


def _load_options_index():
    global _options_by_key
    if _options_by_key is not None:
        return _options_by_key
    by_key = {}
    for row in _fetch_scrip_master():
        if row.get("instrumenttype") not in ("OPTIDX", "OPTSTK"):
            continue
        right = row.get("symbol", "")[-2:]
        if right not in ("CE", "PE"):
            continue
        try:
            strike_paise = round(float(row["strike"]))
        except (KeyError, TypeError, ValueError):
            continue
        by_key[(row["exch_seg"], row["name"], row["expiry"], strike_paise, right[0])] = row["token"]
    _options_by_key = by_key
    return by_key


def _resolve_option(exchange, sym):
    m = OPTION_SYMBOL_RE.match(sym)
    if not m:
        return None
    underlying, yy, mm, dd, right, strike = m.groups()
    mapped = OPTION_UNDERLYING.get((exchange, underlying))
    if not mapped:
        return None
    exch_seg, name = mapped
    expiry = f"{dd}{MONTHS[int(mm) - 1]}20{yy}"
    token = _load_options_index().get((exch_seg, name, expiry, int(strike) * 100, right))
    return (EXCHANGE_TYPE_FO[exch_seg], token) if token else None


_mcx_futures = None  # name -> [token, ...] by expiry, still-trading contracts only


def _resolve_mcx(sym):
    """TradingView continuous MCX future 'GOLDM1!' (nearest expiry) / 'GOLDM2!' (next) -> AngelOne FUTCOM token."""
    global _mcx_futures
    m = re.fullmatch(r"([A-Z]+)([12])!", sym)
    if not m:
        return None
    if _mcx_futures is None:
        today, by_name = datetime.date.today(), {}
        for r in _fetch_scrip_master():
            if r.get("exch_seg") == "MCX" and r.get("instrumenttype") == "FUTCOM":
                try:
                    exp = datetime.datetime.strptime(r["expiry"], "%d%b%Y").date()
                except (KeyError, ValueError):
                    continue
                if exp >= today:
                    by_name.setdefault(r["name"], []).append((exp, r["token"]))
        _mcx_futures = {k: [t for _, t in sorted(v)] for k, v in by_name.items()}  # ponytail: built once; stale after a roll until restart
    tokens = _mcx_futures.get(m.group(1), [])
    n = int(m.group(2)) - 1
    return (EXCHANGE_TYPE_FO["MCX"], tokens[n]) if n < len(tokens) else None


def resolve(symbol):
    """'NSE:RELIANCE' / 'NSE:NIFTY260818C25000' -> (exchange_type, token),
    or None if not on SmartAPI (caller falls back to polling)."""
    exchange, sep, sym = symbol.partition(":")
    if not sep:
        exchange, sym = "NSE", exchange
    option = _resolve_option(exchange, sym)
    if option:
        return option
    if exchange == "MCX":
        return _resolve_mcx(sym)
    if exchange not in EXCHANGE_TYPE:
        return None
    if (exchange, sym) in INDEX_TOKENS:
        return EXCHANGE_TYPE[exchange], INDEX_TOKENS[(exchange, sym)]
    token = _load_scrip_master().get((exchange, sym))
    return (EXCHANGE_TYPE[exchange], token) if token else None


# --- one shared SmartAPI websocket connection, fanned out to browser clients ---

_sws = None
_subs = {}  # token -> {"exchange_type": int, "queues": {asyncio.Queue: its event loop}}
_connect_lock = threading.Lock()

# --- the same connection also feeds plain (non-async) price lookups: price() ---
# The strategy engine used to make one REST getLtpData call per open leg every few
# seconds (all users share one AngelOne account) -> connect timeouts and "exceeding
# access rate". price() subscribes a token on first use and answers from its latest
# tick; a token nobody asked about for LEASE_SECS is unsubscribed, and the
# connection closes once nothing (no chart, no lease) needs it.
LEASE_SECS = 60
TICK_MAX_AGE = 10  # a token's own newest tick older than this = don't trust its price
_last_tick = {}  # token -> price (rupees), cleared whenever the connection drops
_last_msg = 0.0  # time.time() of the newest message on the current connection
_tick_at = {}  # token -> time.time() of its newest tick; price() trusts a token only while this is fresh
_leases = {}  # token -> last time price() asked for it
_sweeper = None


def _login():
    api_key = os.environ["SMARTAPI_KEY"]
    totp = pyotp.TOTP(os.environ["SMARTAPI_TOTP_SECRET"]).now()
    obj = SmartConnect(api_key=api_key)
    session = obj.generateSession(os.environ["SMARTAPI_USER_ID"], os.environ["SMARTAPI_PASSWORD"], totp)
    jwt_token = obj.generateToken(session["data"]["refreshToken"])["data"]["jwtToken"]
    return jwt_token, obj.getfeedToken(), api_key


# --- shared authenticated session for REST historical-candle lookups ---
# Demo accounts (no broker session of their own) have no other way to get
# an option contract's historical candles — AngelOne's REST API needs a
# real login, and anonymous TradingView doesn't resolve NFO/BFO symbols.
# Same shared account as the websocket above (same env vars), just kept as
# a live SmartConnect object here since REST calls need the object itself,
# not just its derived jwt/feed tokens.
_rest_obj = None
_rest_lock = threading.Lock()


def _get_rest_session():
    global _rest_obj
    with _rest_lock:
        if _rest_obj is None:
            api_key = os.environ["SMARTAPI_KEY"]
            totp = pyotp.TOTP(os.environ["SMARTAPI_TOTP_SECRET"]).now()
            obj = SmartConnect(api_key=api_key)
            obj.generateSession(os.environ["SMARTAPI_USER_ID"], os.environ["SMARTAPI_PASSWORD"], totp)
            _rest_obj = obj
        return _rest_obj


# AngelOne allows ~3 getCandleData calls/sec per account, and every user's
# bots plus the chart share this one account. Calls queue up here instead of
# bursting past the limit and failing with "exceeding access rate".
CANDLE_MIN_GAP = 0.4  # seconds between calls, ~2.5/sec
_candle_rate_lock = threading.Lock()
_last_candle_call = 0.0


def _candle_call(obj, params):
    global _last_candle_call
    with _candle_rate_lock:
        wait = _last_candle_call + CANDLE_MIN_GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_candle_call = time.time()
    r = obj.getCandleData(params)
    # smartapi 1.3.9 returns {'success': False, 'errorCode': 'AG8001', ...} instead of raising, which skipped the
    # re-login below and left every strategy on "not enough candles yet" after AngelOne's overnight logout.
    if not isinstance(r, dict) or r.get("success") is False:
        raise RuntimeError(f"getCandleData failed: {(r or {}).get('message')} {(r or {}).get('errorCode')}")
    return r["data"]


def get_historical_candles(exch_seg, token, interval, from_date, to_date):
    """[[datetime, open, high, low, close, volume], ...] for the given Angel
    One (exch_seg, token), via the shared account's own REST session. Retries
    once with a fresh login if the cached session has gone stale."""
    params = {
        "exchange": exch_seg,
        "symboltoken": token,
        "interval": interval,
        "fromdate": from_date,
        "todate": to_date,
    }
    global _rest_obj, _last_candle_call
    for attempt in range(3):
        try:
            return _candle_call(_get_rest_session(), params)
        except Exception as e:
            if attempt == 2:
                raise
            if "exceeding access rate" in str(e) or isinstance(e, requests.RequestException):
                # Rate-limited or slow, not a bad session: everyone backs off
                # 1s. Re-logging in here (the old behaviour) cost a login per
                # failure and kept the account over the limit.
                with _candle_rate_lock:
                    _last_candle_call = max(_last_candle_call, time.time() + 1)
            else:
                with _rest_lock:
                    _rest_obj = None


def _on_data(wsapp, message, sws=None):
    global _last_msg
    if sws is not None and sws is not _sws:
        return  # late tick from an old, replaced connection
    token = message.get("token")
    _last_msg = time.time()
    if token and message.get("last_traded_price") is not None:
        _last_tick[token] = message["last_traded_price"] / 100
        _tick_at[token] = _last_msg
    entry = _subs.get(token)
    if not entry:
        return
    for q, loop in list(entry["queues"].items()):
        loop.call_soon_threadsafe(q.put_nowait, message)


def _on_disconnect(sws):
    # Only forget the connection this callback belongs to — a late callback
    # from an old, already-replaced connection must not drop the new one.
    global _sws
    print("live feed closed")
    if _sws is sws:
        _sws = None
        _last_tick.clear()  # ticks missed while down: price() falls back to REST until fresh ones arrive


def _wanted(token, entry):
    return bool(entry["queues"]) or token in _leases


def _ensure_connected(loop=None):  # loop kept for old callers; each queue now carries its own
    global _sws
    with _connect_lock:
        if _sws is not None:
            return
        jwt_token, feed_token, api_key = _login()
        sws = SmartWebSocketV2(jwt_token, api_key, os.environ["SMARTAPI_USER_ID"], feed_token)
        sws.on_data = lambda wsapp, message: _on_data(wsapp, message, sws)
        # The library signals "gave up" via on_error ("Max retry attempt reached")
        # and its own _on_close crashes on this websocket-client version, so our
        # on_close never ran — _sws stayed a dead connection and every subscribe
        # failed ("Connection is already closed") until a backend restart
        # (network blip 2026-09-24 12:07). Treat any reported error as dead:
        # the next subscribe reconnects and resubscribes everything.
        sws.on_error = lambda *args: (print("live feed error", *args[1:]), _on_disconnect(sws))
        sws.on_close = lambda *args: _on_disconnect(sws)
        opened = threading.Event()

        def on_open(wsapp):
            # The library's own reconnect (its _on_error) calls close_connection(), which
            # clears RESUBSCRIBE_FLAG, so the new socket opens with NO subscriptions and
            # every token subscribed before it froze (2026-12-17 09:48: NIFTY stuck, newer
            # tokens fine). It lands here; re-send everything still wanted.
            # That close_connection() also fired our on_close (_sws = None), so the reopened
            # socket was forgotten: an orphan holding one of AngelOne's 3 connection slots
            # while we opened another. 3 orphans -> every connect 429 "Connection Limit
            # Exceeded", Live chart dead (2026-12-28). Adopt it, or close it if replaced.
            global _sws
            if opened.is_set():
                with _connect_lock:
                    if _sws is None:
                        _sws = sws
                    adopted = _sws is sws
                if not adopted:
                    print("live feed reopened after being replaced, closing it")
                    sws.close_connection()
                    return
                print("live feed reopened, re-subscribing")
                _subscribe_all(sws)
            opened.set()
        sws.on_open = on_open
        threading.Thread(target=sws.connect, daemon=True).start()
        opened.wait(timeout=10)
        _sws = sws
        # Re-subscribe tokens that browser charts are still waiting on from before a
        # reconnect — their queues stay registered in _subs across the drop.
        _subscribe_all(sws)


def _subscribe_all(sws):
    by_type = {}
    for token, entry in list(_subs.items()):
        if _wanted(token, entry):
            entry["on"] = sws
            by_type.setdefault(entry["exchange_type"], []).append(token)
    if by_type:
        try:
            sws.subscribe("live1", SmartWebSocketV2.LTP_MODE,
                          [{"exchangeType": t, "tokens": toks} for t, toks in by_type.items()])
        except Exception as e:
            print("live feed re-subscribe failed:", e)


async def subscribe(exchange_type, token):
    """Register interest in a token; returns an asyncio.Queue of raw tick dicts."""
    global _sws
    loop = asyncio.get_running_loop()
    if _sws is None:
        await asyncio.to_thread(_ensure_connected, loop)
    queue = asyncio.Queue()
    entry = _subs.setdefault(token, {"exchange_type": exchange_type, "queues": {}})
    is_new = not _wanted(token, entry)
    entry["queues"][queue] = loop
    if is_new or entry.get("on") is not _sws:
        entry["on"] = _sws
        try:
            _sws.subscribe("live1", SmartWebSocketV2.LTP_MODE, [{"exchangeType": exchange_type, "tokens": [token]}])
        except Exception:
            # Connection died without telling us: reconnect once (which re-subscribes
            # everything in _subs, including this token). If that fails too, don't
            # leave a half-registered entry — it made every later chart for this
            # symbol think it was already subscribed and wait forever for ticks.
            _sws = None
            try:
                await asyncio.to_thread(_ensure_connected, loop)
            except Exception:
                entry["queues"].pop(queue, None)
                if not _wanted(token, entry):
                    _subs.pop(token, None)
                raise
    return queue


def _drop(token):
    """Forget a token nobody wants any more; close the connection if it was the last."""
    global _sws
    entry = _subs.pop(token, None)
    _last_tick.pop(token, None)
    sws = _sws
    if entry and sws:
        try:
            sws.unsubscribe("live1", SmartWebSocketV2.LTP_MODE, [{"exchangeType": entry["exchange_type"], "tokens": [token]}])
        except Exception:
            pass  # connection already gone; the next reconnect won't include this token
    if not _subs and sws:
        _sws = None
        _last_tick.clear()
        try:
            sws.close_connection()
        except Exception:
            pass


def unsubscribe(token, queue):
    entry = _subs.get(token)
    if not entry:
        return
    entry["queues"].pop(queue, None)
    if not _wanted(token, entry):
        _drop(token)


def _sweep():
    while True:
        time.sleep(15)
        cutoff = time.time() - LEASE_SECS
        for token, asked in list(_leases.items()):
            if asked < cutoff:
                _leases.pop(token, None)
                entry = _subs.get(token)
                if entry and not entry["queues"]:
                    _drop(token)


def _connect_in_background():
    def run():
        try:
            _ensure_connected()  # also subscribes every leased token
        except Exception as e:
            print("live feed connect failed:", e)
    if not _connect_lock.locked():
        threading.Thread(target=run, daemon=True).start()


def price(exch_seg, token):
    """Latest traded price (rupees) for an NSE/BSE/NFO/BFO token from the shared
    websocket, or None when it can't be trusted yet (first ask, connection down or
    silent) - the caller then uses REST. Asking keeps the token subscribed."""
    global _sws, _sweeper
    exchange_type = EXCHANGE_TYPE_FO.get(exch_seg) or EXCHANGE_TYPE.get(exch_seg)
    if exchange_type is None:
        return None
    token = str(token)
    _leases[token] = time.time()
    if _sweeper is None:
        _sweeper = threading.Thread(target=_sweep, daemon=True)
        _sweeper.start()
    entry = _subs.setdefault(token, {"exchange_type": exchange_type, "queues": {}})
    sws = _sws
    if sws is None:
        _connect_in_background()
        return None
    if entry.get("on") is not sws:  # not yet subscribed on THIS connection
        entry["on"] = sws
        try:
            sws.subscribe("live1", SmartWebSocketV2.LTP_MODE, [{"exchangeType": exchange_type, "tokens": [token]}])
        except Exception:
            _sws = None  # died without telling us; reconnect re-subscribes every leased token
            _connect_in_background()
        return None
    # Fresh = THIS token ticked in TICK_MAX_AGE. The old check (any message on the connection)
    # served a frozen NIFTY price for hours once newer tokens kept the connection busy.
    # ponytail: a quiet/illiquid contract falls back to REST (cached 2s in server.py).
    if time.time() - _tick_at.get(token, 0) > TICK_MAX_AGE:
        return None
    return _last_tick.get(token)


def demo_stale_feed():
    """2026-12-17: library reconnect dropped every subscription; NIFTY froze while newer tokens ticked."""
    global _sws
    sent = []

    class FakeSws:
        def subscribe(self, cid, mode, lst):
            sent.append(lst)
    fake = FakeSws()
    _sws = fake
    _subs["99926000"] = {"exchange_type": 1, "queues": {}, "on": fake}
    _leases["99926000"] = time.time()
    _on_data(None, {"token": "99926000", "last_traded_price": 2550420}, fake)
    assert price("NSE", "99926000") == 25504.2           # fresh tick -> trusted
    _tick_at["99926000"] -= TICK_MAX_AGE + 1
    _on_data(None, {"token": "2885", "last_traded_price": 100000}, fake)  # other token keeps connection busy
    assert price("NSE", "99926000") is None               # own tick stale -> REST, not the frozen price
    _subscribe_all(fake)                                   # what on_open now does after a reconnect
    assert sent and "99926000" in sent[-1][0]["tokens"]
    _sws = None
    _subs.clear(); _leases.clear(); _last_tick.clear(); _tick_at.clear()
    print("stale-feed check passed")


def demo():
    demo_stale_feed()
    assert resolve("NSE:RELIANCE") == (1, "2885")
    assert resolve("NSE:NIFTY") == (1, "99926000")
    assert resolve("NSE:NOSUCHSYMBOL") is None
    # options: exercise the parser/index even if these particular contracts
    # have since expired (in which case they legitimately resolve to None).
    for sym in ("NSE:NIFTY260818C25000", "NSE:BANKNIFTY260825P54000", "BSE:BSX260820C81000"):
        resolve(sym)
    print("live_feed self-check passed")


if __name__ == "__main__":
    demo()
