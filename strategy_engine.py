"""Runs "My Strategies" specs (custom_spec.py): backtest on recent candles, and PAPER trading live.

One engine thread inside the backend serves every user: candles are fetched once per symbol/timeframe
and shared, prices come from the backend's shared AngelOne session (India) and DeltaEx's public API
(crypto), so no broker login per user and no extra process.

Real money: only when BOTH the strategy's own "Live" switch is on AND the account's "With money" is on. The engine
never holds a broker session: a live entry/exit is a request to the account's own bot service (India
ai_order_service -> SmartApi/strategy_live.py, crypto webviewdataapi -> crypto/strategy_live_crypto.py), which
checks withmoney itself and answers paper / live / error. A trade's mode is fixed at entry ("mode" column): a
paper trade always exits on paper, a live one always at the broker. A live entry whose answer never came back
stays "pending" and is resolved by asking the service again, never guessed.

Pure logic (indicators, signals, levels, backtest) has no I/O and is tested by test_custom_strategy.py.
Storage: SmartApi/custom_strategy.db (strategies + trades, by username), shared by every backend copy.

India also trades NSE stocks (instrument "stock", cash intraday) and MCX futures ("commodity", nearest expiry): there the
chart IS the traded instrument (no index behind it), so every level is on its own price.

Prices: stoploss/target/trailing of type points/percent are on the TRADED instrument (option premium or
future); atr/candle stoplosses are on the chart (index / coin) price, and then the target and trailing are
measured there too ("basis"). Money P&L is always from the traded instrument.

Multi-leg options (spec "legs", India): one trade row; its price is the NET premium (bought minus sold legs, per unit),
inst +1, so P&L = net change x units like any trade. Each leg's contract / prices / units are in the "legs" column. A
"money" stoploss puts basis "pnl": stop / target / trailing are net P&L amounts. Every entry also records the money it
needed ("margin": broker margin via the shared AngelOne session, premium for a pure buy; crypto futures: a note).
"""
import datetime
import fcntl
import json
import os
import sqlite3
import threading
import time
import traceback
import uuid

import numpy as np
import pandas as pd
import requests

import custom_spec

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
TF_MIN = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "1h": 60}
ANGEL_TF = {"1m": "ONE_MINUTE", "3m": "THREE_MINUTE", "5m": "FIVE_MINUTE", "15m": "FIFTEEN_MINUTE", "1h": "ONE_HOUR"}
# India: (exch, Angel ltp name, token, option exchange, TradingView option prefix, strike step)
INDIA = {"NIFTY": ("NSE", "Nifty 50", "99926000", "NFO", 50),
         "BANKNIFTY": ("NSE", "Nifty Bank", "99926009", "NFO", 100),
         "SENSEX": ("BSE", "SENSEX", "99919000", "BFO", 100)}
CRYPTO_PERP = {"BTC": "BTCUSD", "ETH": "ETHUSD", "XAUT": "XAUTUSD"}
CRYPTO_CV = {"BTC": 0.001, "ETH": 0.01, "XAUT": 0.001}  # contract value (coins per contract), fallback
DELTA = "https://cdn.india.deltaex.org/v2"
# Backtest only: options have no usable price history here (past expiries are gone), so the premium is
# modelled from the index move. ponytail: delta-only model, no theta/IV — swap in real option candles if needed.
def strike_steps(label):
    """Strikes away from ATM: ITMn -> -n, OTMn -> +n (for that option's own type)."""
    return 0 if label == "ATM" else (-1 if label.startswith("ITM") else 1) * int(label[3:])


def strike_delta(label):  # ATM 0.5, each strike 0.1 further from it (ITM1 0.6, OTM3 0.2), kept in 0.05..0.9
    return min(0.9, max(0.05, 0.5 - 0.1 * strike_steps(label)))
PREMIUM_PCT = {"india": 0.004, "crypto": 0.005}  # ATM premium ≈ this × spot (rough weekly / daily level)
BACKTEST_DAYS = {"india": {"1m": 5, "3m": 10, "5m": 20, "15m": 40, "1h": 90},
                 "crypto": {"1m": 1, "3m": 4, "5m": 6, "15m": 20, "1h": 60}}  # DeltaEx: ≤ 2000 candles a call
# live running only needs warm-up + yesterday's levels: fetch less each candle (AngelOne rate limits)
LIVE_DAYS = {"india": {"1m": 3, "3m": 4, "5m": 5, "15m": 10, "1h": 30},
             "crypto": {"1m": 1, "3m": 2, "5m": 3, "15m": 6, "1h": 20}}
WARMUP = 60  # bars before the first trade (indicators settle)
LOOP_SECONDS = 5
RATE_LOG_AFTER = 30  # log a broker rate-limit error only once it has lasted this long (one-off blips retry in 5s)
OPTION_EXIT_BEFORE_EXPIRY = datetime.timedelta(minutes=30)  # crypto options
HEDGE_OTM_STEPS = 4  # live India option selling: hedge = same expiry/right, this many strikes further OTM
OPEN_LOG_EVERY = 60  # seconds between "OPEN ... P&L" log lines of an open trade (strategy Log box)
LIVE_STATUS_EVERY = 15  # seconds between broker checks of an open live trade (shared broker rate limit)
LIVE_EXIT_RETRY = 20  # seconds before retrying a live exit that didn't complete
PENDING_GIVE_UP = 300  # a live entry with no record at the broker after this long = not placed


# ---------------------------------------------------------------- indicators (pure)

def _ewm(s, p):
    return s.ewm(alpha=1 / p, adjust=False).mean()


def _atr(df, p):
    pc = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    return _ewm(tr, p)


def _rsi(close, p):
    d = close.diff()
    gain, loss = _ewm(d.clip(lower=0), p), _ewm(-d.clip(upper=0), p)
    return 100 - 100 / (1 + gain / loss)  # no losses -> gain/0 = inf -> 100


def _adx(df, p):
    up, dn = df.high.diff(), -df.low.diff()
    pdm = up.where((up > dn) & (up > 0), 0.0)
    ndm = dn.where((dn > up) & (dn > 0), 0.0)
    atr = _atr(df, p)
    pdi, ndi = 100 * _ewm(pdm, p) / atr, 100 * _ewm(ndm, p) / atr
    return _ewm(100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan), p)


def _supertrend(df, p, m):
    atr = _atr(df, p).to_numpy()
    hl2 = ((df.high + df.low) / 2).to_numpy()
    close = df.close.to_numpy()
    up, dn = hl2 - m * atr, hl2 + m * atr
    line = np.full(len(df), np.nan)
    trend = 1
    for i in range(1, len(df)):
        up[i] = max(up[i], up[i - 1]) if close[i - 1] > up[i - 1] else up[i]
        dn[i] = min(dn[i], dn[i - 1]) if close[i - 1] < dn[i - 1] else dn[i]
        if trend == 1 and close[i] < up[i]:
            trend = -1
        elif trend == -1 and close[i] > dn[i]:
            trend = 1
        line[i] = up[i] if trend == 1 else dn[i]
    return pd.Series(line, index=df.index)


def _pivots(s, k, fn):
    """Most recent confirmed swing point (k bars each side), known only k bars later."""
    win = getattr(s.rolling(2 * k + 1, center=True), fn)()
    return s.where(s == win).shift(k).ffill()


def _day(df):
    return df.index.tz_convert(IST).date


def series(df, o, market):
    """Values of one operand ({"ind", "period", "mult", "value"}) for every bar."""
    ind, p, m = o["ind"], o.get("period"), o.get("mult")
    c = df.close
    if ind == "value":
        return pd.Series(float(o["value"]), index=df.index)
    if ind in ("close", "open", "high", "low", "volume"):
        return df[ind]
    if ind.startswith("prev_") and not ind.startswith("prev_day"):
        return df[ind[5:]].shift(1)
    if ind == "ema":
        return c.ewm(span=p, adjust=False).mean()
    if ind == "sma":
        return c.rolling(p).mean()
    if ind == "rsi":
        return _rsi(c, p)
    if ind == "atr":
        return _atr(df, p)
    if ind == "adx":
        return _adx(df, p)
    if ind in ("macd", "macd_signal"):
        macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
        return macd if ind == "macd" else macd.ewm(span=9, adjust=False).mean()
    if ind == "supertrend":
        return _supertrend(df, p, m)
    if ind.startswith("bb_"):
        mid, sd = c.rolling(p).mean(), c.rolling(p).std(ddof=0)
        return {"bb_upper": mid + m * sd, "bb_middle": mid, "bb_lower": mid - m * sd}[ind]
    if ind == "volume_avg":
        return df.volume.rolling(p).mean()
    day = _day(df)
    if ind == "vwap":
        tp = (df.high + df.low + df.close) / 3
        return (tp * df.volume).groupby(day).cumsum() / df.volume.groupby(day).cumsum().replace(0, np.nan)
    if ind == "day_open":
        return df.open.groupby(day).transform("first")
    if ind.startswith("prev_day_"):
        col = ind[9:]
        daily = df[col].groupby(day).agg({"high": "max", "low": "min", "close": "last"}[col])
        return pd.Series(pd.Series(day).map(daily.shift(1)).to_numpy(), index=df.index)
    if ind in ("orb_high", "orb_low"):
        t = df.index.tz_convert(IST)
        start = (9 * 60 + 15) if market == "india" else 0
        mins = t.hour * 60 + t.minute - start
        inside = pd.Series(mins < p, index=df.index)
        col = df.high if ind == "orb_high" else df.low
        rng = col.where(inside).groupby(day).transform("max" if ind == "orb_high" else "min")
        return rng.where(~inside)  # known once the opening range is over
    if ind == "support":
        return _pivots(df.low, 3, "min")
    if ind == "resistance":
        return _pivots(df.high, 3, "max")
    raise ValueError(f"unknown indicator {ind}")


def signal(df, rules, market):
    """Boolean Series: rules true on that (closed) bar."""
    if not rules or not rules["conditions"]:
        return pd.Series(False, index=df.index)
    out = []
    for cond in rules["conditions"]:
        a, b = series(df, cond["left"], market), series(df, cond["right"], market)
        op = cond["op"]
        if op == "crosses_above":
            r = (a > b) & (a.shift(1) <= b.shift(1))
        elif op == "crosses_below":
            r = (a < b) & (a.shift(1) >= b.shift(1))
        else:
            r = {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
        out.append(r.fillna(False))
    res = out[0]
    for r in out[1:]:
        res = (res & r) if rules["mode"] == "all" else (res | r)
    return res


# ---------------------------------------------------------------- trade levels (pure)

PLAIN = ("stock", "commodity")  # India instruments whose chart is the traded instrument itself


def basis_of(spec):
    if spec.get("legs") and spec["stoploss"]["type"] == "money":
        return "pnl"  # multi-leg: stop / target / trailing on the whole position's net P&L (money)
    if spec["instrument"] in PLAIN:
        return "instrument"  # chart = instrument: atr/candle levels are on its own price too
    return "chart" if spec["stoploss"]["type"] in ("atr", "candle") or spec["instrument"] == "future" else "instrument"


def instrument_side(spec, side):
    """(+1 buy / -1 sell the instrument, option right or None)."""
    if spec["instrument"] in ("future", *PLAIN):
        return (1 if side == "long" else -1), None
    if spec.get("legs"):
        return 1, None  # multi-leg: the trade's price is the net premium (bought minus sold), P&L = its change
    buy = spec.get("option_action", "buy") == "buy"
    right = ("CE" if side == "long" else "PE") if buy else ("PE" if side == "long" else "CE")
    return (1 if buy else -1), right


def leg_right(leg, side):
    """CE/PE of a leg: "signal" = CE on a long signal, PE on a short one; "other" = the opposite."""
    sig = "CE" if side == "long" else "PE"
    return sig if leg["right"] == "signal" else ("PE" if sig == "CE" else "CE")


def net_px(legs, pxs):
    """Net premium per unit of a multi-leg position: bought legs minus sold legs, each weighted by its own units
    (equal units unless a fill was uneven), over the position's units (legs[i]["units"], base = max)."""
    base = max(l["units"] for l in legs) or 1
    return sum((1 if l["action"] == "buy" else -1) * px * l["units"] for l, px in zip(legs, pxs)) / base


def levels(spec, side, p0, bar, atr):
    """Stoploss / target on the basis price p0. bar = signal candle (for candle SL); atr = ATR(14) there.
    Basis "pnl" (multi-leg, money stop): p0 = 0 and every level is a net P&L amount."""
    basis = basis_of(spec)
    inst, _ = instrument_side(spec, side)
    sign = (1 if side == "long" else -1) if basis == "chart" else inst
    sl, tg = spec["stoploss"], spec["target"]
    if sl["type"] == "money":
        d = sl["value"]
    elif sl["type"] == "points":
        d = sl["value"]
    elif sl["type"] == "percent":
        d = p0 * sl["value"] / 100
    elif sl["type"] == "atr":
        d = sl["value"] * atr
    else:  # candle
        d = (p0 - (bar["low"] - sl["value"])) if sign > 0 else ((bar["high"] + sl["value"]) - p0)
    d = max(float(d), p0 * 0.0005)  # never a zero-width stop
    stop = p0 - sign * d
    target = None
    if tg["type"] == "money":
        target = p0 + sign * tg["value"]
    elif tg["type"] == "points":
        target = p0 + sign * tg["value"]
    elif tg["type"] == "percent":
        target = p0 * (1 + sign * tg["value"] / 100)
    elif tg["type"] == "rr":
        target = p0 + sign * tg["value"] * d
    return {"basis": basis, "sign": sign, "p0": p0, "sl": stop, "target": target}


def check_exit(pos, hi, lo):
    """(reason, basis price) when the stop or target is touched in [lo, hi]; stop wins a tie (conservative)."""
    s = pos["sign"]
    if (s > 0 and lo <= pos["sl"]) or (s < 0 and hi >= pos["sl"]):
        return ("trailing stop" if pos.get("trailed") else "stoploss"), pos["sl"]
    if pos["target"] is not None and ((s > 0 and hi >= pos["target"]) or (s < 0 and lo <= pos["target"])):
        return "target", pos["target"]
    return None


def trail(pos, px, trailing):
    """Move the stop when the trade is far enough in profit. Mutates pos."""
    if not trailing:
        return
    s = pos["sign"]
    if s * (px - pos["p0"]) >= trailing["activate_after"]:
        new = px - s * trailing["trail_by"]
        if s * (new - pos["sl"]) > 0:
            pos["sl"], pos["trailed"] = new, True


def money(spec, side, entry, exit_, units):
    inst, _ = instrument_side(spec, side)
    return (exit_ - entry) * units * inst


def squareoff_at(entry_ts, sq):
    """First square-off moment after entry (same day, or next day if entered after it); None = never."""
    if not sq:
        return None
    e = pd.Timestamp(entry_ts).tz_convert(IST) if pd.Timestamp(entry_ts).tzinfo else pd.Timestamp(entry_ts).tz_localize(IST)
    at = e.normalize() + pd.Timedelta(hours=int(sq[:2]), minutes=int(sq[3:]))
    return at if at > e else at + pd.Timedelta(days=1)


def _hhmm(ts):
    return ts.tz_convert(IST).strftime("%H:%M")


def _dow(ts):
    return custom_spec.DAYS[ts.tz_convert(IST).weekday()]


# ---------------------------------------------------------------- backtest (pure, given candles)

def backtest(spec, df, units):
    """Simulate the spec over df (closed candles, IST-aware index, open/high/low/close/volume).
    units = lots × lot size (India) or contracts × contract value (crypto)."""
    market, tf = spec["market"], TF_MIN[spec["timeframe"]]
    sig = {s: signal(df, spec[f"entry_{s}"], market) for s in ("long", "short")}
    atr = _atr(df, 14)
    option = spec["instrument"] == "option"
    legs = spec.get("legs")
    delta = strike_delta(spec["strike"]) if option and spec.get("strike") else 0.5
    trades, pos, day_stats = [], None, {}

    def opt_px(t, u):  # modelled premium (multi-leg: net of the legs, each with its own delta)
        if legs:
            return sum(l["sgn"] * max(0.05, l["prem0"] + l["cp"] * l["delta"] * (u - t["u0"])) for l in t["legs"])
        cp = 1 if t["right"] == "CE" else -1
        return max(0.05, t["prem0"] + cp * delta * (u - t["u0"]))

    def pnl_at(t, u):
        return (opt_px(t, u) - t["entry_px"]) * units

    def close(t, i, under, reason, basis_px=None):
        u = basis_px if (basis_px is not None and t["basis"] == "chart") else under
        if basis_px is not None and t["basis"] == "pnl":
            px = t["entry_px"] + basis_px / units  # exactly at the money stop / target
        elif option:
            px = basis_px if (basis_px is not None and t["basis"] == "instrument") else opt_px(t, u)
        else:  # future (chart basis) / stock / MCX (chart = instrument): exit at the stop/target level itself
            px = basis_px if basis_px is not None else under
        t.update(exit_time=df.index[i].isoformat(), exit_px=round(px, 2), exit_reason=reason,
                 pnl=round(money(spec, t["side"], t["entry_px"], px, units), 4))
        trades.append(t)
        day_stats[t["day"]]["pnl"] += t["pnl"]

    for i in range(WARMUP, len(df)):
        bar, ts = df.iloc[i], df.index[i]
        close_ts = ts + pd.Timedelta(minutes=tf)
        day = ts.tz_convert(IST).date().isoformat()
        st = day_stats.setdefault(day, {"trades": 0, "pnl": 0.0})
        if pos:
            if pos["day"] != day and market == "india":  # never carried overnight (square-off)
                close(pos, i - 1, df.close.iloc[i - 1], "square-off")
                pos = None
        if pos:
            if option and pos["basis"] in ("instrument", "pnl"):
                f = pnl_at if pos["basis"] == "pnl" else opt_px
                a, b = f(pos, bar.high), f(pos, bar.low)
                hi, lo = max(a, b), min(a, b)
            else:
                hi, lo = bar.high, bar.low
            hit = check_exit(pos, hi, lo)
            if hit:
                close(pos, i, bar.close, hit[0], hit[1])
                pos = None
            elif pos["sq_at"] is not None and close_ts >= pos["sq_at"]:
                close(pos, i, bar.close, "square-off")
                pos = None
            elif spec["exit_on_opposite"] and sig["short" if pos["side"] == "long" else "long"].iloc[i]:
                close(pos, i, bar.close, "opposite signal")
                pos = None
            else:
                ref = (pnl_at(pos, bar.close) if pos["basis"] == "pnl"
                       else opt_px(pos, bar.close) if option and pos["basis"] == "instrument" else bar.close)
                trail(pos, ref, spec.get("trailing"))
        if pos is None:
            hh = _hhmm(close_ts)
            ok = (spec["start_time"] <= hh <= spec["end_time"] and _dow(ts) in spec["days"]
                  and st["trades"] < spec["max_trades_per_day"]
                  and not (spec.get("max_loss_per_day") and st["pnl"] <= -spec["max_loss_per_day"]))
            side = next((s for s in ("long", "short") if spec[f"entry_{s}"] and sig[s].iloc[i]), None) if ok else None
            if side:
                _, right = instrument_side(spec, side)
                t = {"side": side, "right": right, "day": day, "entry_time": close_ts.isoformat(), "u0": bar.close,
                     "sq_at": squareoff_at(close_ts, spec.get("squareoff_time"))}
                prem = lambda dl: bar.close * PREMIUM_PCT[market] * (dl / 0.5) ** 2
                if legs:
                    t["legs"] = [{"sgn": 1 if l["action"] == "buy" else -1, "cp": 1 if leg_right(l, side) == "CE" else -1,
                                  "delta": strike_delta(l["strike"]), "prem0": prem(strike_delta(l["strike"]))} for l in legs]
                    entry = sum(l["sgn"] * l["prem0"] for l in t["legs"])
                elif option:
                    t["prem0"] = prem(delta)
                    entry = t["prem0"]
                else:
                    entry = bar.close
                b = basis_of(spec)
                p0 = 0.0 if b == "pnl" else entry if (option and b == "instrument") else bar.close
                t.update(entry_px=round(entry, 2), **levels(spec, side, p0, bar, atr.iloc[i]))
                pos = t
                st["trades"] += 1
    if pos:
        close(pos, len(df) - 1, df.close.iloc[-1], "end of test")
    pnl = [t["pnl"] for t in trades]
    equity = np.cumsum(pnl) if pnl else np.array([0.0])
    dd = float((np.maximum.accumulate(np.concatenate([[0], equity])) - np.concatenate([[0], equity])).max())
    wins = [p for p in pnl if p > 0]
    return {
        "from": df.index[min(WARMUP, len(df) - 1)].isoformat() if len(df) else None,
        "to": df.index[-1].isoformat() if len(df) else None,
        "bars": len(df), "trades": len(trades), "wins": len(wins), "losses": len(pnl) - len(wins),
        "win_rate": round(100 * len(wins) / len(pnl), 1) if pnl else 0,
        "pnl": round(sum(pnl), 2), "max_drawdown": round(dd, 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0,
        "avg_loss": round((sum(pnl) - sum(wins)) / (len(pnl) - len(wins)), 2) if len(pnl) > len(wins) else 0,
        "by_day": [{"day": d, "trades": v["trades"], "pnl": round(v["pnl"], 2)} for d, v in sorted(day_stats.items()) if v["trades"]],
        "list": [{k: t[k] for k in ("side", "right", "entry_time", "entry_px", "exit_time", "exit_px", "exit_reason", "pnl")} for t in trades[-200:]],
        "currency": "INR" if market == "india" else "USD",
        "estimated": option,
    }


# ---------------------------------------------------------------- market data (I/O)

def _frame(rows):
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("time"), utc=True)).tz_convert(IST)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.astype(float)


def chart_kind(spec):
    """Which candles a spec runs on: india index / stock / MCX, or the crypto coin (options and futures share it)."""
    return spec["instrument"] if spec["market"] == "india" and spec["instrument"] in PLAIN else ""


def session(spec):
    """India market hours for entries/candles (HH:MM, IST): NSE 09:15-15:30, MCX 09:00-23:30."""
    return ("09:00", "23:30") if spec.get("instrument") == "commodity" else ("09:15", "15:30")


def closed_only(df, tf, now=None):
    now = now or pd.Timestamp.now(tz=IST)
    return df[df.index + pd.Timedelta(minutes=TF_MIN[tf]) <= now]


class Data:
    """Candles + prices. india_ltp(exch, symbol, token) -> float is the backend's shared AngelOne LTP."""

    def __init__(self, india_ltp, india_candles, scrip_rows, india_margin=None):
        """india_margin(positions) -> broker's totalMarginRequired (AngelOne getMarginApi on the shared session)."""
        self.india_ltp, self.india_candles, self.scrip_rows, self.india_margin = india_ltp, india_candles, scrip_rows, india_margin
        self._ticks, self._lock = {}, threading.Lock()
        self._expiries = None

    def candles(self, market, symbol, tf, days, kind=""):
        to = datetime.datetime.now(IST)
        frm = to - datetime.timedelta(days=days)
        if market == "india":
            if kind:
                r = self.plain_row(kind, symbol)
                exch, token = r["exch_seg"], r["token"]
            else:
                exch, _, token, _, _ = INDIA[symbol]
            rows = self.india_candles(exch, token, ANGEL_TF[tf], frm.strftime("%Y-%m-%d %H:%M"), to.strftime("%Y-%m-%d %H:%M")) or []
            return _frame([[pd.Timestamp(r[0]), *r[1:6]] for r in rows])
        res = requests.get(f"{DELTA}/history/candles", params={"resolution": tf, "symbol": CRYPTO_PERP[symbol],
                           "start": int(frm.timestamp()), "end": int(to.timestamp())}, timeout=15).json()
        if not res.get("success"):
            raise RuntimeError(f"DeltaEx candles failed for {symbol}")
        return _frame([[pd.Timestamp(c["time"], unit="s", tz="UTC"), c["open"], c["high"], c["low"], c["close"], c.get("volume") or 0]
                       for c in res.get("result") or []])

    def delta_ticker(self, symbol):
        with self._lock:
            hit = self._ticks.get(symbol)
            if hit and time.time() - hit[0] < 3:
                return hit[1]
        r = requests.get(f"{DELTA}/tickers/{symbol}", timeout=10).json().get("result")
        if not r or r.get("mark_price") is None:
            raise RuntimeError(f"no DeltaEx price for {symbol}")
        with self._lock:
            self._ticks[symbol] = (time.time(), r)
        return r

    def chart_price(self, spec):
        if spec["market"] == "india" and chart_kind(spec):
            r = self.plain_row(chart_kind(spec), spec["symbol"])
            return round(float(self.india_ltp(r["exch_seg"], r["symbol"], r["token"])), 4)
        if spec["market"] == "india":
            exch, name, token, _, _ = INDIA[spec["symbol"]]
            return round(float(self.india_ltp(exch, name, token)), 4)
        return round(float(self.delta_ticker(CRYPTO_PERP[spec["symbol"]])["mark_price"]), 4)

    def contract_price(self, c):
        if c["market"] == "india":
            return round(float(self.india_ltp(c["exch"], c["tradingsymbol"], c["token"])), 4)
        return round(float(self.delta_ticker(c["symbol"])["mark_price"]), 4)

    def _plain(self):
        """Scrip-master rows for stocks (NSE "<NAME>-EQ") and MCX futures (FUTCOM of the supported names), built once."""
        if getattr(self, "_plain_rows", None) is None:
            stocks, mcx = {}, {}
            for r in self.scrip_rows():
                if r.get("exch_seg") == "NSE" and not r.get("instrumenttype") and str(r.get("symbol", "")).endswith("-EQ"):
                    stocks[r["symbol"][:-3]] = r
                elif r.get("exch_seg") == "MCX" and r.get("instrumenttype") == "FUTCOM" and r.get("name") in custom_spec.MCX:
                    mcx.setdefault(r["name"], []).append(r)
            self._plain_rows = (stocks, mcx)
        return self._plain_rows

    def plain_row(self, kind, symbol):
        """The stock's NSE row, or the MCX future that trades now (nearest expiry after today: never the expiry day)."""
        stocks, mcx = self._plain()
        if kind == "stock":
            r = stocks.get(symbol)
            if not r:
                raise RuntimeError(f"{symbol} is not an NSE stock in AngelOne's scrip master")
            return r
        today = datetime.datetime.now(IST).date()
        rows = [(datetime.datetime.strptime(r["expiry"], "%d%b%Y").date(), r) for r in mcx.get(symbol, [])]
        rows = [x for x in rows if x[0] > today]
        if not rows:
            raise RuntimeError(f"no MCX {symbol} future found in scrip master")
        return min(rows, key=lambda x: x[0])[1]

    def plain_contract(self, spec):
        """Contract dict for a stock / MCX future. units_per_qty = P&L per 1-rupee move per lot (or share);
        lot = broker order units per lot; per_unit = P&L per order unit; tick = price step (scrip tick_size is paise)."""
        kind = spec["instrument"]
        r = self.plain_row(kind, spec["symbol"])
        lot = 1 if kind == "stock" else int(r["lotsize"])
        per_unit = 1 if kind == "stock" else custom_spec.MCX[spec["symbol"]]
        name = spec["symbol"]
        return {"market": "india", "exch": r["exch_seg"], "tradingsymbol": r["symbol"], "token": r["token"], "label": r["symbol"],
                "units_per_qty": lot * per_unit, "lot": lot, "per_unit": per_unit, "tick": float(r.get("tick_size") or 5) / 100,
                "expiry": None, "chart": f"NSE:{name}" if kind == "stock" else f"MCX:{name}1!"}

    def _india_index(self):
        if self._expiries is None:
            idx = {}
            for r in self.scrip_rows():
                if r.get("instrumenttype") == "OPTIDX" and r.get("name") in INDIA and r.get("exch_seg") == INDIA[r["name"]][3]:
                    exp = datetime.datetime.strptime(r["expiry"], "%d%b%Y").date()
                    idx[(r["name"], exp, round(float(r["strike"]) / 100), r["symbol"][-2:])] = r
            self._expiries = idx
        return self._expiries

    def units_per_qty(self, spec):
        """Lot size (India, nearest expiry) or coins per contract (crypto) — for backtest P&L."""
        if spec["market"] == "crypto":
            return CRYPTO_CV[spec["symbol"]]
        if spec["instrument"] in PLAIN:
            return self.plain_contract(spec)["units_per_qty"]
        today = datetime.datetime.now(IST).date()
        rows = [(e, r) for (n, e, _, _), r in self._india_index().items() if n == spec["symbol"] and e >= today]
        if not rows:
            raise RuntimeError(f"no {spec['symbol']} options in scrip master")
        return int(min(rows, key=lambda x: x[0])[1]["lotsize"])

    def pick_contract(self, spec, side, spot, extra_otm=0, leg=None):
        """The contract a signal trades: future, or an option at the spec's strike and expiry (nearest, or the next
        one); extra_otm more strikes out of the money: the hedge leg of a live option sell; leg = one multi-leg leg."""
        _, right = instrument_side(spec, side)
        label = spec.get("strike")
        if leg:
            right, label = leg_right(leg, side), leg["strike"]
        nth = 1 if spec.get("expiry") == "next" else 0
        if spec["market"] == "india" and spec["instrument"] in PLAIN:
            return self.plain_contract(spec)
        if spec["instrument"] == "future":
            t = self.delta_ticker(CRYPTO_PERP[spec["symbol"]])
            return {"market": "crypto", "symbol": t["symbol"], "label": f"{t['symbol']} perpetual",
                    "units_per_qty": float(t.get("contract_value") or CRYPTO_CV[spec["symbol"]])}
        steps = strike_steps(label) + extra_otm
        away = steps if right == "CE" else -steps  # OTM call = higher strike, OTM put = lower
        if spec["market"] == "india":
            name = spec["symbol"]
            step = INDIA[name][4]
            today = datetime.datetime.now(IST).date()
            idx = self._india_index()
            exps = sorted({e for (n, e, _, _) in idx if n == name and e >= today})
            if len(exps) <= nth:
                raise RuntimeError(f"no {'next' if nth else ''} {name} option expiry found")
            exp = exps[nth]
            strike = round(spot / step) * step + away * step
            row = idx.get((name, exp, strike, right))
            if not row:
                raise RuntimeError(f"{name} {strike} {right} {exp} not in scrip master")
            return {"market": "india", "exch": row["exch_seg"], "tradingsymbol": row["symbol"], "token": row["token"],
                    "label": row["symbol"], "units_per_qty": int(row["lotsize"]), "expiry": None}
        kind = "call_options" if right == "CE" else "put_options"
        res = requests.get(f"{DELTA}/tickers", params={"contract_types": kind, "underlying_asset_symbols": spec["symbol"]}, timeout=15).json()
        now = datetime.datetime.now(IST)
        opts = []
        for t in res.get("result") or []:
            dd = t["symbol"].rsplit("-", 1)[-1]  # C-BTC-99000-271126 -> 27 Nov 2026, settles 17:30 IST
            exp = datetime.datetime(2000 + int(dd[4:]), int(dd[2:4]), int(dd[:2]), 17, 30, tzinfo=IST)
            if exp - now > datetime.timedelta(hours=2):
                opts.append((exp, float(t["strike_price"]), t))
        if not opts:
            raise RuntimeError(f"no {spec['symbol']} {right} option listed")
        exps = sorted({o[0] for o in opts})
        if len(exps) <= nth:
            raise RuntimeError(f"no next {spec['symbol']} option expiry listed")
        exp = exps[nth]
        strikes = sorted({o[1] for o in opts if o[0] == exp})
        atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
        k = strikes[max(0, min(len(strikes) - 1, atm_i + away))]
        t = next(o[2] for o in opts if o[0] == exp and o[1] == k)
        return {"market": "crypto", "symbol": t["symbol"], "label": t["symbol"], "expiry": exp.isoformat(),
                "units_per_qty": float(t.get("contract_value") or CRYPTO_CV[spec["symbol"]])}


    def margin(self, spec, legs, qty):
        """Money needed to enter: (amount or None, note). legs = [("buy"|"sell", contract, price)], qty = order units of
        each leg (India: lots x lot size; crypto: coins). India asks the broker (getMarginApi, hedge benefit included);
        a pure option buy is at least its premium. Crypto: option buy = premium; futures depend on the account's leverage."""
        cur = "₹" if spec["market"] == "india" else "$"
        debit = sum((1 if a == "buy" else -1) * px for a, _, px in legs) * qty
        sells = any(a == "sell" for a, _, _ in legs)
        if spec["market"] == "crypto":
            if spec["instrument"] == "future":
                return None, f"notional {cur}{legs[0][2] * qty:,.2f} ÷ your DeltaEx leverage"
            return (round(debit, 2), "premium") if not sells else (None, "set by DeltaEx")
        api = None
        if self.india_margin:
            try:
                api = float(self.india_margin([{"exchange": c["exch"], "token": str(c["token"]), "qty": int(qty), "price": 0,
                                                "productType": "INTRADAY", "tradeType": a.upper(), "orderType": "MARKET"}
                                               for a, c, _ in legs]))
            except Exception as e:
                print(f"strategy margin: broker margin call failed: {e}")
        option = spec["instrument"] == "option"
        if api is None:
            return (round(debit, 2), "premium (broker margin unavailable)") if option and not sells else (None, "broker margin unavailable")
        return round(max(api, debit if option else 0), 2), "broker margin"


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self, path):
        self.path = path
        with self.db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS strategies (id TEXT PRIMARY KEY, username TEXT NOT NULL, name TEXT, status TEXT,
                created TEXT, updated TEXT, spec TEXT);
            CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY AUTOINCREMENT, strategy_id TEXT, username TEXT,
                strategy_name TEXT, market TEXT, side TEXT, contract TEXT, qty INTEGER, units REAL,
                entry_time TEXT, entry_px REAL, basis TEXT, sign INTEGER, p0 REAL, sl REAL, target REAL, trailed INTEGER DEFAULT 0,
                last_px REAL, last_basis_px REAL, status TEXT, exit_time TEXT, exit_px REAL, exit_reason TEXT, pnl REAL,
                currency TEXT, inst INTEGER, squareoff_at TEXT);
            CREATE INDEX IF NOT EXISTS trades_by_strategy ON trades(strategy_id, status);
            """)
            cols = {r[1] for r in c.execute("PRAGMA table_info(trades)")}
            for col, typ in (("exit_req", "INTEGER DEFAULT 0"), ("mode", "TEXT DEFAULT 'paper'"), ("hedge", "TEXT"),
                             ("legs", "TEXT"), ("margin", "REAL"), ("margin_note", "TEXT")):
                if col not in cols:  # added after the first version
                    c.execute(f"ALTER TABLE trades ADD COLUMN {col} {typ}")
            if "live" not in {r[1] for r in c.execute("PRAGMA table_info(strategies)")}:
                c.execute("ALTER TABLE strategies ADD COLUMN live INTEGER DEFAULT 0")  # the strategy's own Live switch

    def db(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def strategies(self, username=None, status=None):
        q, a = "SELECT * FROM strategies WHERE 1=1", []
        if username:
            q, a = q + " AND username=?", a + [username]
        if status:
            q, a = q + " AND status=?", a + [status]
        with self.db() as c:
            rows = c.execute(q + " ORDER BY created", a).fetchall()
        return [{**dict(r), "spec": json.loads(r["spec"])} for r in rows]

    def get(self, username, sid):
        return next((s for s in self.strategies(username) if s["id"] == sid), None)

    def save(self, username, sid, spec, now):
        with self.db() as c:
            if sid:
                c.execute("UPDATE strategies SET spec=?, name=?, updated=? WHERE id=? AND username=?",
                          (json.dumps(spec), spec["name"], now, sid, username))
            else:
                sid = uuid.uuid4().hex[:12]
                c.execute("INSERT INTO strategies (id, username, name, status, created, updated, spec) VALUES (?,?,?,?,?,?,?)", (sid, username, spec["name"], "draft", now, now, json.dumps(spec)))
        return self.get(username, sid)

    def set_status(self, username, sid, status):
        with self.db() as c:
            c.execute("UPDATE strategies SET status=? WHERE id=? AND username=?", (status, sid, username))

    def set_live(self, username, sid, on):
        with self.db() as c:
            c.execute("UPDATE strategies SET live=? WHERE id=? AND username=?", (int(bool(on)), sid, username))

    def delete(self, username, sid):
        with self.db() as c:
            c.execute("DELETE FROM strategies WHERE id=? AND username=?", (sid, username))

    def open_trades(self, status="open"):
        with self.db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM trades WHERE status=?", (status,))]

    def trades(self, username, sid, limit=100):
        with self.db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM trades WHERE username=? AND strategy_id=? ORDER BY id DESC LIMIT ?",
                                               (username, sid, limit))]

    def user_trades(self, username, market=None, since=None, limit=200):
        q, a = "SELECT * FROM trades WHERE username=? AND status!='failed'", [username]
        if market:
            q, a = q + " AND market=?", a + [market]
        if since:
            q, a = q + " AND (status='open' OR entry_time>=?)", a + [since]
        with self.db() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", a + [limit])]

    def month_pnl(self, username, market, month):
        """{YYYY-MM-DD: {profit, orders, losses}} of closed trades by exit day in month 'YYYY-MM'."""
        q = ("SELECT substr(exit_time,1,10) d, SUM(pnl) p, COUNT(*) n, SUM(pnl<0) l FROM trades"
             " WHERE username=? AND status='closed' AND pnl IS NOT NULL AND exit_time LIKE ?")
        a = [username, f"{month}-%"]
        if market:
            q, a = q + " AND market=?", a + [market]
        with self.db() as c:
            return {r[0]: {"profit": round(r[1], 2), "orders": r[2], "losses": r[3]} for r in c.execute(q + " GROUP BY d", a)}

    def request_exit(self, username, tid):
        with self.db() as c:
            return c.execute("UPDATE trades SET exit_req=1 WHERE id=? AND username=? AND status='open'", (tid, username)).rowcount

    def today(self, sid):
        day = datetime.datetime.now(IST).strftime("%Y-%m-%d")
        with self.db() as c:
            r = c.execute("SELECT COUNT(*) n, COALESCE(SUM(pnl),0) pnl FROM trades WHERE strategy_id=? AND substr(entry_time,1,10)=? "
                          "AND status!='failed'",
                          (sid, day)).fetchone()
        return {"trades": r["n"], "pnl": round(r["pnl"], 2)}

    def insert_trade(self, t):
        with self.db() as c:
            keys = list(t)
            return c.execute(f"INSERT INTO trades ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", [t[k] for k in keys]).lastrowid

    def get_trade(self, tid):
        with self.db() as c:
            r = c.execute("SELECT * FROM trades WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else None

    def update_trade(self, tid, **kw):
        with self.db() as c:
            c.execute(f"UPDATE trades SET {', '.join(f'{k}=?' for k in kw)} WHERE id=?", [*kw.values(), tid])


# ---------------------------------------------------------------- real-money orders (via the account's own bot service)

class Live:
    """POST /api/strategy-live/<action> on the account's service. port_of(username, market) -> port or None."""

    def __init__(self, port_of, timeout=120):  # a hedged entry waits for two fills (~15s each, plus cancel)
        self.port_of, self.timeout = port_of, timeout

    def call(self, username, market, action, payload):
        port = self.port_of(username, market)
        if not port:
            raise RuntimeError(f"no {market} account service for {username}")
        r = requests.post(f"http://127.0.0.1:{port}/api/strategy-live/{action}", json=payload, timeout=self.timeout)
        try:
            return r.json()
        except ValueError:
            raise RuntimeError(f"{market} account service answered HTTP {r.status_code}")


def live_request(spec, side, c, hedge, units, px, lv, spot):
    """The service payload for a live entry (without tid)."""
    inst, _ = instrument_side(spec, side)
    if spec["market"] == "crypto":
        return {"symbol": c["symbol"], "kind": spec["instrument"], "side": "buy" if inst > 0 else "sell", "qty": spec["quantity"]}
    leg = lambda k: {"symbol": k["tradingsymbol"], "token": k["token"], "exch": k["exch"]}
    # broker stoploss in PREMIUM points. On the chart (index) basis the engine exits at the exact index level; the
    # broker order is only a backstop. ponytail: backstop = the index SL distance as premium points (~2x the
    # expected premium move at delta 0.5) — wide on purpose, the engine's own exit comes first.
    pts = abs(px - lv["sl"]) if lv["basis"] == "instrument" else abs(spot - lv["sl"])
    if spec["instrument"] in PLAIN:  # stock / MCX: plain buy or sell, order qty = lots x lotsize (shares for stocks)
        return {"kind": "buy" if inst > 0 else "sell", "segment": spec["instrument"], "main": leg(c), "ltp": px,
                "qty": int(spec["quantity"] * c["lot"]), "tick": c["tick"], "sl_points": round(abs(px - lv["sl"]), 2)}
    out = {"kind": "buy" if inst > 0 else "sell_hedged", "segment": "option", "main": leg(c), "qty": int(units), "ltp": px,
           "sl_points": round(pts, 2)}
    if hedge:
        out["hedge"] = leg(hedge)
    return out


# ---------------------------------------------------------------- live paper engine

class Engine:
    """One thread for every user's running strategies. Only one engine per machine (file lock), so a
    second backend copy (e.g. a test one) can never double-trade the same strategies."""

    def __init__(self, store, data, lock_path, log_dir=None, live=None):
        self.store, self.data, self.lock_path, self.log_dir, self.live = store, data, lock_path, log_dir, live
        self._live_checked, self._exit_wait = {}, {}  # trade id -> time of the last broker check / exit retry
        self._last_err = {}
        self._rate_since = {}  # strategy id -> first "exceeding access rate" of the current run of them
        self._open_logged = {}  # trade id -> time of the last OPEN status log line
        self._lag_warned = set()
        self.fetches = {}  # "market:symbol:tf" -> candle API calls since start (watch the shared rate limit)
        self.status = {}  # strategy id -> {"note", "error", "checked"}
        self.bars = {}  # (market, symbol, tf) -> (fetched_at, df)
        self.last_bar = {}  # strategy id -> last closed bar time already evaluated
        self.running = False
        self._lockf = None

    def start(self):
        self._lockf = open(self.lock_path, "w")
        try:
            fcntl.flock(self._lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("strategy engine: another backend already runs it — this copy stays idle")
            return False
        self.running = True
        threading.Thread(target=self._loop, name="strategy-engine", daemon=True).start()
        return True

    def note(self, sid, note=None, error=None):
        self.status[sid] = {"note": note, "error": error, "checked": datetime.datetime.now(IST).strftime("%H:%M:%S")}

    def log_path(self, username):
        return os.path.join(self.log_dir, f"{username}_custom_strategy.log") if self.log_dir else None

    def log(self, username, name, sid, msg):
        """One line in logs/<user>_custom_strategy.log, the same "[time] ..." format the bots write, so the
        Notifications tab (lines with "order"/"error") and Admin → Logs pick it up."""
        path = self.log_path(username)
        if not path:
            return
        try:
            if os.path.exists(path) and os.path.getsize(path) > 2_000_000:  # ponytail: keep the newest ~1MB
                with open(path, "rb") as f:
                    f.seek(-1_000_000, 2)
                    tail = f.read().split(b"\n", 1)[-1]
                with open(path, "wb") as f:
                    f.write(tail)
            with open(path, "a") as f:
                f.write(f"[{datetime.datetime.now(IST):%Y-%m-%d %H:%M:%S}] [{name} #{sid}] {msg}\n")
        except OSError:
            traceback.print_exc()

    def _err(self, s, msg):
        """Show + log an error, but log the same error only once (the loop retries every 5s)."""
        self.note(s["id"], error=msg)
        if "exceeding access rate" in msg:  # shared AngelOne account busy at a candle close: the next 5s tick retries
            first = self._rate_since.setdefault(s["id"], time.time())
            if time.time() - first < RATE_LOG_AFTER:
                return
            msg = f"AngelOne rate limit for {RATE_LOG_AFTER}s+ (shared account busy) - still retrying every {LOOP_SECONDS}s"
        if self._last_err.get(s["id"]) != msg:
            self._last_err[s["id"]] = msg
            self.log(s["username"], s["name"], s["id"], f"ERROR: {msg}")

    def _loop(self):
        while True:
            t0 = time.time()
            try:
                self.tick()
            except Exception:
                traceback.print_exc()
            time.sleep(max(1.0, LOOP_SECONDS - (time.time() - t0)))

    def _india_open(self, now, spec=None):
        a, b = session(spec or {})
        return now.weekday() < 5 and a <= now.strftime("%H:%M") <= b

    def _bars(self, spec):
        """Candles for this market/symbol/timeframe, shared by every strategy. Fetched a few seconds after a candle
        should have closed; if the broker hasn't published it yet, retry with backoff (4s → 8s → 16s → 30s) instead
        of hammering the shared AngelOne session."""
        key = (spec["market"], spec["symbol"], spec["timeframe"], chart_kind(spec))
        tf = TF_MIN[spec["timeframe"]]
        hit = self.bars.get(key)  # (fetched_at, df, wait seconds)
        now = pd.Timestamp.now(tz=IST)
        if hit:
            age, closed = time.time() - hit[0], closed_only(hit[1], spec["timeframe"])
            due = closed.index[-1] + pd.Timedelta(minutes=2 * tf, seconds=3) if len(closed) else None
            if age < hit[2] or (due is not None and now < due and age < 600):
                return hit[1]
        # drop the still-forming candle NOW: cached, it would later look "closed" while holding only its first seconds
        df = closed_only(self.data.candles(*key[:3], LIVE_DAYS[spec["market"]][spec["timeframe"]], key[3]), spec["timeframe"])
        self.fetches[":".join(filter(None, key))] = self.fetches.get(":".join(filter(None, key)), 0) + 1
        old_last = closed_only(hit[1], spec["timeframe"]).index[-1] if hit and len(closed_only(hit[1], spec["timeframe"])) else None
        new_closed = closed_only(df, spec["timeframe"])
        new_last = new_closed.index[-1] if len(new_closed) else None
        got_new = new_last is not None and (old_last is None or new_last > old_last)
        wait = 4 if got_new else min(30, (hit[2] if hit else 4) * 2)
        self.bars[key] = (time.time(), df, wait)
        return df

    def lag_minutes(self, df, tf):
        """How far the newest closed candle is behind where it should be (0 = on time)."""
        closed = closed_only(df, tf)
        if not len(closed):
            return None
        expected = pd.Timestamp.now(tz=IST).floor(f"{TF_MIN[tf]}min") - pd.Timedelta(minutes=TF_MIN[tf])
        return max(0, int((expected - closed.index[-1]).total_seconds() // 60))

    def tick(self):
        now = datetime.datetime.now(IST)
        running = {s["id"]: s for s in self.store.strategies(status="running")}
        for sid in list(self.last_bar):
            if sid not in running:
                self.last_bar.pop(sid)
        open_by = {}
        for t in self.store.open_trades("pending"):  # live entry sent, answer unknown: ask the broker side again
            open_by[t["strategy_id"]] = t
            try:
                self._resolve_pending(t, running.get(t["strategy_id"]))
            except Exception as e:
                self.log(t["username"], t["strategy_name"], t["strategy_id"], f"ERROR: live entry still unconfirmed ({e})")
        for t in self.store.open_trades():
            s = running.get(t["strategy_id"])
            if not s:
                self._close(t, None, "strategy stopped")
                continue
            open_by[t["strategy_id"]] = t
            try:
                if t.get("exit_req"):
                    self._close(t, None, "exited by user")
                    if self.store.get_trade(t["id"])["status"] == "closed":  # a live exit may still be retrying
                        open_by.pop(t["strategy_id"])
                else:
                    self._manage(s, t, now)
            except Exception as e:
                self._err(s, f"exit check failed: {e}")
        for sid, s in running.items():
            spec = s["spec"]
            if spec["market"] == "india" and not self._india_open(now, spec):
                self.note(sid, "market closed")
                continue
            try:
                self._entries(s, spec, now, open_by.get(sid))
                self._last_err.pop(sid, None)
                self._rate_since.pop(sid, None)
            except Exception as e:
                self._err(s, str(e)[:200])

    def _entries(self, s, spec, now, pos):
        say = lambda msg: (self.note(s["id"], msg), self.log(s["username"], s["name"], s["id"], msg))
        df = closed_only(self._bars(spec), spec["timeframe"])
        if len(df) < WARMUP:
            self._err(s, "not enough candles yet")
            return
        last = df.index[-1]
        lag = self.lag_minutes(df, spec["timeframe"])
        warn_from = "09:05" if spec["instrument"] == "commodity" else "09:20"  # options/stocks: unchanged 09:20
        if spec["market"] == "crypto" or warn_from <= now.strftime("%H:%M") <= session(spec)[1]:
            if not lag or lag < 2 * TF_MIN[spec["timeframe"]]:
                self._lag_warned.discard(s["id"])
            elif s["id"] not in self._lag_warned:
                self._lag_warned.add(s["id"])
                self.log(s["username"], s["name"], s["id"], f"WARNING: broker candles are {lag} min behind (newest closed {last.strftime('%H:%M')})")
        if self.last_bar.get(s["id"]) is None:  # just started: wait for the NEXT candle, never act on an old one
            self.last_bar[s["id"]] = last
            say("started — waiting for the next candle")
            return
        if last <= self.last_bar[s["id"]]:
            return
        self.last_bar[s["id"]] = last
        sig = {side: bool(signal(df, spec[f"entry_{side}"], spec["market"]).iloc[-1]) for side in ("long", "short")}
        if pos and pos["status"] == "pending":
            self.note(s["id"], "💰 LIVE entry sent - waiting for the broker's answer")
            return
        if pos:
            if spec["exit_on_opposite"] and sig["short" if pos["side"] == "long" else "long"]:
                self._close(pos, None, "opposite signal")
                return
            else:
                self.note(s["id"], f"in trade · {pos['contract']}")
            return
        hh = _hhmm(last + pd.Timedelta(minutes=TF_MIN[spec["timeframe"]]))
        today = self.store.today(s["id"])
        if not (spec["start_time"] <= hh <= spec["end_time"] and custom_spec.DAYS[now.weekday()] in spec["days"]):
            say("outside entry hours")
            return
        if today["trades"] >= spec["max_trades_per_day"]:
            say(f"max {spec['max_trades_per_day']} trades today reached")
            return
        if spec.get("max_loss_per_day") and today["pnl"] <= -spec["max_loss_per_day"]:
            say("daily loss limit reached")
            return
        side = next((x for x in ("long", "short") if spec[f"entry_{x}"] and sig[x]), None)
        if not side:
            say(f"no signal on the {last.strftime('%H:%M')} candle")
            return
        spot = self.data.chart_price(spec)
        sq = squareoff_at(pd.Timestamp(now), spec.get("squareoff_time"))
        want_live = bool(s.get("live")) and self.live is not None
        base = {"squareoff_at": sq.isoformat() if sq is not None else None, "strategy_id": s["id"], "username": s["username"],
                "strategy_name": s["name"], "market": spec["market"], "side": side, "qty": spec["quantity"],
                "entry_time": now.strftime("%Y-%m-%d %H:%M:%S"), "status": "pending" if want_live else "open",
                "mode": "live" if want_live else "paper", "currency": "INR" if spec["market"] == "india" else "USD"}
        atr = float(_atr(df, 14).iloc[-1])
        if spec.get("legs"):
            t, req = self._legs_entry(spec, side, spot, df.iloc[-1], atr)
        else:
            c = self.data.pick_contract(spec, side, spot)
            px = self.data.contract_price(c)
            p0 = px if basis_of(spec) == "instrument" else spot
            lv = levels(spec, side, p0, df.iloc[-1], atr)
            units = spec["quantity"] * c["units_per_qty"]
            inst = instrument_side(spec, side)[0]
            hedge = None
            if want_live:
                if spec["market"] == "crypto" and spec["instrument"] == "option" and inst < 0:
                    return self._err(s, "LIVE: crypto option selling isn't supported with real money - turn the Live switch off")
                if spec["market"] == "india" and spec["instrument"] == "option" and inst < 0:
                    hedge = self.data.pick_contract(spec, side, spot, extra_otm=HEDGE_OTM_STEPS)
            mlegs = [("buy" if inst > 0 else "sell", c, px)]
            if hedge:
                mlegs.insert(0, ("buy", hedge, self._price_or(hedge, 0.0)))
            margin, mnote = self._margin(spec, mlegs, spec["quantity"] * c["lot"] if "lot" in c else units)
            t = {"inst": inst, "contract": json.dumps(c), "units": units, "entry_px": px, "basis": lv["basis"], "sign": lv["sign"],
                 "p0": p0, "sl": lv["sl"], "target": lv["target"], "last_px": px, "last_basis_px": p0,
                 "hedge": json.dumps({"contract": hedge}) if hedge else None, "margin": margin, "margin_note": mnote}
            req = live_request(spec, side, c, hedge, units, px, lv, spot) if want_live else None
        t = {**base, **t}
        tid = self.store.insert_trade(t)
        why = f"{side} signal on the {last.strftime('%H:%M')} candle"
        if not want_live:
            return self._entry_msg(s, t, "PAPER", why)
        c, inst = json.loads(t["contract"]), t["inst"]
        say(f"LIVE order sending {'LEGS' if t.get('legs') else 'BUY' if inst > 0 else 'SELL'} {c['label']} to the broker · {why}")
        try:
            res = self.live.call(s["username"], spec["market"], "enter", {**req, "tid": tid})
        except Exception as e:  # timeout / service down: maybe placed, maybe not — never guess
            return self._err(s, f"LIVE entry answer not received ({e}) - checking with the broker")
        self._apply_entry(s, {**t, "id": tid}, res, why)

    def _price_or(self, c, default):
        try:
            return self.data.contract_price(c)
        except Exception:
            return default

    def _margin(self, spec, legs, qty):
        """(amount, note) for the trades table; never blocks an entry."""
        try:
            return self.data.margin(spec, legs, qty)
        except Exception as e:
            return None, f"margin unavailable ({str(e)[:80]})"

    def _legs_entry(self, spec, side, spot, bar, atr):
        """Multi-leg trade row + the live request. Its price is the NET premium (bought minus sold), inst +1."""
        legs = []
        for l in spec["legs"]:
            c = self.data.pick_contract(spec, side, spot, leg=l)
            px = self.data.contract_price(c)
            legs.append({**l, "contract": c, "entry_px": px, "last_px": px, "units": spec["quantity"] * c["units_per_qty"]})
        units = max(l["units"] for l in legs)
        net = round(net_px(legs, [l["entry_px"] for l in legs]), 4)
        p0 = 0.0 if basis_of(spec) == "pnl" else spot
        lv = levels(spec, side, p0, bar, atr)
        margin, mnote = self._margin(spec, [(l["action"], l["contract"], l["entry_px"]) for l in legs], units)
        first = next(l["contract"] for l in legs if l["action"] == "buy")  # View chart opens a bought leg
        label = " ".join(f"{'+' if l['action'] == 'buy' else '−'}{l['contract']['label']}" for l in legs)
        t = {"inst": 1, "contract": json.dumps({**first, "label": label}), "units": units, "entry_px": net, "basis": lv["basis"],
             "sign": lv["sign"], "p0": p0, "sl": lv["sl"], "target": lv["target"], "last_px": net, "last_basis_px": p0,
             "legs": json.dumps(legs), "margin": margin, "margin_note": mnote}
        req = {"kind": "legs", "segment": "option", "qty": int(units), "ltp": max(net, 0),
               "legs": [{"symbol": l["contract"]["tradingsymbol"], "token": l["contract"]["token"], "exch": l["contract"]["exch"],
                         "action": l["action"]} for l in legs]}
        return t, req

    @staticmethod
    def _lp(t, **kw):
        """Payload for status / exit of a live trade (multi-leg trades say so)."""
        return {"tid": t["id"], **({"legs": True} if t.get("legs") else {}), **kw}

    def _entry_msg(self, s, t, mode, why):
        c = json.loads(t["contract"])
        what = f"{len(json.loads(t['legs']))}-LEG" if t.get("legs") else "BUY" if t["inst"] > 0 else "SELL"
        size = f"{t['qty']} {'lot' if t['market'] == 'india' else 'contract'}(s) = {t['units']:g}"
        cur = "₹" if t["market"] == "india" else "$"
        lvl = (lambda v: f"{cur}{v:+.0f}") if t["basis"] == "pnl" else (lambda v: f"{v:.2f}")
        m = t.get("margin")
        msg = (f"{mode} order ENTRY {what} {c['label']} {size} @ {t['entry_px']:g}{' net' if t.get('legs') else ''} · SL {lvl(t['sl'])} · target "
               + (lvl(t["target"]) if t["target"] is not None else "none")
               + f" ({'net P&L' if t['basis'] == 'pnl' else t['basis'] + ' price'})"
               + (f" · margin {cur}{m:,.0f}" if m else f" · margin {t['margin_note']}" if t.get("margin_note") else "") + f" · {why}")
        self.note(s["id"], msg)
        self.log(s["username"], s["name"], s["id"], msg)

    def _apply_entry(self, s, t, res, why):
        """The service's answer to a live entry: paper (With money off), live (filled), or error (not placed)."""
        mode = res.get("mode")
        if mode == "paper":
            self.store.update_trade(t["id"], status="open", mode="paper")
            return self._entry_msg(s, {**t, "mode": "paper"}, "PAPER", why + " · Live switch is on but the account's With money is off")
        if mode != "live":
            self.store.update_trade(t["id"], status="failed", exit_reason=str(res.get("message"))[:300])
            return self._err(s, f"LIVE entry not placed: {res.get('message')}")
        spec = s["spec"]
        if t.get("legs"):
            return self._apply_legs_entry(s, t, res, why)
        c = json.loads(t["contract"])
        avg = float(res.get("avg") or 0) or t["entry_px"]
        filled = float(res.get("filled") or 0)
        # India: the broker fills order units (option/stock qty = P&L units; MCX x per_unit); crypto: contracts
        units = filled * c.get("per_unit", 1) if t["market"] == "india" else filled * c["units_per_qty"]
        upd = {"status": "open", "entry_px": avg, "last_px": avg, "units": units}
        if t["basis"] == "instrument" and "stoploss" in spec:  # levels from the real fill, not the LTP the signal saw
            lv = levels(spec, t["side"], avg, None, 0)
            upd.update(p0=avg, sl=lv["sl"], target=lv["target"], last_basis_px=avg)
        if t.get("hedge") and res.get("hedge_avg"):
            h = json.loads(t["hedge"])
            h.update(entry_px=float(res["hedge_avg"]), units=float(res.get("hedge_filled") or units))
            upd["hedge"] = json.dumps(h)
        if res.get("margin"):
            upd.update(margin=float(res["margin"]), margin_note="broker margin")
        self.store.update_trade(t["id"], **upd)
        self._entry_msg(s, {**t, **upd}, "💰 LIVE", why)

    def _apply_legs_entry(self, s, t, res, why):
        """Live multi-leg fill: each leg's own filled qty and average price (a sell leg may be under-filled)."""
        legs = json.loads(t["legs"])
        for f in res.get("legs") or []:
            l = legs[int(f["i"])]
            l["units"] = float(f.get("filled") or 0)
            l["entry_px"] = l["last_px"] = float(f.get("avg") or 0) or l["entry_px"]
        units = max(l["units"] for l in legs)
        if units <= 0:
            self.store.update_trade(t["id"], status="failed", exit_reason="live legs reported with no fill")
            return self._err(s, "LIVE entry: no leg filled")
        net = round(net_px(legs, [l["entry_px"] for l in legs]), 4)
        upd = {"status": "open", "entry_px": net, "last_px": net, "units": units, "legs": json.dumps(legs)}
        if res.get("margin"):
            upd.update(margin=float(res["margin"]), margin_note="broker margin")
        self.store.update_trade(t["id"], **upd)
        self._entry_msg(s, {**t, **upd}, "💰 LIVE", why)

    def _resolve_pending(self, t, s):
        st = self.live.call(t["username"], t["market"], "status", self._lp(t))
        if st.get("open"):
            if s is None:  # strategy stopped meanwhile: record it open (signal's levels), the open-trade loop exits it
                s = {"id": t["strategy_id"], "username": t["username"], "name": t["strategy_name"], "spec": {"market": t["market"]}}
            return self._apply_entry(s, t, {"mode": "live", "avg": st.get("avg"), "filled": st.get("filled"),
                                            "hedge_avg": st.get("hedge_avg"), "legs": st.get("legs")}, "entry confirmed after a lost answer")
        age = (datetime.datetime.now(IST) - datetime.datetime.strptime(t["entry_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)).total_seconds()
        if st.get("missing") and age > PENDING_GIVE_UP:
            self.store.update_trade(t["id"], status="failed", exit_reason="live entry never reached the broker")
            self.log(t["username"], t["strategy_name"], t["strategy_id"], "LIVE entry was not placed at the broker (no record after 5 min)")
        elif not st.get("missing"):  # recorded but already closed at the broker
            self.store.update_trade(t["id"], status="open", entry_px=float(st.get("avg") or t["entry_px"]))
            self._close(self.store.get_trade(t["id"]), st.get("price"), st.get("message") or "closed at broker")

    def _manage(self, s, t, now):
        spec = s["spec"]
        c = json.loads(t["contract"])
        legs = json.loads(t["legs"]) if t.get("legs") else None
        if legs:
            for l in legs:
                l["last_px"] = self.data.contract_price(l["contract"])
            px = net_px(legs, [l["last_px"] for l in legs])
            bpx = (px - t["entry_px"]) * t["units"] if t["basis"] == "pnl" else self.data.chart_price(spec)
        else:
            px = self.data.contract_price(c)
            bpx = px if t["basis"] == "instrument" else self.data.chart_price(spec)
        pos = {"sign": t["sign"], "p0": t["p0"], "sl": t["sl"], "target": t["target"], "trailed": t["trailed"]}
        hit = check_exit(pos, bpx, bpx)
        if hit:
            return self._close(t, px, hit[0])
        if t["squareoff_at"] and pd.Timestamp(now) >= pd.Timestamp(t["squareoff_at"]):
            return self._close(t, px, "square-off")
        if c.get("expiry") and now >= datetime.datetime.fromisoformat(c["expiry"]) - OPTION_EXIT_BEFORE_EXPIRY:
            return self._close(t, px, "option expiry")
        if t.get("mode") == "live" and time.time() - self._live_checked.get(t["id"], 0) >= LIVE_STATUS_EVERY:
            self._live_checked[t["id"]] = time.time()
            st = self.live.call(t["username"], t["market"], "status", self._lp(t))
            if st.get("ok") and not st.get("open"):  # broker stoploss filled, or closed in the broker app
                return self._record_close(t, st.get("price") or px, st.get("message") or "closed at broker", st.get("hedge_price"),
                                          st.get("legs"))
        old_sl = pos["sl"]
        trail(pos, bpx, spec.get("trailing"))
        self.store.update_trade(t["id"], last_px=px, last_basis_px=bpx, sl=pos["sl"], trailed=int(bool(pos.get("trailed"))),
                                **({"legs": json.dumps(legs)} if legs else {}))
        if t.get("mode") == "live" and t["market"] == "india" and t["basis"] == "instrument" and pos["sl"] != old_sl:
            self.live.call(t["username"], t["market"], "sync-sl", {"tid": t["id"], "sl_points": round(abs(t["entry_px"] - pos["sl"]), 2)})
        live = (px - t["entry_px"]) * t["units"] * t["inst"]
        self.note(s["id"], f"in trade{' 💰 LIVE' if t.get('mode') == 'live' else ''} · {c['label']} · P&L {live:+.2f}")
        lvl = lambda v: "—" if v is None else f"{v:+.0f} net P&L" if t["basis"] == "pnl" else f"{v:g}"
        if pos["sl"] != old_sl:
            self.log(t["username"], t["strategy_name"], t["strategy_id"], f"TRAIL SL moved {lvl(old_sl)} -> {lvl(pos['sl'])}")
        if time.time() - self._open_logged.get(t["id"], 0) >= OPEN_LOG_EVERY:
            self._open_logged[t["id"]] = time.time()
            self.log(t["username"], t["strategy_name"], t["strategy_id"],
                     f"OPEN {c['label']} @ {px:g}{' net' if legs else ''} (entry {t['entry_px']:g}) · P&L {live:+.2f} {t['currency']}"
                     f" · SL {lvl(pos['sl'])} · target {lvl(pos['target'])}")

    def _close(self, t, px, reason):
        leg_px = None
        if t.get("legs"):
            try:
                leg_px = [{"i": i, "price": self.data.contract_price(l["contract"])} for i, l in enumerate(json.loads(t["legs"]))]
                px = None
            except Exception:
                leg_px = None  # a leg's price unavailable: each leg closes at its last known price
        elif px is None:
            try:
                px = self.data.contract_price(json.loads(t["contract"]))
            except Exception:
                px = t["last_px"]  # price unavailable: close at the last known price
        if t.get("mode") != "live":
            return self._record_close(t, px, reason, leg_px=leg_px)
        if time.time() < self._exit_wait.get(t["id"], 0):
            return
        try:
            r = self.live.call(t["username"], t["market"], "exit", self._lp(t, reason=reason))
        except Exception as e:
            r = {"ok": False, "message": str(e)}
        if not r.get("ok"):  # still open at the broker: keep the trade open and retry (exit_req survives restarts)
            self._exit_wait[t["id"]] = time.time() + LIVE_EXIT_RETRY
            self.store.update_trade(t["id"], exit_req=1)
            msg = f"ERROR: LIVE exit ({reason}) not complete: {r.get('message')} - retrying in {LIVE_EXIT_RETRY}s"
            self.note(t["strategy_id"], error=msg)
            return self.log(t["username"], t["strategy_name"], t["strategy_id"], msg)
        if t.get("legs"):  # each leg's broker fill price where known, else its LTP / last price
            return self._record_close(t, None, reason, leg_px=[x for x in (r.get("legs") or []) if x.get("price")] or leg_px)
        self._record_close(t, r.get("price") or px, reason if r.get("price") else f"{reason} ({r.get('message')})", r.get("hedge_price"))

    def _record_close(self, t, px, reason, hedge_px=None, leg_px=None):
        upd = {}
        if t.get("legs"):
            legs = json.loads(t["legs"])
            for x in leg_px or []:
                if x.get("price") is not None:
                    legs[int(x["i"])]["exit_px"] = float(x["price"])
            for l in legs:
                l.setdefault("exit_px", l["last_px"])
            px = round(net_px(legs, [l["exit_px"] for l in legs]), 4)
            upd["legs"] = json.dumps(legs)
        elif px is None:
            px = t["last_px"]
        pnl = (px - t["entry_px"]) * t["units"] * t["inst"]
        note = ""
        if t.get("hedge"):
            h = json.loads(t["hedge"])
            if h.get("entry_px") is not None and hedge_px:
                pnl += (float(hedge_px) - h["entry_px"]) * h["units"]  # the hedge is a long option
                note = f" (incl. hedge {h['contract']['label']} {h['entry_px']:g}→{float(hedge_px):g})"
            else:
                note = " (hedge P&L not included - its sale isn't confirmed yet)"
        self.store.update_trade(t["id"], status="closed", exit_px=px, exit_reason=reason, pnl=round(pnl, 4),
                                exit_time=datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), last_px=px, **upd)
        self._live_checked.pop(t["id"], None)
        self._exit_wait.pop(t["id"], None)
        self._open_logged.pop(t["id"], None)
        mode = "💰 LIVE" if t.get("mode") == "live" else "PAPER"
        msg = f"{mode} order EXIT {json.loads(t['contract'])['label']} @ {px:g} · {reason} · P&L {pnl:+.2f} {t['currency']}{note}"
        self.note(t["strategy_id"], msg)
        self.log(t["username"], t["strategy_name"], t["strategy_id"], msg)
