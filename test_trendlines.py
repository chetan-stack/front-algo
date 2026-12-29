"""Check ai_chat.valid_trendlines: run `.venv/bin/python test_trendlines.py`."""
from ai_chat import parse_candles, valid_trendlines

# rising market: lows on a +1/bar line, touching it at bars 0, 10, 20; candle range 4
C = [(1000 + 60 * k, 100 + k + 2, 100 + k + 4 + (k % 10 != 0) * 1, 100 + k + (k % 10 != 0) * 1.5, 100 + k + 3) for k in range(30)]
ctx = "Last 30 candles (time,open,high,low,close):\n" + ";".join(",".join(map(str, c)) for c in C)
assert parse_candles(ctx) == C
good = {"type": "support", "p1": {"time": 1000, "price": 100}, "p2": {"time": 1000 + 600, "price": 110.1}}
r = valid_trendlines([good], C)
assert len(r) == 1 and r[0]["p2"]["price"] == 110 and r[0]["touches"] == 3, r       # snapped, 3 touches
assert not valid_trendlines([{**good, "p2": {"time": 1000 + 600, "price": 118}}], C)   # made-up anchor price
assert not valid_trendlines([{**good, "p2": {"time": 1060, "price": 101.5}}], C)       # < 5 bars apart
assert not valid_trendlines([{**good, "p1": {"time": 999, "price": 100}}], C)          # no such candle
broken = C[:-1] + [(C[-1][0], 125, 126, 118, 119)]                                     # last close far below line
assert not valid_trendlines([good], broken)
res = {"type": "resistance", "p1": {"time": 1000, "price": 104}, "p2": {"time": 1600, "price": 114}}
assert len(valid_trendlines([res], C)) == 1                                           # highs line, closes stay under it
assert not valid_trendlines([{**res, "type": "support"}], C)                          # same points as support: not lows
print("ok")
