"""Offline check of live_feed.price() (shared-websocket LTP for the strategy engine).
Run: .venv/bin/python test_live_feed_price.py"""
import time

import live_feed as lf


class FakeWS:
    LTP_MODE = 1
    instances = []

    def __init__(self, *a):
        self.subs, self.closed = [], False
        FakeWS.instances.append(self)

    def connect(self):
        self.on_open(None)

    def subscribe(self, cid, mode, lst):
        self.subs += [t for x in lst for t in x["tokens"]]

    def unsubscribe(self, cid, mode, lst):
        for x in lst:
            for t in x["tokens"]:
                self.subs.remove(t)

    def close_connection(self):
        self.closed = True

    def tick(self, token, rupees):
        self.on_data(None, {"token": token, "last_traded_price": int(rupees * 100), "exchange_timestamp": 0})


def wait_for(cond, secs=2):
    end = time.time() + secs
    while time.time() < end and not cond():
        time.sleep(0.01)
    assert cond()


def main():
    lf.SmartWebSocketV2 = FakeWS
    lf._login = lambda: ("jwt", "feed", "key")
    lf.os.environ.setdefault("SMARTAPI_USER_ID", "x")
    lf._sweeper = object()  # sweep by hand below instead of the 15s thread

    # first ask: nothing trustworthy yet -> None (caller uses REST), connection opens in the background
    assert lf.price("NFO", "111") is None
    wait_for(lambda: lf._sws is not None)
    ws = lf._sws
    assert ws.subs == ["111"]  # leased token subscribed on connect
    assert lf.price("NFO", "111") is None  # no tick yet
    ws.tick("111", 15.05)
    assert lf.price("NFO", "111") == 15.05

    # a second strategy's leg on the same connection; one subscription per token
    assert lf.price("NFO", "222") is None
    assert ws.subs == ["111", "222"]
    ws.tick("222", 8.5)
    assert lf.price("NFO", "222") == 8.5 and lf.price("NFO", "111") == 15.05
    lf.price("NFO", "111")
    assert ws.subs.count("111") == 1

    # silent connection -> don't trust old ticks
    lf._last_msg = time.time() - lf.ALIVE_SECS - 1
    assert lf.price("NFO", "111") is None
    ws.tick("111", 15.2)
    assert lf.price("NFO", "111") == 15.2

    # drop: prices forgotten, next ask reconnects and re-subscribes every leased token
    lf._on_disconnect(ws)
    assert lf._sws is None and lf.price("NFO", "111") is None
    wait_for(lambda: lf._sws is not None)
    ws2 = lf._sws
    assert ws2 is not ws and sorted(ws2.subs) == ["111", "222"]
    ws.tick("111", 99)  # late tick from the dead connection is ignored
    assert lf.price("NFO", "111") is None
    ws2.tick("111", 16)
    assert lf.price("NFO", "111") == 16

    # MCX (gold etc.) goes through the same connection
    assert lf.price("MCX", "575011") is None and lf._subs["575011"]["exchange_type"] == 5
    ws2.tick("575011", 124300)
    assert lf.price("MCX", "575011") == 124300
    lf._leases.pop("575011"); lf._drop("575011")

    # unknown exchange -> None, never subscribed
    assert lf.price("NCDEX", "333") is None and "333" not in lf._subs

    # lease expiry: token unsubscribed; last one gone -> connection closed
    lf._leases["222"] = 0
    cutoff = time.time() - lf.LEASE_SECS
    for token, asked in list(lf._leases.items()):
        if asked < cutoff:
            lf._leases.pop(token)
            lf._drop(token)
    assert ws2.subs == ["111"] and not ws2.closed and lf._sws is ws2
    lf._leases.pop("111")
    lf._drop("111")
    assert ws2.closed and lf._sws is None and not lf._subs

    # chart path (browser /ws/live) still works, and shares the connection with price()
    import asyncio

    async def chart():
        q = await lf.subscribe(2, "444")
        ws3 = lf._sws
        assert ws3.subs == ["444"]
        assert lf.price("NFO", "444") is None or True  # no duplicate subscribe either way
        assert ws3.subs == ["444"]
        ws3.tick("444", 7.25)
        msg = await asyncio.wait_for(q.get(), 1)
        assert msg["last_traded_price"] == 725 and lf.price("NFO", "444") == 7.25
        lf.unsubscribe("444", q)
        assert lf._sws is ws3 and not ws3.closed  # price() still holds a lease
        lf._leases.pop("444")
        lf._drop("444")
        assert ws3.closed
    asyncio.run(chart())
    print("live_feed price: all checks passed")


if __name__ == "__main__":
    main()
