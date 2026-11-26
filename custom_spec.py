"""Custom strategy spec: the ONLY thing the AI builder produces, and the only thing the
custom-strategy engine runs. The AI never writes code; it fills this JSON format, and
validate() (plain code, no AI) decides whether it is complete and safe.

Stdlib only: imported by strategy_builder.py (API) and strategy_engine.py (backtest + paper run).
Self-check: python custom_spec.py
"""
import re

SYMBOLS = {
    "india": {"NIFTY": ("option",), "BANKNIFTY": ("option",), "SENSEX": ("option",)},
    "crypto": {"BTC": ("option", "future"), "ETH": ("option", "future"), "XAUT": ("future",)},  # XAUT = gold
}
TIMEFRAMES = ("1m", "3m", "5m", "15m", "1h")
STRIKES = ("ATM", "ITM1", "OTM1", "OTM2", "OTM3")
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
OPS = (">", "<", ">=", "<=", "crosses_above", "crosses_below")
# indicator -> needs a period
INDICATORS = {
    "close": False, "open": False, "high": False, "low": False, "volume": False,
    "prev_high": False, "prev_low": False, "prev_close": False,
    "day_open": False, "prev_day_high": False, "prev_day_low": False, "prev_day_close": False,
    "vwap": False, "support": False, "resistance": False,
    "ema": True, "sma": True, "rsi": True, "adx": True, "atr": True, "volume_avg": True,
    "macd": False, "macd_signal": False,  # fixed 12/26/9
    "supertrend": True,  # period, mult (default 3)
    "bb_upper": True, "bb_middle": True, "bb_lower": True,  # period, mult = std devs (default 2)
    "orb_high": True, "orb_low": True,  # period = opening-range minutes
    "value": False,  # a plain number in "value"
}
SL_TYPES = ("points", "percent", "atr", "candle")  # candle = beyond the signal candle's low/high, value = buffer points
TARGET_TYPES = ("points", "percent", "rr", "none")  # rr = multiple of the stoploss distance
NO_VOLUME_INDIA = ("volume", "volume_avg", "vwap")  # index candles carry no volume
INDIA_OPEN, INDIA_LAST_ENTRY, INDIA_SQUAREOFF = "09:15", "15:00", "15:10"
MAX_QTY = 50  # lots / contracts per order
DEFAULTS = {"days": list(DAYS[:5]), "max_trades_per_day": 3, "max_loss_per_day": None, "exit_on_opposite": False,
            "trailing": None, "strike": None, "option_action": "buy"}

_num = {"type": ["number", "null"]}
_operand = {"type": "object", "required": ["ind"], "properties": {
    "ind": {"enum": list(INDICATORS)}, "period": _num, "mult": _num, "value": _num}}
_rules = {"type": ["object", "null"], "required": ["mode", "conditions"], "properties": {
    "mode": {"enum": ["all", "any"]},
    "conditions": {"type": "array", "items": {"type": "object", "required": ["left", "op", "right"], "properties": {
        "left": _operand, "op": {"enum": list(OPS)}, "right": _operand}}}}}
# JSON schema handed to Claude (--json-schema). Loose on purpose: validate() is the real check.
SPEC_SCHEMA = {"type": "object", "properties": {
    "name": {"type": "string"},
    "market": {"enum": ["india", "crypto"]},
    "symbol": {"enum": sorted({s for m in SYMBOLS.values() for s in m})},
    "instrument": {"enum": ["option", "future"]},
    "option_action": {"enum": ["buy", "sell"]},
    "strike": {"enum": [*STRIKES, None]},
    "direction": {"enum": ["long", "short", "both"]},
    "timeframe": {"enum": list(TIMEFRAMES)},
    "entry_long": _rules, "entry_short": _rules,
    "quantity": {"type": "integer"},
    "stoploss": {"type": "object", "required": ["type", "value"], "properties": {"type": {"enum": list(SL_TYPES)}, "value": _num}},
    "target": {"type": "object", "required": ["type", "value"], "properties": {"type": {"enum": list(TARGET_TYPES)}, "value": _num}},
    "trailing": {"type": ["object", "null"], "properties": {"activate_after": _num, "trail_by": _num}},
    "exit_on_opposite": {"type": "boolean"},
    "start_time": {"type": "string"}, "end_time": {"type": "string"}, "squareoff_time": {"type": ["string", "null"]},
    "days": {"type": "array", "items": {"enum": list(DAYS)}},
    "max_trades_per_day": {"type": "integer"}, "max_loss_per_day": _num,
}}

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _pos(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def _operand_ok(o, where, errors):
    if not isinstance(o, dict) or o.get("ind") not in INDICATORS:
        errors.append(f"{where}: unknown indicator {o.get('ind') if isinstance(o, dict) else o!r}")
        return None
    ind = o["ind"]
    out = {"ind": ind}
    if ind == "value":
        if not isinstance(o.get("value"), (int, float)) or isinstance(o.get("value"), bool):
            errors.append(f"{where}: a plain number needs a value")
            return None
        out["value"] = o["value"]
    if INDICATORS[ind]:
        p = o.get("period")
        if not (isinstance(p, (int, float)) and float(p).is_integer() and 1 <= p <= 500):
            errors.append(f"{where}: {ind} needs a period between 1 and 500")
            return None
        out["period"] = int(p)
    if ind in ("supertrend", "bb_upper", "bb_middle", "bb_lower"):
        m = o.get("mult")
        out["mult"] = m if _pos(m) and m <= 10 else (3 if ind == "supertrend" else 2)
    return out


def _uses(rules):
    return {o["ind"] for c in (rules or {}).get("conditions", []) for o in (c["left"], c["right"])}


def _rules_ok(rules, side, errors):
    if not isinstance(rules, dict) or rules.get("mode") not in ("all", "any"):
        errors.append(f"{side} entry rules are missing")
        return None
    conds = rules.get("conditions")
    if not isinstance(conds, list) or not 1 <= len(conds) <= 10:
        errors.append(f"{side} entry needs 1 to 10 conditions")
        return None
    out = []
    for i, c in enumerate(conds, 1):
        where = f"{side} condition {i}"
        if not isinstance(c, dict) or c.get("op") not in OPS:
            errors.append(f"{where}: unknown comparison {c.get('op') if isinstance(c, dict) else c!r}")
            continue
        left, right = _operand_ok(c.get("left"), where, errors), _operand_ok(c.get("right"), where, errors)
        if left and right:
            if left["ind"] == "value" and right["ind"] == "value":
                errors.append(f"{where}: compares two plain numbers")
                continue
            out.append({"left": left, "op": c["op"], "right": right})
    return {"mode": rules["mode"], "conditions": out}


def validate(spec):
    """(clean_spec, errors). clean_spec has only known fields, defaults filled; use it only when errors == []."""
    if not isinstance(spec, dict):
        return None, ["strategy is empty"]
    e = []
    s = {**DEFAULTS, **{k: v for k, v in spec.items() if k in SPEC_SCHEMA["properties"] and v is not None}}
    clean = {"name": str(s.get("name") or "").strip()[:60] or "My strategy"}

    market, symbol, inst = s.get("market"), s.get("symbol"), s.get("instrument")
    if market not in SYMBOLS:
        e.append("market must be india or crypto")
    elif symbol not in SYMBOLS[market]:
        e.append(f"{symbol!r} is not supported for {market} (supported: {', '.join(SYMBOLS[market])})")
    elif inst not in SYMBOLS[market][symbol]:
        e.append(f"{symbol} trades only as: {', '.join(SYMBOLS[market][symbol])}")
    clean.update(market=market, symbol=symbol, instrument=inst)

    if inst == "option":
        if s.get("strike") not in STRIKES:
            e.append(f"option strike must be one of {', '.join(STRIKES)}")
        if s.get("option_action") not in ("buy", "sell"):
            e.append("option_action must be buy or sell")
        clean.update(strike=s.get("strike"), option_action=s.get("option_action"))

    direction = s.get("direction")
    if direction not in ("long", "short", "both"):
        e.append("direction must be long (bullish), short (bearish) or both")
    for side in ("long", "short"):
        if direction in (side, "both"):
            clean[f"entry_{side}"] = _rules_ok(s.get(f"entry_{side}"), side, e)
        else:
            clean[f"entry_{side}"] = None
    clean["direction"] = direction
    if market == "india":
        bad = sorted((_uses(clean["entry_long"]) | _uses(clean["entry_short"])) & set(NO_VOLUME_INDIA))
        if bad:
            e.append(f"{', '.join(bad)} can't be used for India: index candles have no volume")

    if s.get("timeframe") not in TIMEFRAMES:
        e.append(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    clean["timeframe"] = s.get("timeframe")

    q = s.get("quantity")
    if not (isinstance(q, int) and not isinstance(q, bool) and 1 <= q <= MAX_QTY):
        e.append(f"quantity must be a whole number of lots/contracts, 1 to {MAX_QTY}")
    clean["quantity"] = q

    sl = s.get("stoploss")
    if not isinstance(sl, dict) or sl.get("type") not in SL_TYPES:
        e.append("a stoploss is required (points, percent, atr multiple or signal candle)")
    elif sl["type"] == "candle":
        buf = sl.get("value") or 0
        if not isinstance(buf, (int, float)) or buf < 0:
            e.append("candle stoploss buffer must be 0 or more points")
        sl = {"type": "candle", "value": buf}
    elif not _pos(sl.get("value")) or (sl["type"] == "percent" and sl["value"] > 50) or (sl["type"] == "atr" and sl["value"] > 10):
        e.append("stoploss value must be > 0 (percent at most 50, atr multiple at most 10)")
    clean["stoploss"] = sl if isinstance(sl, dict) else None

    tr = s.get("trailing")
    if tr is not None:
        if not (isinstance(tr, dict) and _pos(tr.get("activate_after")) and _pos(tr.get("trail_by"))):
            e.append("trailing stoploss needs activate_after and trail_by in points, both > 0")
        else:
            tr = {"activate_after": tr["activate_after"], "trail_by": tr["trail_by"]}
    clean["trailing"] = tr
    clean["exit_on_opposite"] = bool(s.get("exit_on_opposite"))

    tg = s.get("target")
    if not isinstance(tg, dict) or tg.get("type") not in TARGET_TYPES:
        e.append("a target is required (points, percent, risk:reward, or none with a trailing stoploss)")
    elif tg["type"] == "none":
        if not (tr or clean["exit_on_opposite"]):
            e.append("no target needs a trailing stoploss or exit on opposite signal")
        tg = {"type": "none", "value": None}
    elif not _pos(tg.get("value")) or (tg["type"] == "rr" and not 0.5 <= tg["value"] <= 10):
        e.append("target value must be > 0 (risk:reward between 0.5 and 10)")
    clean["target"] = tg if isinstance(tg, dict) else None

    start, end, sq = (s.get(k) for k in ("start_time", "end_time", "squareoff_time"))
    if market == "india":
        start, end, sq = start or "09:20", end or INDIA_LAST_ENTRY, sq or INDIA_SQUAREOFF
    else:
        start, end = start or "00:00", end or "23:59"
    for label, t in (("start time", start), ("end time", end), ("square-off time", sq)):
        if t is not None and not (isinstance(t, str) and _TIME.match(t)):
            e.append(f"{label} must be HH:MM (24h)")
    if all(isinstance(t, str) and _TIME.match(t) for t in (start, end)):  # HH:MM strings compare correctly
        if start >= end:
            e.append("start time must be before end time")
        if market == "india":
            start, end = max(start, INDIA_OPEN), min(end, INDIA_LAST_ENTRY)
            sq = min(sq, INDIA_SQUAREOFF) if isinstance(sq, str) and _TIME.match(sq) else INDIA_SQUAREOFF
    clean.update(start_time=start, end_time=end, squareoff_time=sq)

    days = s.get("days")
    if not (isinstance(days, list) and days and all(d in DAYS for d in days)):
        e.append("days must be a list like Mon, Tue, …")
    elif market == "india":
        days = [d for d in days if d not in ("Sat", "Sun")] or None
        if not days:
            e.append("India market is closed on Sat/Sun")
    clean["days"] = days

    mt = s.get("max_trades_per_day")
    if not (isinstance(mt, int) and not isinstance(mt, bool) and 1 <= mt <= 20):
        e.append("max trades per day must be 1 to 20")
    clean["max_trades_per_day"] = mt
    ml = s.get("max_loss_per_day")
    if ml is not None and not _pos(ml):
        e.append("max loss per day must be > 0 (or empty for no limit)")
    clean["max_loss_per_day"] = ml
    return clean, e


if __name__ == "__main__":
    good = {"name": "EMA cross", "market": "india", "symbol": "NIFTY", "instrument": "option", "strike": "ATM",
            "direction": "both", "timeframe": "5m", "quantity": 1,
            "entry_long": {"mode": "all", "conditions": [
                {"left": {"ind": "ema", "period": 9}, "op": "crosses_above", "right": {"ind": "ema", "period": 21}},
                {"left": {"ind": "rsi", "period": 14}, "op": ">", "right": {"ind": "value", "value": 55}}]},
            "entry_short": {"mode": "all", "conditions": [
                {"left": {"ind": "ema", "period": 9}, "op": "crosses_below", "right": {"ind": "ema", "period": 21}}]},
            "stoploss": {"type": "points", "value": 20}, "target": {"type": "rr", "value": 2},
            "start_time": "09:00", "end_time": "15:25", "squareoff_time": "15:20", "junk": 1}
    c, err = validate(good)
    assert err == [], err
    assert (c["start_time"], c["end_time"], c["squareoff_time"]) == ("09:15", "15:00", "15:10"), c  # India hours forced
    assert "junk" not in c and c["option_action"] == "buy" and c["days"] == list(DAYS[:5])

    def bad(change, expect):
        _, err = validate({**good, **change})
        assert any(expect in x for x in err), (change, err)

    bad({"stoploss": None}, "stoploss is required")
    bad({"stoploss": {"type": "percent", "value": 80}}, "stoploss value")
    bad({"target": {"type": "none", "value": None}}, "no target needs")
    bad({"symbol": "XAUT"}, "not supported for india")
    bad({"market": "crypto", "symbol": "XAUT"}, "trades only as: future")
    bad({"quantity": 500}, "quantity")
    bad({"quantity": 1.5}, "quantity")
    bad({"strike": None}, "strike")
    bad({"direction": "long", "entry_long": None}, "long entry rules")
    bad({"entry_short": {"mode": "all", "conditions": [{"left": {"ind": "ema"}, "op": ">", "right": {"ind": "close"}}]}}, "needs a period")
    bad({"entry_short": {"mode": "all", "conditions": [{"left": {"ind": "foo"}, "op": ">", "right": {"ind": "close"}}]}}, "unknown indicator")
    bad({"start_time": "14:00", "end_time": "10:00"}, "before end")
    bad({"days": ["Sat"]}, "closed on Sat")
    bad({"entry_short": {"mode": "all", "conditions": [{"left": {"ind": "close"}, "op": ">", "right": {"ind": "vwap"}}]}}, "no volume")
    c, err = validate({**good, "market": "crypto", "symbol": "XAUT", "instrument": "future", "strike": None,
                       "target": {"type": "none", "value": None}, "trailing": {"activate_after": 5, "trail_by": 3},
                       "start_time": None, "end_time": None, "squareoff_time": None, "days": list(DAYS)})
    assert err == [] and c["squareoff_time"] is None and c["start_time"] == "00:00" and "strike" not in c, (c, err)
    c, err = validate({**good, "direction": "long"})
    assert err == [] and c["entry_short"] is None
    print("custom_spec: all checks passed")
