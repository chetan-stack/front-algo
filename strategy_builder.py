# "My Strategies" tab: a user describes a strategy in plain words, Claude turns it into a strategy SPEC
# (custom_spec.py) or asks for what's missing. Claude never writes code; custom_spec.validate() (plain code)
# decides whether a spec is complete and safe, and runs again on every save and start — the browser's copy is
# never trusted. Every user can backtest a spec and run saved ones in PAPER mode (strategy_engine.py, one
# engine thread for all users). Storage: SmartApi/custom_strategy.db, by username.
import datetime
import json
import threading
import time
import traceback

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import StreamingResponse

import ai_chat
import auth
import custom_spec
import strategy_engine as se

MAX_STRATEGIES = 5  # per user
MAX_RUNNING = 3  # per user, at the same time


SYSTEM = """You turn a trader's plain-words strategy into a strategy spec for an automatic trading engine.
You do not write code. You fill the answer schema:
{"status": "need_info" | "ready" | "unsupported", "message": "your reply to the user", "spec": {...} or omitted}

What the engine can trade (nothing else):
- market "india": symbol NIFTY, BANKNIFTY or SENSEX, instrument "option" only (nearest weekly expiry). Hours 09:15-15:30 IST,
  no new entries after 15:00, forced square-off 15:10. Mon-Fri.
- market "crypto": symbol BTC or ETH (instrument "option" or "future"), XAUT = gold (instrument "future" only). 24x7, prices in USD.
- Gold means crypto XAUT futures. Indian stocks, MCX, forex and anything else are not supported: say so (status "unsupported")
  and offer the closest supported version.

Spec fields:
- name: short name. direction: "long" (bullish entries), "short" (bearish), "both".
- options: on a long signal the engine trades CE, on a short signal PE. option_action "buy" (buy CE/PE) or "sell" (sell the
  opposite side: long = sell PE, short = sell CE). strike ATM, ITM1, OTM1, OTM2, OTM3. futures: long = buy, short = sell.
- timeframe: 1m 3m 5m 15m 1h (candle the rules are checked on, on candle close).
- entry_long / entry_short: {"mode": "all"|"any", "conditions": [{"left": operand, "op": ">"|"<"|">="|"<="|"crosses_above"|"crosses_below", "right": operand}]}
  operand {"ind": ..., "period": n, "mult": x, "value": n}. Indicators: close open high low volume (current candle),
  prev_high prev_low prev_close (previous candle), day_open prev_day_high prev_day_low prev_day_close, vwap,
  support resistance (the engine's own swing levels), ema sma rsi adx atr volume_avg (need period),
  macd macd_signal (12/26/9), supertrend (period, mult), bb_upper bb_middle bb_lower (period, mult = std devs),
  orb_high orb_low (period = opening-range minutes), value (a plain number in "value").
  India index candles have NO volume: never use volume, volume_avg or vwap for India.
  Example "RSI above 60": {"left": {"ind": "rsi", "period": 14}, "op": ">", "right": {"ind": "value", "value": 60}}.
  "Price breaks above yesterday's high": close crosses_above prev_day_high.
- quantity: lots (India) or contracts (crypto), whole number.
- stoploss {"type": "points"|"percent"|"atr"|"candle", "value": n}: for options, points/percent are on the option PREMIUM;
  atr (multiple of ATR(14) of the timeframe) and candle (beyond the signal candle's low/high plus value points buffer) are on
  the index/coin chart price, and then target and trailing are measured on the chart price too. Futures: always the price.
- target {"type": "points"|"percent"|"rr"|"none", "value": n}: rr = multiple of the stoploss distance; none only with
  trailing or exit_on_opposite.
- trailing {"activate_after": points in profit, "trail_by": points} or null. exit_on_opposite: true/false.
- start_time / end_time (HH:MM IST, window for NEW entries), squareoff_time (crypto: null = none), days ["Mon",...],
  max_trades_per_day, max_loss_per_day (rupees for India, USD for crypto, null = none).

How to answer:
- REQUIRED from the user: market + symbol (+ option or future for BTC/ETH), direction, entry rules clear enough to map to the
  indicators above, timeframe, quantity, stoploss, and a target or trailing/opposite-signal exit.
- If any required item is missing or vague, status "need_info": ask for the missing items only, short numbered questions.
  When stoploss or target is missing, PROPOSE concrete values (e.g. "20 points SL and 1:2 target, OK?") and wait for a yes.
- Never guess entry rules the user didn't describe. Vague words ("strong trend", "good breakout") must be pinned to
  indicators: suggest one concrete reading and ask the user to confirm it.
- Optional items (hours, days, strike if only "option" given -> ATM, option_action -> buy, max trades 3, no daily loss
  limit, no trailing, exit_on_opposite false) you may default; list the defaults you used in the message.
- status "ready" only when everything required is known: fill the complete spec and write in the message a short
  plain-text summary of what the strategy does (entry, exit, risk) so the user can check it.
- If a "current draft" is given, the user is editing it: change only what they ask, return the full updated spec.
- Plain text only, no markdown. Reply in the user's language (Hindi/Hinglish is fine). Never promise profit."""

SCHEMA = {"type": "object", "required": ["status", "message"], "properties": {
    "status": {"enum": ["need_info", "ready", "unsupported"]}, "message": {"type": "string"}, "spec": custom_spec.SPEC_SCHEMA}}


def _ask(prompt):
    """One Claude turn -> (answer dict or None, error or None)."""
    answer, err = None, None
    for kind, value in ai_chat.claude_code([{"type": "text", "text": prompt}], SYSTEM, ai_chat.CHAT_MODEL, tools="", schema=SCHEMA):
        if kind == "json":
            answer = value
        elif kind == "error":
            err = value
    return answer, err


def _chat_stream(user, history, draft, left):
    line = lambda kind, value: json.dumps({"t": kind, "v": value}) + "\n"
    failed = False
    yield line("quota", {"left": left, "limit": ai_chat.DAILY_LIMIT})
    try:
        convo = "\n\n".join(f"{m['role'].upper()}: {m['content']}" for m in history)
        prompt = (f"Now: {datetime.datetime.now(ai_chat.IST):%A %Y-%m-%d %H:%M} IST.\n"
                  + (f"Current draft spec (user is editing it):\n{json.dumps(draft)}\n\n" if draft else "")
                  + f"Conversation:\n{convo}")
        yield line("status", "AI is reading your strategy…")
        answer, err = None, None
        for attempt in range(2):  # second try only when the spec failed validation
            box = {}
            worker = threading.Thread(target=lambda: box.update(zip(("a", "e"), _ask(prompt))), daemon=True)
            worker.start()
            while worker.is_alive():  # keep-alive through the tunnel while Claude works
                worker.join(3)
                if worker.is_alive():
                    yield line("status", "AI is building your strategy…")
            answer, err = box.get("a"), box.get("e")
            if err or not answer or answer.get("status") != "ready":
                break
            clean, problems = custom_spec.validate(answer.get("spec"))
            if not problems:
                answer["spec"] = clean
                break
            if attempt == 0:
                yield line("status", "Checking the strategy…")
                prompt += ("\n\nYour previous spec failed the engine's checks:\n- " + "\n- ".join(problems)
                           + "\nFix them, or ask the user (status need_info) if you need their answer.")
            else:
                answer = {"status": "need_info",
                          "message": "I couldn't complete the strategy yet. Missing or wrong:\n- " + "\n- ".join(problems)}
        if err or not answer:
            failed = True
            yield line("error", err or "AI returned no answer")
        else:
            if answer.get("status") != "ready":
                answer.pop("spec", None)
            yield line("answer", answer)
    except Exception as e:  # never drop the stream mid-way
        traceback.print_exc()
        failed = True
        yield line("error", f"Strategy builder failed: {e}")
    if failed:
        ai_chat.refund_quota(user)
        if left is not None:
            yield line("quota", {"left": left + 1, "limit": ai_chat.DAILY_LIMIT})
    yield line("done", None)


def make_router(smartapi_dir, effective_user, india_ltp, india_candles, scrip_rows, start_engine=True):
    """effective_user = server's dependency (honours admin act-as). india_ltp / india_candles / scrip_rows = the
    backend's shared AngelOne session (rest_ltp, live_feed.get_historical_candles, live_feed._fetch_scrip_master)."""
    store = se.Store(f"{smartapi_dir}/custom_strategy.db")
    data = se.Data(india_ltp, india_candles, scrip_rows)
    engine = se.Engine(store, data, f"{smartapi_dir}/.custom_strategy_engine.lock", log_dir=f"{smartapi_dir}/logs")
    if start_engine:
        engine.start()
    bt_cache, bt_lock = {}, threading.Lock()
    router = APIRouter()
    now = lambda: f"{datetime.datetime.now(ai_chat.IST):%Y-%m-%d %H:%M}"

    def mine(user, sid):
        s = store.get(user["username"], sid)
        if not s:
            raise HTTPException(404, "no such strategy")
        return s

    def checked(spec):
        clean, problems = custom_spec.validate(spec)
        if problems:
            raise HTTPException(400, "; ".join(problems))
        return clean

    def view(s):
        open_t = next((t for t in store.trades(s["username"], s["id"], 1) if t["status"] == "open"), None)
        st = engine.status.get(s["id"]) or {}
        if s["status"] == "running" and not engine.running:
            st = {"note": "engine runs in another backend copy"}
        return {**s, "today": store.today(s["id"]), "open": open_t, "engine": st}

    @router.post("/api/strategy/chat")
    def chat(payload: dict = Body(...), user=Depends(effective_user)):
        history = [{"role": m["role"], "content": m["content"].strip()[:2000]} for m in payload.get("messages") or []
                   if isinstance(m, dict) and m.get("role") in ("user", "assistant")
                   and isinstance(m.get("content"), str) and m["content"].strip()][-16:]
        if not history or history[-1]["role"] != "user":
            raise HTTPException(400, "messages must end with the user's message")
        draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else None
        left = ai_chat.take_quota(user)
        return StreamingResponse(_chat_stream(user, history, draft, left), media_type="application/x-ndjson")

    @router.get("/api/strategy")
    def list_strategies(user=Depends(effective_user)):
        return {"strategies": [view(s) for s in store.strategies(user["username"])], "max": MAX_STRATEGIES,
                "max_running": MAX_RUNNING, "engine": engine.running}

    @router.post("/api/strategy")
    def save(payload: dict = Body(...), user=Depends(effective_user)):
        clean = checked(payload.get("spec"))
        sid = payload.get("id")
        if sid:
            if mine(user, sid)["status"] == "running":  # never swap what a running strategy trades under it
                raise HTTPException(400, "Stop the strategy before saving changes to it (or use Save as new).")
        elif len(store.strategies(user["username"])) >= MAX_STRATEGIES:
            raise HTTPException(400, f"You can keep at most {MAX_STRATEGIES} strategies — delete one first.")
        return {"strategy": view(store.save(user["username"], sid, clean, now()))}

    @router.delete("/api/strategy/{sid}")
    def delete(sid: str, user=Depends(effective_user)):
        if mine(user, sid)["status"] == "running":
            raise HTTPException(400, "Stop the strategy before deleting it.")
        store.delete(user["username"], sid)
        return {"success": True}

    @router.post("/api/strategy/{sid}/start")
    def start(sid: str, user=Depends(effective_user)):
        s = mine(user, sid)
        checked(s["spec"])
        running = [x for x in store.strategies(user["username"], "running") if x["id"] != sid]
        if len(running) >= MAX_RUNNING:
            raise HTTPException(400, f"At most {MAX_RUNNING} strategies can run at once — stop one first.")
        store.set_status(user["username"], sid, "running")
        engine.note(sid, "started — waiting for the next candle")
        engine.log(user["username"], s["name"], sid, "started by user (paper mode)")
        return {"strategy": view(mine(user, sid))}

    @router.post("/api/strategy/{sid}/stop")
    def stop(sid: str, user=Depends(effective_user)):
        s = mine(user, sid)
        store.set_status(user["username"], sid, "stopped")  # the engine closes any open paper trade on its next tick
        engine.log(user["username"], s["name"], sid, "stopped by user")
        return {"strategy": view(mine(user, sid))}

    @router.get("/api/strategy/{sid}/trades")
    def trades(sid: str, limit: int = 100, user=Depends(effective_user)):
        mine(user, sid)
        return {"trades": store.trades(user["username"], sid, max(1, min(limit, 500)))}

    @router.get("/api/strategy/{sid}/log")
    def strategy_log(sid: str, n: int = 200, user=Depends(effective_user)):
        mine(user, sid)
        path = engine.log_path(user["username"])
        try:
            with open(path, errors="replace") as f:
                lines = [ln.rstrip("\n") for ln in f.readlines()[-5000:] if f"#{sid}]" in ln]
        except OSError:
            lines = []
        return {"lines": lines[-max(1, min(n, 1000)):]}

    @router.get("/api/strategy/today")
    def today_trades(market: str = None, user=Depends(effective_user)):
        """For the Trading / Crypto Trading tabs: this user's strategies of that market + open and today's trades."""
        since = datetime.datetime.now(ai_chat.IST).strftime("%Y-%m-%d")
        return {"strategies": [view(s) for s in store.strategies(user["username"]) if not market or s["spec"]["market"] == market],
                "trades": store.user_trades(user["username"], market, since)}

    @router.post("/api/strategy/trades/{tid}/exit")
    def exit_trade(tid: int, user=Depends(effective_user)):
        if not store.request_exit(user["username"], tid):
            raise HTTPException(404, "no open trade with that id")
        return {"success": True, "message": "Exit sent — the engine closes it at the current price within ~5 seconds."}

    @router.get("/api/admin/strategies")
    def all_strategies(admin=Depends(auth.require_admin)):
        return {"strategies": [view(s) for s in store.strategies()], "engine": engine.running, "candle_fetches": engine.fetches}

    @router.post("/api/strategy/backtest")
    def backtest(payload: dict = Body(...), user=Depends(effective_user)):
        spec = checked(payload.get("spec"))
        key = (spec["market"], spec["symbol"], spec["timeframe"])
        days = se.BACKTEST_DAYS[spec["market"]][spec["timeframe"]]
        with bt_lock:  # one backtest fetch at a time (AngelOne's candle API is rate limited); candles cached 2 min
            hit = bt_cache.get(key)
            if not hit or time.time() - hit[0] > 120:
                try:
                    df = se.closed_only(data.candles(*key, days), spec["timeframe"])
                except Exception as e:
                    raise HTTPException(502, f"Could not load candles: {e}")
                hit = bt_cache[key] = (time.time(), df)
        df = hit[1]
        if len(df) <= se.WARMUP:
            raise HTTPException(502, "Not enough candle history for a backtest.")
        try:
            units = spec["quantity"] * data.units_per_qty(spec)
        except Exception as e:
            raise HTTPException(502, f"Could not get lot size: {e}")
        return {"result": se.backtest(spec, df, units), "days": days, "units": units}

    return router
