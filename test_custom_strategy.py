"""Offline checks for My Strategies (custom_spec + strategy_engine): no network, temp DB.
Run: .venv/bin/python test_custom_strategy.py"""
import json
import os
import tempfile

import numpy as np
import pandas as pd

import custom_spec
import strategy_engine as se

IST = se.IST


def frame(closes, start="2026-11-23 09:15", tf=5, spread=2.0):
    idx = pd.date_range(start, periods=len(closes), freq=f"{tf}min", tz=IST)
    c = pd.Series(closes, index=idx, dtype=float)
    o = c.shift(1).fillna(c.iloc[0])
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + spread, "low": np.minimum(o, c) - spread, "close": c, "volume": 100.0})


def spec(**kw):
    base = {"name": "t", "market": "crypto", "symbol": "BTC", "instrument": "future", "direction": "long", "timeframe": "5m",
            "quantity": 1, "entry_long": {"mode": "all", "conditions": [
                {"left": {"ind": "close"}, "op": "crosses_above", "right": {"ind": "sma", "period": 5}}]},
            "stoploss": {"type": "points", "value": 50}, "target": {"type": "points", "value": 100}, "days": list(custom_spec.DAYS),
            "max_trades_per_day": 20}
    base.update(kw)
    clean, err = custom_spec.validate(base)
    assert not err, err
    return clean


def test_indicators():
    df = frame(list(range(100, 200)))
    s = lambda **o: se.series(df, o, "india")
    assert np.allclose(s(ind="ema", period=10), df.close.ewm(span=10, adjust=False).mean())
    assert s(ind="rsi", period=14).iloc[-1] > 99  # only up moves
    assert abs(se._atr(frame([100] * 50, spread=1.0), 14).iloc[-1] - 2.0) < 1e-6  # constant 2-point bars
    assert s(ind="prev_high").iloc[5] == df.high.iloc[4]
    two_days = pd.concat([frame([100, 110, 105], start="2026-11-23 09:15"), frame([120, 121], start="2026-11-24 09:15")])
    pdh = se.series(two_days, {"ind": "prev_day_high"}, "india")
    assert np.isnan(pdh.iloc[0]) and pdh.iloc[3] == two_days.high.iloc[:3].max()
    orb = se.series(frame([100, 130, 90, 95, 99]), {"ind": "orb_high", "period": 10}, "india")  # 5m bars: first 2 = range
    assert np.isnan(orb.iloc[1]) and orb.iloc[2] == frame([100, 130]).high.max()
    st = se._supertrend(frame(list(range(100, 160)) + list(range(160, 100, -1)), spread=1.0), 10, 3)
    c = frame(list(range(100, 160)) + list(range(160, 100, -1))).close
    assert st.iloc[50] < c.iloc[50] and st.iloc[-1] > c.iloc[-1]  # below price in the rise, above in the fall


def test_signal_and_levels():
    df = frame([10, 10, 10, 10, 10, 9, 12, 13])
    sig = se.signal(df, {"mode": "all", "conditions": [{"left": {"ind": "close"}, "op": "crosses_above", "right": {"ind": "sma", "period": 3}}]}, "crypto")
    assert list(sig) == [False] * 6 + [True, False]  # only the bar that crosses
    opt = spec(market="india", symbol="NIFTY", instrument="option", strike="ATM", target={"type": "rr", "value": 2},
               stoploss={"type": "points", "value": 20})
    lv = se.levels(opt, "long", 100, None, 0)
    assert (lv["basis"], lv["sign"], lv["sl"], lv["target"]) == ("instrument", 1, 80, 140)
    sell = {**opt, "option_action": "sell"}
    assert se.instrument_side(sell, "long") == (-1, "PE")
    lv = se.levels(sell, "long", 100, None, 0)
    assert (lv["sign"], lv["sl"], lv["target"]) == (-1, 120, 60)  # short premium: stop above, target below
    fut = spec(direction="short", entry_short={"mode": "all", "conditions": [{"left": {"ind": "close"}, "op": "<", "right": {"ind": "value", "value": 1}}]},
               stoploss={"type": "candle", "value": 5})
    lv = se.levels(fut, "short", 1000, {"high": 1010, "low": 990}, 0)
    assert (lv["basis"], lv["sign"], lv["sl"], lv["target"]) == ("chart", -1, 1015, 900)
    pos = {"sign": 1, "p0": 100, "sl": 80, "target": 140}
    assert se.check_exit(pos, 150, 70)[0] == "stoploss"  # both touched in one candle: stop first
    assert se.check_exit(pos, 141, 90) == ("target", 140)
    se.trail(pos, 130, {"activate_after": 20, "trail_by": 10})
    assert pos["sl"] == 120 and se.check_exit(pos, 125, 119) == ("trailing stop", 120)


def test_squareoff_at():
    at = lambda e, sq: se.squareoff_at(pd.Timestamp(e, tz=IST), sq)
    assert at("2026-11-26 10:00", "15:10") == pd.Timestamp("2026-11-26 15:10", tz=IST)
    assert at("2026-11-26 20:00", "15:10") == pd.Timestamp("2026-11-27 15:10", tz=IST)  # entered after: next day
    assert at("2026-11-26 10:00", None) is None


def test_backtest():
    wave = list(np.concatenate([np.linspace(1000, 1300, 40), np.linspace(1300, 900, 40)] * 3))
    r = se.backtest(spec(), frame(wave, start="2026-11-23 00:00"), units=1)
    assert r["trades"] > 0 and r["wins"] + r["losses"] == r["trades"]
    for t in r["list"]:
        if t["exit_reason"] in ("stoploss", "target"):
            assert t["pnl"] == {"stoploss": -50, "target": 100}[t["exit_reason"]], t
    assert r["pnl"] == round(sum(t["pnl"] for t in r["list"]), 2)
    india = spec(market="india", symbol="NIFTY", instrument="option", strike="ATM", direction="long")
    days = pd.concat([frame(wave[:75], start=f"2026-11-{d} 09:15") for d in (23, 24, 25)])
    r = se.backtest(india, days, units=65)
    assert r["estimated"] and r["currency"] == "INR"
    for t in r["list"]:
        assert t["entry_time"][11:16] <= "15:00" and t["exit_time"][11:16] <= "15:10", t  # India hours kept


class FakeData:
    def __init__(self):
        self.df, self.px = None, 0.0

    def candles(self, *a):
        return self.df

    def chart_price(self, spec):
        return self.px

    def contract_price(self, c):
        return self.px

    def pick_contract(self, spec, side, spot, extra_otm=0):
        return {"market": "crypto", "symbol": "BTCUSD", "label": "BTCUSD perpetual", "units_per_qty": 0.001}


def test_forming_candle_never_cached():
    with tempfile.TemporaryDirectory() as d:
        data = FakeData()
        eng = se.Engine(se.Store(os.path.join(d, "t.db")), data, os.path.join(d, "lock"))
        now = pd.Timestamp.now(tz=IST).floor("min")
        data.df = frame([1000.0] * 70, start=now - pd.Timedelta(minutes=69), tf=1)  # last row = the forming candle
        df = eng._bars(spec(timeframe="1m"))
        assert df.index[-1] == now - pd.Timedelta(minutes=1), df.index[-1]  # only finished candles kept


def test_live_engine():
    with tempfile.TemporaryDirectory() as d:
        store, data = se.Store(os.path.join(d, "t.db")), FakeData()
        eng = se.Engine(store, data, os.path.join(d, "lock"), log_dir=d)
        sp = spec(timeframe="1m", start_time="00:00", end_time="23:59")
        s = store.save("alice", None, sp, "now")
        store.set_status("alice", s["id"], "running")
        now = pd.Timestamp.now(tz=IST).floor("min")
        flat = [1000.0] * 80
        data.df = frame(flat, start=now - pd.Timedelta(minutes=80), tf=1)  # last closed bar = now-1m
        data.px = 1000
        eng.tick()
        assert store.open_trades() == [] and "waiting" in eng.status[s["id"]]["note"]  # first look never trades
        data.df = frame(flat[:-1] + [990.0, 1020.0], start=now - pd.Timedelta(minutes=81), tf=1)  # new CLOSED bar crosses above SMA
        eng.last_bar[s["id"]] -= pd.Timedelta(minutes=1)  # the "next" candle has closed
        eng.bars.clear()
        data.px = 1020
        eng.tick()
        (t,) = store.open_trades()
        assert (t["entry_px"], t["sl"], t["target"], t["inst"]) == (1020, 970, 1120, 1), t
        data.px = 1125
        eng.tick()
        assert store.open_trades() == []
        (done,) = store.trades("alice", s["id"])
        assert done["exit_reason"] == "target" and abs(done["pnl"] - 105 * 0.001) < 1e-9, done
        assert store.trades("bob", s["id"]) == []  # other users never see it
        log = open(eng.log_path("alice")).read()
        assert "PAPER order ENTRY BUY BTCUSD perpetual" in log and "PAPER order EXIT" in log and "target" in log, log
        assert not os.path.exists(os.path.join(d, "bob_custom_strategy.log"))
        # Exit button: the engine closes it on its next tick
        eng.last_bar[s["id"]] -= pd.Timedelta(minutes=1)
        eng.bars.clear()
        data.px = 1020
        eng.tick()
        (t,) = store.open_trades()
        assert store.request_exit("bob", t["id"]) == 0 and store.request_exit("alice", t["id"]) == 1  # only the owner
        eng.tick()
        assert store.open_trades() == [] and store.trades("alice", s["id"])[0]["exit_reason"] == "exited by user"
        # stopping a strategy closes its open trade
        eng.last_bar[s["id"]] -= pd.Timedelta(minutes=1)
        eng.bars.clear()
        data.px = 1020
        eng.tick()
        assert len(store.open_trades()) == 1
        store.set_status("alice", s["id"], "stopped")
        data.px = 1010
        eng.tick()
        assert store.open_trades() == [] and store.trades("alice", s["id"])[0]["exit_reason"] == "strategy stopped"
        # only one engine per lock file
        eng._loop = lambda: None  # lock check only: no background thread writing into the temp dir
        assert eng.start() and not se.Engine(store, data, os.path.join(d, "lock")).start()


class FakeLive:
    """The account's bot service: answers set per action; records every call."""

    def __init__(self):
        self.calls, self.answers = [], {}

    def call(self, username, market, action, payload):
        self.calls.append((action, payload))
        a = self.answers.get(action, {"ok": True})
        if isinstance(a, Exception):
            raise a
        return a(payload) if callable(a) else a


def _live_setup(d, live_on=True):
    store, data, live = se.Store(os.path.join(d, "t.db")), FakeData(), FakeLive()
    eng = se.Engine(store, data, os.path.join(d, "lock"), log_dir=d, live=live)
    s = store.save("alice", None, spec(timeframe="1m", start_time="00:00", end_time="23:59"), "now")
    store.set_status("alice", s["id"], "running")
    store.set_live("alice", s["id"], live_on)
    now = pd.Timestamp.now(tz=IST).floor("min")
    flat = [1000.0] * 80
    data.df = frame(flat, start=now - pd.Timedelta(minutes=80), tf=1)
    data.px = 1000
    eng.tick()  # first look: waits for the next candle

    def signal():  # a new closed candle that crosses above the SMA
        data.df = frame(flat[:-1] + [990.0, 1020.0], start=now - pd.Timedelta(minutes=81), tf=1)
        eng.last_bar[s["id"]] -= pd.Timedelta(minutes=1)
        eng.bars.clear()
        data.px = 1020
        eng.tick()
    return store, data, live, eng, s, signal


def test_live_switch_off_never_calls_the_broker():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d, live_on=False)
        signal()
        (t,) = store.open_trades()
        assert t["mode"] == "paper" and live.calls == []


def test_live_with_money_off_trades_paper():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        live.answers["enter"] = {"mode": "paper"}
        signal()
        (t,) = store.open_trades()
        assert t["mode"] == "paper" and [c[0] for c in live.calls] == ["enter"]
        data.px = 1125
        eng.tick()  # paper exit: never sent to the broker
        assert store.open_trades() == [] and [c[0] for c in live.calls] == ["enter"]
        assert "With money is off" in open(eng.log_path("alice")).read()


def test_live_entry_uses_fill_and_exits_at_broker():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        live.answers["enter"] = {"mode": "live", "filled": 2, "avg": 1021.5}
        signal()
        (t,) = store.open_trades()
        req = live.calls[0][1]
        assert req["tid"] == t["id"] and req["side"] == "buy" and req["symbol"] == "BTCUSD" and req["kind"] == "future"
        assert t["mode"] == "live" and t["entry_px"] == 1021.5 and abs(t["units"] - 0.002) < 1e-12, t
        live.answers["exit"] = {"ok": False, "message": "rate limited"}
        data.px = 1125
        eng.tick()  # target hit, broker exit fails: trade stays open, no new entry
        (t2,) = store.open_trades()
        assert t2["id"] == t["id"] and t2["exit_req"] == 1
        assert "not complete" in open(eng.log_path("alice")).read()
        eng._exit_wait.clear()
        live.answers["exit"] = {"ok": True, "price": 1124.0}
        eng.tick()
        assert store.open_trades() == []
        done = store.trades("alice", s["id"])[0]
        assert done["exit_px"] == 1124.0 and abs(done["pnl"] - (1124.0 - 1021.5) * 0.002) < 1e-9, done
        assert "💰 LIVE order EXIT" in open(eng.log_path("alice")).read()


def test_live_entry_refused_is_not_a_trade():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        live.answers["enter"] = {"mode": "error", "message": "not enough funds"}
        signal()
        assert store.open_trades() == [] and store.today(s["id"])["trades"] == 0  # doesn't use up max trades
        assert store.user_trades("alice") == [] and "not enough funds" in eng.status[s["id"]]["error"]


def test_live_lost_answer_is_resolved_never_guessed():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        live.answers["enter"] = TimeoutError("read timed out")
        live.answers["status"] = {"ok": True, "open": True, "filled": 1, "avg": 1019.0}
        signal()
        assert store.open_trades() == [] and len(store.open_trades("pending")) == 1
        live.answers["enter"] = {"mode": "live", "filled": 1, "avg": 1}  # must never be asked again
        eng.tick()
        (t,) = store.open_trades()
        assert t["mode"] == "live" and t["entry_px"] == 1019.0
        assert [c[0] for c in live.calls].count("enter") == 1


def test_live_closed_at_broker_is_recorded():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        live.answers["enter"] = {"mode": "live", "filled": 1, "avg": 1020.0}
        live.answers["status"] = {"ok": True, "open": False, "price": 975.0, "message": "broker stoploss filled"}
        signal()
        eng._live_checked.clear()
        data.px = 1000
        eng.tick()
        assert store.open_trades() == [] and store.trades("alice", s["id"])[0]["exit_reason"] == "broker stoploss filled"


def test_live_crypto_option_sell_is_refused():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        sp = spec(timeframe="1m", start_time="00:00", end_time="23:59", instrument="option", strike="ATM", option_action="sell")
        store.save("alice", s["id"], sp, "now")
        signal()
        assert store.open_trades() == [] and live.calls == [] and "option selling" in eng.status[s["id"]]["error"]


SCRIP = [  # just enough AngelOne scrip master
    {"exch_seg": "NSE", "instrumenttype": "", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "token": "2885", "lotsize": "1", "tick_size": "10.000000", "expiry": ""},
    {"exch_seg": "MCX", "instrumenttype": "FUTCOM", "symbol": "GOLD04DEC26FUT", "name": "GOLD", "token": "495213", "lotsize": "1", "tick_size": "100.000000", "expiry": "04DEC2026"},
    {"exch_seg": "MCX", "instrumenttype": "FUTCOM", "symbol": "GOLD05FEB27FUT", "name": "GOLD", "token": "559933", "lotsize": "1", "tick_size": "100.000000", "expiry": "05FEB2027"},
    {"exch_seg": "MCX", "instrumenttype": "FUTCOM", "symbol": "CRUDEOIL18DEC26FUT", "name": "CRUDEOIL", "token": "576264", "lotsize": "100", "tick_size": "100.000000", "expiry": "18DEC2026"},
    {"exch_seg": "NFO", "instrumenttype": "OPTIDX", "symbol": "NIFTY01DEC2625800PE", "name": "NIFTY", "token": "47846", "lotsize": "65", "tick_size": "5.000000",
     "expiry": "01DEC2026", "strike": "2580000.000000"},
]


def india(**kw):
    return spec(market="india", symbol=kw.pop("symbol", "RELIANCE"), instrument=kw.pop("instrument", "stock"), strike=None, **kw)


def test_stock_and_mcx_contracts():
    d = se.Data(lambda *a: 0, lambda *a: [], lambda: SCRIP)
    c = d.plain_contract(india(quantity=10))
    assert (c["exch"], c["tradingsymbol"], c["token"], c["lot"], c["units_per_qty"], c["tick"], c["chart"]) == \
        ("NSE", "RELIANCE-EQ", "2885", 1, 1, 0.1, "NSE:RELIANCE"), c
    g = d.plain_contract(india(symbol="GOLD", instrument="commodity", quantity=2))
    today = pd.Timestamp.now(tz=IST).date()
    assert g["tradingsymbol"] == ("GOLD04DEC26FUT" if today < pd.Timestamp("2026-12-04").date() else "GOLD05FEB27FUT"), g
    assert (g["lot"], g["per_unit"], g["units_per_qty"], g["tick"], g["chart"]) == (1, 100, 100, 1.0, "MCX:GOLD1!"), g  # ₹100 per ₹1 per lot
    cr = d.plain_contract(india(symbol="CRUDEOIL", instrument="commodity", quantity=1))
    assert (cr["lot"], cr["units_per_qty"]) == (100, 100), cr  # 100 barrels: order qty 100 per lot
    assert d.units_per_qty(india(symbol="GOLD", instrument="commodity")) == 100
    try:
        d.plain_row("stock", "NOSUCH")
        raise AssertionError("unknown stock must fail")
    except RuntimeError:
        pass
    # instruments: plain buy/sell, levels on its own price, never the index
    sp = india()
    assert se.instrument_side(sp, "short") == (-1, None) and se.basis_of(sp) == "instrument"
    assert se.basis_of(india(stoploss={"type": "atr", "value": 2})) == "instrument"
    assert se.chart_kind(sp) == "stock" and se.chart_kind(spec()) == "" and se.session(india(symbol="GOLD", instrument="commodity")) == ("09:00", "23:30")


def test_live_request_shapes():
    lv = {"sl": 2440.0, "basis": "instrument"}
    c = {"exch": "NSE", "tradingsymbol": "RELIANCE-EQ", "token": "2885", "lot": 1, "tick": 0.1}
    r = se.live_request(india(quantity=10, direction="both", entry_short=spec()["entry_long"]), "short", c, None, 10, 2460.0, {"sl": 2480.0, "basis": "instrument"}, 2460.0)
    assert (r["kind"], r["segment"], r["qty"], r["tick"], r["sl_points"]) == ("sell", "stock", 10, 0.1, 20.0), r
    g = {"exch": "MCX", "tradingsymbol": "CRUDEOIL18DEC26FUT", "token": "576264", "lot": 100, "tick": 1.0}
    r = se.live_request(india(symbol="CRUDEOIL", instrument="commodity", quantity=2), "long", g, None, 200, 6000.0, {"sl": 5950.0, "basis": "instrument"}, 6000.0)
    assert (r["kind"], r["qty"], r["sl_points"]) == ("buy", 200, 50.0), r  # 2 lots x 100 barrels
    # old NIFTY option request: same fields as before (+ segment, which the service treats as the old path)
    opt = spec(market="india", symbol="NIFTY", instrument="option", strike="ATM")
    oc = {"exch": "NFO", "tradingsymbol": "NIFTY01DEC2625800PE", "token": "47846"}
    r = se.live_request(opt, "long", oc, None, 65, 126.7, {"sl": 111.7, "basis": "instrument"}, 25800)
    assert r == {"kind": "buy", "segment": "option", "main": {"symbol": "NIFTY01DEC2625800PE", "token": "47846", "exch": "NFO"},
                 "qty": 65, "ltp": 126.7, "sl_points": 15.0}, r


def test_mcx_backtest_pnl_units():
    sp = india(symbol="GOLD", instrument="commodity", quantity=1, timeframe="5m", target={"type": "points", "value": 100})
    closes = [130000.0] * 70 + [129990.0, 130020.0] + [130200.0] * 5
    res = se.backtest(sp, frame(closes, start="2026-11-23 10:00", tf=5, spread=1.0), units=100)
    t = res["list"][0]
    assert t["exit_reason"] == "target" and abs(t["pnl"] - 100 * 100) < 1e-6 and res["estimated"] is False, t  # 100 pts x ₹100


def test_mcx_live_fill_units():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s, signal = _live_setup(d)
        sp = india(symbol="GOLD", instrument="commodity", quantity=2, timeframe="1m")
        t = {"id": 1, "market": "india", "contract": '{"label": "GOLD04DEC26FUT", "per_unit": 100, "units_per_qty": 100, "lot": 1}',
             "entry_px": 130000.0, "basis": "instrument", "side": "long", "qty": 2, "units": 200, "inst": 1, "sl": 1, "target": None, "hedge": None}
        store.insert_trade({k: v for k, v in t.items() if k != "id"} | {"strategy_id": s["id"], "username": "alice", "strategy_name": "g",
                            "status": "pending", "mode": "live", "currency": "INR", "entry_time": "2026-11-30 10:00:00"})
        eng._apply_entry({**s, "spec": sp}, t, {"mode": "live", "filled": 2, "avg": 130010.0}, "test")
        got = store.get_trade(1)
        assert got["units"] == 200 and got["entry_px"] == 130010.0 and got["status"] == "open", got  # 2 lots x ₹100


# ---------------------------------------------------------------- multi-leg options + margin

LEGS = [{"action": "buy", "right": "signal", "strike": "ITM1"}, {"action": "sell", "right": "signal", "strike": "OTM3"}]


def legs_spec(**kw):
    return spec(market="india", symbol="NIFTY", instrument="option", strike=None, legs=LEGS,
                stoploss={"type": "money", "value": 1000}, target={"type": "money", "value": 2000}, **kw)


class FakeLegData(FakeData):
    def __init__(self):
        super().__init__()
        self.prices, self.margins = {}, []

    def pick_contract(self, spec, side, spot, extra_otm=0, leg=None):
        name = f"NIFTY{leg['strike']}{se.leg_right(leg, side)}"
        return {"market": "india", "exch": "NFO", "tradingsymbol": name, "token": name, "label": name, "units_per_qty": 65, "expiry": None}

    def contract_price(self, c):
        return self.prices[c["tradingsymbol"]]

    def margin(self, spec, legs, qty):
        self.margins.append(([(a, c["tradingsymbol"]) for a, c, _ in legs], qty))
        return 30000.0, "broker margin"


def _legs_setup(d, live_on=False):
    store, data, live = se.Store(os.path.join(d, "t.db")), FakeLegData(), FakeLive()
    eng = se.Engine(store, data, os.path.join(d, "lock"), log_dir=d, live=live)
    eng._india_open = lambda *a: True  # test any time of day
    sp = {**legs_spec(timeframe="1m"), "start_time": "00:00", "end_time": "23:59", "days": list(custom_spec.DAYS), "squareoff_time": None}
    s = store.save("alice", None, sp, "now")
    store.set_status("alice", s["id"], "running")
    store.set_live("alice", s["id"], live_on)
    now = pd.Timestamp.now(tz=IST).floor("min")
    flat = [1000.0] * 80
    data.df = frame(flat, start=now - pd.Timedelta(minutes=80), tf=1)
    data.px = 1000
    data.prices = {"NIFTYITM1CE": 120.0, "NIFTYOTM3CE": 40.0}
    eng.tick()
    data.df = frame(flat[:-1] + [990.0, 1020.0], start=now - pd.Timedelta(minutes=81), tf=1)
    eng.last_bar[s["id"]] -= pd.Timedelta(minutes=1)
    eng.bars.clear()
    return store, data, live, eng, s


def test_legs_paper_net_pnl_target_and_margin():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s = _legs_setup(d)
        eng.tick()
        (t,) = store.open_trades()
        assert (t["entry_px"], t["units"], t["inst"], t["basis"], t["sl"], t["target"]) == (80.0, 65, 1, "pnl", -1000, 2000), t
        assert (t["margin"], t["margin_note"]) == (30000.0, "broker margin") and live.calls == []
        assert data.margins == [([("buy", "NIFTYITM1CE"), ("sell", "NIFTYOTM3CE")], 65)]
        data.prices = {"NIFTYITM1CE": 160.0, "NIFTYOTM3CE": 50.0}  # net 110: +1950, below target
        eng.tick()
        (t,) = store.open_trades()
        assert t["last_px"] == 110.0 and abs((t["last_px"] - t["entry_px"]) * t["units"] - 1950) < 1e-9
        data.prices = {"NIFTYITM1CE": 165.0, "NIFTYOTM3CE": 50.0}  # net 115: +2275 >= 2000 target
        eng.tick()
        (done,) = store.trades("alice", s["id"])
        assert done["exit_reason"] == "target" and done["exit_px"] == 115.0 and abs(done["pnl"] - 2275) < 1e-9, done
        legs = json.loads(done["legs"])
        assert [l["exit_px"] for l in legs] == [165.0, 50.0]
        log = open(eng.log_path("alice")).read()
        assert "PAPER order ENTRY 2-LEG +NIFTYITM1CE −NIFTYOTM3CE" in log and "margin ₹30,000" in log and "net P&L" in log, log


def test_legs_money_stoploss():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s = _legs_setup(d)
        eng.tick()
        data.prices = {"NIFTYITM1CE": 100.0, "NIFTYOTM3CE": 35.0}  # net 65: -975, still open
        eng.tick()
        assert len(store.open_trades()) == 1
        data.prices = {"NIFTYITM1CE": 98.0, "NIFTYOTM3CE": 35.0}  # net 63: -1105
        eng.tick()
        assert store.trades("alice", s["id"])[0]["exit_reason"] == "stoploss"


def test_legs_live_fill_and_exit_at_broker():
    with tempfile.TemporaryDirectory() as d:
        store, data, live, eng, s = _legs_setup(d, live_on=True)
        live.answers["enter"] = {"mode": "live", "margin": 45000, "legs": [{"i": 0, "filled": 65, "avg": 121.0}, {"i": 1, "filled": 65, "avg": 39.0}]}
        eng.tick()
        (t,) = store.open_trades()
        req = live.calls[0][1]
        assert req["kind"] == "legs" and [l["action"] for l in req["legs"]] == ["buy", "sell"] and req["qty"] == 65, req
        assert (t["mode"], t["entry_px"], t["margin"]) == ("live", 82.0, 45000.0), t
        live.answers["exit"] = {"ok": True, "legs": [{"i": 0, "price": 130.0}, {"i": 1, "price": 45.0}]}
        store.set_status("alice", s["id"], "stopped")
        eng.tick()
        exit_call = [c for c in live.calls if c[0] == "exit"][0][1]
        assert exit_call["legs"] is True and exit_call["tid"] == t["id"]
        done = store.trades("alice", s["id"])[0]
        assert done["exit_px"] == 85.0 and abs(done["pnl"] - 3 * 65) < 1e-9, done


def test_legs_uneven_live_fill_pnl():
    """A sell leg filled 30 of 65: P&L still per leg, via the weighted net price."""
    legs = [{"action": "buy", "units": 65, "last_px": 0}, {"action": "sell", "units": 30, "last_px": 0}]
    e, x = se.net_px(legs, [120, 40]), se.net_px(legs, [130, 50])
    assert abs((x - e) * 65 - (10 * 65 - 10 * 30)) < 1e-9


def test_legs_backtest_and_contracts():
    wave = list(np.concatenate([np.linspace(25000, 25300, 40), np.linspace(25300, 24900, 40)] * 3))
    days = pd.concat([frame(wave[:75], start=f"2026-11-{d} 09:15") for d in (23, 24, 25)])
    r = se.backtest(legs_spec(), days, units=65)
    assert r["trades"] > 0 and r["estimated"]
    for t in r["list"]:
        if t["exit_reason"] in ("stoploss", "target"):
            assert abs(t["pnl"] - {"stoploss": -1000, "target": 2000}[t["exit_reason"]]) < 1, t
    assert se.strike_steps("ITM2") == -2 and se.strike_steps("OTM10") == 10 and se.strike_delta("OTM1") == 0.4
    # expiry: current = nearest, next = the one after (rows built around today so the test never ages)
    today = pd.Timestamp.now(tz=IST).date()
    rows = [{"exch_seg": "NFO", "instrumenttype": "OPTIDX", "name": "NIFTY", "token": f"T{k}", "lotsize": "65",
             "symbol": f"NIFTY{k}{25800 + 50 * j}{r_}", "expiry": (today + pd.Timedelta(days=7 * k)).strftime("%d%b%Y").upper(),
             "strike": f"{(25800 + 50 * j) * 100}.000000"} for k in (1, 2) for j in range(-6, 7) for r_ in ("CE", "PE")]
    dd = se.Data(lambda *a: 0, lambda *a: [], lambda: rows)
    sp = legs_spec()
    a = dd.pick_contract(sp, "short", 25810, leg=LEGS[0])  # bear side: ITM1 put = one strike above ATM
    b = dd.pick_contract({**sp, "expiry": "next"}, "short", 25810, leg=LEGS[1])
    assert a["tradingsymbol"] == "NIFTY125850PE" and b["tradingsymbol"] == "NIFTY225650PE", (a, b)


def test_margin_estimates():
    calls = []
    def api(pos):
        calls.append(pos)
        return 52000.0
    dd = se.Data(lambda *a: 0, lambda *a: [], lambda: [], india_margin=api)
    c1, c2 = {"exch": "NFO", "token": "1"}, {"exch": "NFO", "token": "2"}
    assert dd.margin(legs_spec(), [("buy", c1, 120.0), ("sell", c2, 40.0)], 65) == (52000.0, "broker margin")
    assert [p["tradeType"] for p in calls[0]] == ["BUY", "SELL"] and calls[0][0]["qty"] == 65
    dd.india_margin = lambda pos: 10.0  # a pure buy is at least its premium
    assert dd.margin(legs_spec(), [("buy", c1, 120.0)], 65) == (7800.0, "broker margin")
    dd.india_margin = lambda pos: 1 / 0
    assert dd.margin(legs_spec(), [("buy", c1, 120.0)], 65)[0] == 7800.0
    assert dd.margin(legs_spec(), [("buy", c1, 120.0), ("sell", c2, 40.0)], 65)[0] is None
    amt, note = dd.margin(spec(), [("buy", {}, 90000.0)], 0.001)
    assert amt is None and "leverage" in note and "$90.00" in note


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("all passed")
