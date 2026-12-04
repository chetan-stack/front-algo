# "My Strategies" tab: a user describes a strategy in plain words, Claude turns it into a strategy SPEC
# (custom_spec.py) or asks for what's missing. Claude never writes code; custom_spec.validate() (plain code)
# decides whether a spec is complete and safe, and runs again on every save and start — the browser's copy is
# never trusted. Every user can backtest a spec and run saved ones (strategy_engine.py, one engine thread for all
# users): PAPER, or real money when the strategy's Live switch AND the account's With money are both on (the
# account's own bot service places the order). Storage: SmartApi/custom_strategy.db, by username.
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
- market "india": symbol NIFTY, BANKNIFTY or SENSEX, instrument "option" (expiry "current" = nearest weekly, "next" = the
  one after it, e.g. "next week's expiry"). Hours 09:15-15:30 IST,
  no new entries after 15:00, forced square-off 15:10. Mon-Fri.
- market "india", instrument "stock": any NSE stock, intraday cash (symbol = the NSE symbol, e.g. RELIANCE, SBIN, TCS,
  HDFCBANK), long and/or short. quantity = number of SHARES. Same hours as above. Stock candles have volume.
- market "india", instrument "commodity": MCX futures, nearest expiry: GOLD, GOLDM (gold mini), SILVER, SILVERM,
  CRUDEOIL, CRUDEOILM, NATURALGAS, COPPER. quantity = lots. Hours 09:00-23:30 IST, no new entries after 22:45, forced
  square-off 23:00, Mon-Fri. MCX candles have volume. "Gold on MCX" / "MCX crude" means this; plain "gold" without MCX:
  ask whether they mean MCX gold (rupees) or crypto XAUT (USD, 24x7).
- market "crypto": symbol BTC or ETH (instrument "option" or "future"), XAUT = gold (instrument "future" only). 24x7, prices in USD.
- Stock options/futures, other indices (FINNIFTY etc.), index futures, other MCX commodities, forex and anything else are
  not supported: say so (status "unsupported") and offer the closest supported version.

Spec fields:
- name: short name. direction: "long" (bullish entries), "short" (bearish), "both".
- stock / commodity: long = buy, short = sell (no strike, no option_action). Stoploss/target/trailing are on its own price.
- options: on a long signal the engine trades CE, on a short signal PE. option_action "buy" (buy CE/PE) or "sell" (sell the
  opposite side: long = sell PE, short = sell CE). strike ATM, ITM1-ITM3, OTM1-OTM10 (strikes away from ATM, for that
  option's type). expiry "current" (default) or "next". futures: long = buy, short = sell.
- MULTI-LEG options (India only): "legs": 2 to 4 of {"action": "buy"|"sell", "right": "signal"|"other", "strike"}; then
  leave strike and option_action out. "signal" = CE on a long signal and PE on a short signal, "other" = the opposite type,
  so one leg list mirrors itself: bull call spread on long = bear put spread on short. Every sold option must have a bought
  option of the same right (hedge) - naked selling is refused. Strikes are RELATIVE to ATM at entry, never fixed numbers:
  if the user names fixed strikes (e.g. 25900 / 25700), convert to the distance from today's ATM in strikes (NIFTY step 50,
  BANKNIFTY / SENSEX 100) and say so in the message. Examples: bear put spread (direction short) = buy signal ATM + sell
  signal OTM4; bull put credit spread (direction long) = sell other ATM + buy other OTM4; iron condor = sell signal OTM2,
  buy signal OTM5, sell other OTM2, buy other OTM5 (non-directional: use direction long with the entry rule, or both).
  Multi-leg risk is on the WHOLE position: stoploss {"type": "money", "value": rupees of net loss} (or atr/candle on the
  index), target {"type": "money"|"rr"|"none", ...}; trailing activate_after / trail_by are then rupees of net P&L.
  The engine reads live option prices itself and shows the net debit/credit and the broker margin before entry.
- timeframe: 1m 3m 5m 15m 1h (candle the rules are checked on, on candle close).
- entry_long / entry_short: {"mode": "all"|"any", "conditions": [{"left": operand, "op": ">"|"<"|">="|"<="|"crosses_above"|"crosses_below", "right": operand}]}
  operand {"ind": ..., "period": n, "mult": x, "value": n}. Indicators: close open high low volume (current candle),
  prev_high prev_low prev_close (previous candle), day_open prev_day_high prev_day_low prev_day_close, vwap,
  support resistance (the engine's own swing levels), ema sma rsi adx atr volume_avg (need period),
  macd macd_signal (12/26/9), supertrend (period, mult), bb_upper bb_middle bb_lower (period, mult = std devs),
  orb_high orb_low (period = opening-range minutes), value (a plain number in "value").
  India INDEX candles (instrument option) have NO volume: never use volume, volume_avg or vwap there (fine for stocks / MCX).
  Example "RSI above 60": {"left": {"ind": "rsi", "period": 14}, "op": ">", "right": {"ind": "value", "value": 60}}.
  "Price breaks above yesterday's high": close crosses_above prev_day_high.
- quantity: lots (India options, MCX), shares (stocks) or contracts (crypto), whole number.
- stoploss {"type": "points"|"percent"|"atr"|"candle"|"money", "value": n} (money = multi-leg only): for options, points/percent are on the option PREMIUM;
  atr (multiple of ATR(14) of the timeframe) and candle (beyond the signal candle's low/high plus value points buffer) are on
  the index/coin chart price, and then target and trailing are measured on the chart price too. Futures: always the price.
- target {"type": "points"|"percent"|"rr"|"none"|"money", "value": n} (money = multi-leg only): rr = multiple of the stoploss distance; none only with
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


def make_router(smartapi_dir, effective_user, india_ltp, india_candles, scrip_rows, start_engine=True, india_margin=None):
    """effective_user = server's dependency (honours admin act-as). india_ltp / india_candles / scrip_rows / india_margin =
    the backend's shared AngelOne session (rest_ltp, live_feed.get_historical_candles, live_feed._fetch_scrip_master,
    getMarginApi)."""
    store = se.Store(f"{smartapi_dir}/custom_strategy.db")
    data = se.Data(india_ltp, india_candles, scrip_rows, india_margin)
    def port_of(username, market):  # the account's own bot service: India ai_order_service, crypto webviewdataapi
        u = next((u for u in auth.list_users() if u["username"] == username), None)
        return u and (u["ai_port"] if market == "india" else u["crypto_port"])

    engine = se.Engine(store, data, f"{smartapi_dir}/.custom_strategy_engine.lock", log_dir=f"{smartapi_dir}/logs",
                       live=se.Live(port_of))
    if start_engine:
        engine.start()
    bt_cache, bt_lock = {}, threading.Lock()

    def symbol_problems(clean):
        """Stocks / MCX: the symbol must exist in AngelOne's scrip master (validate() only checks its shape)."""
        if clean["market"] == "india" and clean["instrument"] in se.PLAIN:
            try:
                data.plain_row(clean["instrument"], clean["symbol"])
            except Exception as e:
                return [str(e)]
        return []
    router = APIRouter()
    now = lambda: f"{datetime.datetime.now(ai_chat.IST):%Y-%m-%d %H:%M}"
    m_cache, m_lock = {}, threading.Lock()

    def margin_preview(spec):
        """Money one entry needs right now, per signal side: the contracts it would trade, net premium, broker margin.
        Cached 60s per spec (broker rate limits); computed only when asked, never on the 10s list poll."""
        key = json.dumps(spec, sort_keys=True)
        with m_lock:
            hit = m_cache.get(key)
            if hit and time.time() - hit[0] < 60:
                return hit[1]
        spot = data.chart_price(spec)
        out = []
        for side in ("long", "short"):
            if not spec.get(f"entry_{side}"):
                continue
            extra = ""
            if spec.get("legs"):
                legs = [(l["action"], c, data.contract_price(c)) for l in spec["legs"] for c in [data.pick_contract(spec, side, spot, leg=l)]]
                qty = spec["quantity"] * legs[0][1]["units_per_qty"]
            else:
                c = data.pick_contract(spec, side, spot)
                inst = se.instrument_side(spec, side)[0]
                legs = [("buy" if inst > 0 else "sell", c, data.contract_price(c))]
                if spec["market"] == "india" and spec["instrument"] == "option" and inst < 0:
                    h = data.pick_contract(spec, side, spot, extra_otm=se.HEDGE_OTM_STEPS)
                    legs.insert(0, ("buy", h, data.contract_price(h)))
                    extra = " · incl. the hedge live selling adds"
                qty = spec["quantity"] * c["lot"] if "lot" in c else spec["quantity"] * c["units_per_qty"]
            amount, note = data.margin(spec, legs, qty)
            out.append({"side": side, "contracts": [f"{a.upper()} {c['label']} @ {px:g}" for a, c, px in legs],
                        "net_premium": round(sum((1 if a == "buy" else -1) * px for a, _, px in legs), 2) if spec["instrument"] == "option" else None,
                        "margin": amount, "note": note + extra})
        res = {"sides": out, "currency": "INR" if spec["market"] == "india" else "USD", "spot": spot,
               "at": f"{datetime.datetime.now(ai_chat.IST):%H:%M:%S}"}
        with m_lock:
            m_cache.clear() if len(m_cache) > 200 else None
            m_cache[key] = (time.time(), res)
        return res

    def margin_or_502(spec):
        try:
            return margin_preview(spec)
        except Exception as e:
            raise HTTPException(502, f"Could not get prices / margin now: {str(e)[:200]}")

    def mine(user, sid):
        s = store.get(user["username"], sid)
        if not s:
            raise HTTPException(404, "no such strategy")
        return s

    def checked(spec):
        clean, problems = custom_spec.validate(spec)
        if not problems:
            problems = symbol_problems(clean)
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
        engine.log(user["username"], s["name"], sid, "started by user (" + (
            "Live switch ON: real money when the account's With money is on" if s.get("live") else "paper mode") + ")")
        return {"strategy": view(mine(user, sid))}

    @router.post("/api/strategy/{sid}/live")
    def set_live(sid: str, payload: dict = Body(...), user=Depends(effective_user)):
        """The strategy's own Live switch. Real money also needs the account's With money on; trades already open
        keep the mode they entered with."""
        s = mine(user, sid)
        on = bool(payload.get("on"))
        spec = s["spec"]
        if on and spec["market"] == "crypto" and spec["instrument"] == "option" and spec.get("option_action") == "sell":
            raise HTTPException(400, "Crypto option selling can't trade real money (DeltaEx sells here only close positions).")
        if on and spec["market"] == "crypto" and user["crypto_port"] is None:
            raise HTTPException(400, "This account has no crypto trading setup.")
        store.set_live(user["username"], sid, on)
        engine.log(user["username"], s["name"], sid, f"Live switch turned {'ON' if on else 'OFF'} by user"
                   + (" - new entries trade real money while the account's With money is on" if on else " - new entries are paper"))
        return {"strategy": view(mine(user, sid))}

    @router.post("/api/strategy/{sid}/stop")
    def stop(sid: str, user=Depends(effective_user)):
        s = mine(user, sid)
        store.set_status(user["username"], sid, "stopped")  # the engine closes any open trade (paper or live) on its next tick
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

    @router.post("/api/strategy/margin")
    def margin_for_spec(payload: dict = Body(...), user=Depends(effective_user)):
        """Draft preview: money needed for one entry now."""
        return margin_or_502(checked(payload.get("spec")))

    @router.get("/api/strategy/{sid}/margin")
    def margin_for_strategy(sid: str, user=Depends(effective_user)):
        return margin_or_502(mine(user, sid)["spec"])

    @router.get("/api/strategy/today")
    def today_trades(market: str = None, user=Depends(effective_user)):
        """For the Trading / Crypto Trading tabs: this user's strategies of that market + open and today's trades."""
        since = datetime.datetime.now(ai_chat.IST).strftime("%Y-%m-%d")
        return {"strategies": [view(s) for s in store.strategies(user["username"]) if not market or s["spec"]["market"] == market],
                "trades": store.user_trades(user["username"], market, since)}

    @router.get("/api/strategy/month")
    def month_pnl(month: str, market: str = None, user=Depends(effective_user)):
        """Closed My Strategies trades of one month (YYYY-MM), per exit day, for the Trading tabs' month card/calendar."""
        return {"days": store.month_pnl(user["username"], market, month)}

    @router.post("/api/strategy/trades/{tid}/exit")
    def exit_trade(tid: int, user=Depends(effective_user)):
        if not store.request_exit(user["username"], tid):
            raise HTTPException(404, "no open trade with that id")
        return {"success": True, "message": "Exit sent — the engine closes it within ~5 seconds (a live trade at the broker)."}

    @router.get("/api/admin/strategies")
    def all_strategies(admin=Depends(auth.require_admin)):
        return {"strategies": [view(s) for s in store.strategies()], "engine": engine.running, "candle_fetches": engine.fetches}

    @router.post("/api/strategy/backtest")
    def backtest(payload: dict = Body(...), user=Depends(effective_user)):
        spec = checked(payload.get("spec"))
        key = (spec["market"], spec["symbol"], spec["timeframe"], se.chart_kind(spec))
        days = se.BACKTEST_DAYS[spec["market"]][spec["timeframe"]]
        with bt_lock:  # one backtest fetch at a time (AngelOne's candle API is rate limited); candles cached 2 min
            hit = bt_cache.get(key)
            if not hit or time.time() - hit[0] > 120:
                try:
                    df = se.closed_only(data.candles(*key[:3], days, key[3]), spec["timeframe"])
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
