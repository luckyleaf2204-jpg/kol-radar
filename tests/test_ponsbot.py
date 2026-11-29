from insiders import ponsbot as PB

ETH = PB.ETH_PAIR
CUR, TOK = "0x" + "c" * 40, "0x" + "a" * 40


class NoRpc:
    calls = 0

    def __call__(self, *a):
        raise AssertionError("no rpc in this test")


def bot(tmp_path):
    return PB.PonsBot(tmp_path / "p.db", rpc=NoRpc(), now=lambda: 0.0)


def buy(b, t, eth, price):
    b.on_trade(CUR, t, True, eth, eth / price, 0.0, 0.0)


def sell(b, t, eth, price):
    b.on_trade(CUR, t, False, eth, eth / price, 0.0, 0.0)


def launched(b, t0=1000.0):
    b.on_launch(TOK, CUR, ETH, 4.2, t0)


def test_signal_then_entry_after_latency_then_stop(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1010, 0.5, 1.0)
    assert CUR not in b.open
    buy(b, 1020, 0.4, 1.1)                              # 0.9 ETH >= 20 % of 4.2: signal at t=1020
    assert b.open[CUR]["status"] == "wait"
    buy(b, 1025, 0.01, 1.2)                             # inside the 8 s: no entry yet
    assert b.open[CUR]["status"] == "wait"
    buy(b, 1029, 0.01, 1.25)                            # first trade >= 1028: entry at 1.25
    p = b.open[CUR]
    assert p["status"] == "open" and p["entry_p"] == 1.25 and 0 < p["impact"] < 1
    sell(b, 1040, 0.3, 0.99)                            # -20.8 %: stop
    row = dict(b.db.execute("SELECT * FROM pos").fetchone())
    assert row["status"] == "closed" and row["reason"].startswith("cắt lỗ") and row["pnl"] < -0.2
    assert CUR not in b.open


def test_trailing_after_arm(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1010, 0.9, 1.0)
    buy(b, 1020, 0.01, 1.0)                             # entry at 1.0
    buy(b, 1030, 0.5, 1.5)                              # peak 1.5 (armed)
    sell(b, 1040, 0.1, 1.3)                             # 1.3 > 1.2 = 1.5 * 0.8: still open
    assert CUR in b.open
    sell(b, 1050, 0.1, 1.19)
    row = dict(b.db.execute("SELECT * FROM pos").fetchone())
    assert row["reason"].startswith("trailing") and row["ratio"] < 1.19


def test_armed_trailing_survives_restart(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1010, 0.9, 1.0)
    buy(b, 1020, 0.01, 1.0)                             # entry at 1.0
    buy(b, 1030, 0.5, 1.5)                              # peak 1.5 (armed)
    b.db.commit()
    b2 = bot(tmp_path)                                  # task restart: the open trade is reloaded from disk
    assert b2.open[CUR]["peak"] == 1.5
    sell(b2, 1050, 0.1, 1.19)                           # below 1.5 * 0.8 -> trailing exit, not kept open
    row = dict(b2.db.execute("SELECT * FROM pos").fetchone())
    assert row["status"] == "closed" and row["reason"].startswith("trailing")


def test_too_old_or_not_eth_never_signals(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1000 + PB.MAX_AGE_S + 1, 2.0, 1.0)
    assert CUR not in b.open
    b.on_launch(TOK, "0x" + "d" * 40, "0x" + "1" * 40, 4.2, 1000)   # a USDG launch: ignored
    assert "0x" + "d" * 40 not in b.coins


def test_graduation_and_stale_close_at_last_price(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1010, 0.9, 1.0)
    buy(b, 1020, 0.01, 1.0)
    buy(b, 1030, 0.5, 1.15)
    b.on_grad(TOK, 1100)
    row = dict(b.db.execute("SELECT * FROM pos").fetchone())
    assert row["reason"].startswith("tốt nghiệp") and abs(row["exit_p"] - 1.15) < 1e-9


def test_stale_and_summary(tmp_path):
    b = bot(tmp_path)
    launched(b)
    buy(b, 1010, 0.9, 1.0)
    buy(b, 1020, 0.01, 1.0)
    b.sweep(1020 + PB.STALE_S + 1)
    s = b.summary()
    assert s["closed"] == 1 and s["rows"][0]["reason"].startswith("không có giao dịch") and s["days"]


class FakeRpc:
    calls = 0

    def __init__(self, logs):
        self.logs = logs

    def __call__(self, method, params):
        self.calls += 1
        if method == "eth_blockNumber":
            return hex(100)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(1000 + int(params[0], 16))}
        if method == "eth_getLogs":
            f = params[0]
            return [x for x in self.logs if ("address" in f) == (x["address"] == PB.FACTORY)]
        raise AssertionError(method)


def word(v):
    return hex(int(v))[2:].zfill(64)


def test_poll_decodes_logs(tmp_path):
    logs = [{"address": PB.FACTORY, "blockNumber": hex(80), "logIndex": "0x0",
             "topics": [PB.T_LAUNCH, "0x" + TOK[2:].zfill(64), "0x" + CUR[2:].zfill(64), "0x" + "0" * 64],
             "data": "0x" + word(0) + word(1) + word(4.2e18)},
            {"address": CUR, "blockNumber": hex(85), "logIndex": "0x1", "topics": [PB.T_BUY, "0x" + "0" * 64, "0x" + "0" * 64],
             "data": "0x" + word(1e18) + word(1e18) + word(0) + word(0)}]
    b = PB.PonsBot(tmp_path / "p.db", rpc=FakeRpc(logs), now=lambda: 2000.0)
    b.db.execute("INSERT INTO meta VALUES ('next', '50')")
    assert b.poll() == 51
    assert b.stat["launches"] == 1 and b.stat["signals"] == 1 and b.open[CUR]["status"] == "wait"
    assert b.db.execute("SELECT v FROM meta WHERE k='next'").fetchone()[0] == "101"


def test_debug_stacks_is_local_only():
    import io
    from insiders.site import make_handler

    H = make_handler(None, None, {})

    class Fake(H):
        def __init__(self, ip):
            self.client_address = (ip, 1)
            self.path, self.command, self.headers = "/debug/stacks", "GET", {}
            self.wfile, self.sent = io.BytesIO(), []

        def send_response(self, code, *a):
            self.sent.append(code)

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass

    f = Fake("127.0.0.1")
    f._do_GET()
    assert f.sent == [200] and b"MainThread" in f.wfile.getvalue()
