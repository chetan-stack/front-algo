"""Offline checks for My Strategies (custom_spec + strategy_engine): no network, temp DB.
Run: .venv/bin/python test_custom_strategy.py"""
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

    def pick_contract(self, spec, side, spot):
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("all passed")
