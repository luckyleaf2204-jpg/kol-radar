"""The real-money bot with a FAKE chain and a FAKE Jupiter: nothing here can reach a real wallet or the network."""
import base64
import json

import pytest
from solders.hash import Hash
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.transaction import VersionedTransaction

from insiders import livebot as L
from insiders import track as T

MINT = "8DzqPteAAAkhozWJeWFwYS9ZiZLD2psU6BPiGFuwpump"


class Chain:
    def __init__(self, balance_sol=10.0):
        self.calls, self.balance = [], balance_sol
        self.tx, self.fail_sells, self.sending_sell = None, 0, False

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "getBalance":
            return {"value": int(self.balance * 1e9)}
        if method == "simulateTransaction":
            return {"value": {"err": None}}
        if method == "sendTransaction":
            return f"SIG{len(self.calls)}"
        if method == "getSignatureStatuses":
            if self.fail_sells and self.sending_sell:
                self.fail_sells -= 1
                return {"value": [{"confirmationStatus": "confirmed", "err": {"InstructionError": [3, {"Custom": 6001}]}}]}
            return {"value": [{"confirmationStatus": "confirmed", "err": None}]}
        if method == "getTransaction":
            return self.tx                                              # None: the order falls back to the quote
        raise AssertionError(method)


def jupiter(kp):
    msg = MessageV0.try_compile(kp.pubkey(), [], [], Hash.default())
    tx = base64.b64encode(bytes(VersionedTransaction(msg, [kp]))).decode()
    seen = []

    def call(url, body=None):
        seen.append((url, body))
        if url.split("?")[0].endswith("/quote"):
            amount = int(url.split("amount=")[1].split("&")[0])
            sell = url.split("inputMint=")[1].startswith(MINT)
            return {"inAmount": str(amount), "outAmount": str(amount // 1000 if sell else amount * 1000)}
        return {"swapTransaction": tx}
    return call, seen


def bot(tmp_path, dry, balance=10.0, on=True):
    st = T.Store(tmp_path / "db.sqlite")
    kp = Keypair()
    jup, seen = jupiter(kp)
    chain = Chain(balance)
    b = L.LiveBot(st, lambda: 250.0, chain, keypair=kp, jup=jup, dry=dry)
    if on:
        b.set_on(True)
    return b, chain, seen, kp


POS = {"id": 7, "mint": MINT, "symbol": "X", "cfg": "E"}


def test_off_unless_the_owner_turns_it_on(tmp_path):
    b, chain, seen, _ = bot(tmp_path, dry=False, on=False)
    b.paper_event("open", POS)
    assert b.q.empty() and not b.on()                                   # the page switch is off
    nokey = L.LiveBot(b.s, lambda: 250.0, chain, keypair=None, dry=False)
    nokey.set_on(True)
    assert not nokey.on()                                               # no key file: never on
    b.set_on(True)
    b.paper_event("open", {**POS, "cfg": "B"})
    assert b.q.empty()                                                  # only plan E is followed


def test_dry_run_builds_signs_and_simulates_but_never_sends(tmp_path):
    b, chain, seen, _ = bot(tmp_path, dry=True)
    b.handle("open", POS, 1.0)
    o = b.s.q("SELECT * FROM live_order")[0]
    assert o["status"] == "ok" and o["dry"] == 1 and o["note"].startswith("DRY-RUN")
    assert "simulateTransaction" in chain.calls and "sendTransaction" not in chain.calls
    assert abs(o["sol"] - 10 / 250) < 1e-9                              # 10 USD at 250 USD / SOL


def test_real_orders_follow_the_paper_plan_buy_half_quarter_rest(tmp_path):
    b, chain, seen, _ = bot(tmp_path, dry=False)
    b.handle("open", POS, 1.0)
    held = b._held(7)
    assert held == int(10 / 250 * 1e9) * 1000 and chain.calls.count("sendTransaction") == 1
    b.handle("part", POS, 0.5)                                          # x2: half of what is held
    assert b._held(7) == held - held // 2
    b.handle("part", POS, 0.5)                                          # x5: half of the rest
    b.handle("close", POS, 1.0)                                         # trailing stop: everything left
    assert b._held(7) == 0
    kinds = [r["kind"] for r in b.s.q("SELECT kind FROM live_order ORDER BY id")]
    assert kinds == ["buy", "sell_part", "sell_part", "sell_all"] and all(r["sig"] for r in b.s.q("SELECT sig FROM live_order"))
    assert b.open_positions() == 0


def test_limits_open_positions_trades_a_day_daily_loss_and_reserve(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "MAX_OPEN", 2)
    b, chain, seen, _ = bot(tmp_path, dry=False)
    for i in range(3):
        b.handle("open", {**POS, "id": 100 + i}, 1.0)
    assert b.open_positions() == 2 and b.stat["last_skip"].startswith("đã có 2")
    monkeypatch.setattr(L, "MAX_OPEN", 10)
    monkeypatch.setattr(L, "DAILY_LOSS_USD", 15)                        # 2 buys of 10 USD are 20 USD out, none back
    b.handle("open", {**POS, "id": 200}, 1.0)
    assert b.stat["last_skip"].startswith("chạm giới hạn lỗ") and b.killed() and not b.on()
    b.paper_event("close", {**POS, "id": 100})                          # an open position is still sold after the stop
    assert not b.q.empty()
    low, chain2, _, _ = bot(tmp_path / "x", dry=False, balance=0.06)    # 0.04 SOL buy would leave < 0.05 SOL for fees
    low.handle("open", POS, 1.0)
    assert low.stat["last_skip"].startswith("số dư") and "sendTransaction" not in chain2.calls


def test_the_key_never_leaves(tmp_path):
    b, chain, seen, kp = bot(tmp_path, dry=False)
    b.handle("open", POS, 1.0)
    secret = str(kp)                                                    # the base58 secret key
    blob = json.dumps(b.status()) + json.dumps(b.s.q("SELECT * FROM live_order")) + json.dumps([str(x) for x in seen])
    assert secret not in blob and str(kp.pubkey()) in json.dumps(b.status())


def test_load_keypair_reads_both_formats(tmp_path):
    kp = Keypair()
    (tmp_path / "a.key").write_text(json.dumps(list(bytes(kp))))
    (tmp_path / "b.key").write_text(str(kp))
    assert L.load_key(tmp_path / "a.key").pubkey() == kp.pubkey() == L.load_key(tmp_path / "b.key").pubkey()
    (tmp_path / "c.key").write_text("not a key")
    with pytest.raises(Exception):
        L.load_key(tmp_path / "c.key")


def test_a_failed_sell_is_retried_wider_until_it_goes_through(tmp_path):
    b, chain, seen, _ = bot(tmp_path, dry=False)
    b.handle("open", POS, 1.0)
    chain.sending_sell, chain.fail_sells = True, 2                     # the first two sells fail on chain (slippage)
    b.handle("close", POS, 1.0)
    sells = b.s.q("SELECT status, note FROM live_order WHERE kind='sell_all' ORDER BY id")
    assert [r["status"] for r in sells] == ["failed", "failed", "ok"] and "40%" in sells[2]["note"]
    quotes = [u for u, body in seen if body is None and u.split("inputMint=")[1].startswith(MINT)]
    assert ["slippageBps=1500" in quotes[0], "slippageBps=2500" in quotes[1], "slippageBps=4000" in quotes[2]] == [True] * 3
    assert b._held(7) == 0


def test_amounts_come_from_the_confirmed_transaction(tmp_path):
    b, chain, seen, kp = bot(tmp_path, dry=False)
    w = str(kp.pubkey())
    chain.tx = {"meta": {"preBalances": [1_000_000_000], "postBalances": [957_000_000],      # 0.043 SOL out: 0.04 + fees
                         "preTokenBalances": [], "postTokenBalances": [{"owner": w, "mint": MINT, "uiTokenAmount": {"amount": "39000000000"}}]},
                "transaction": {"message": {"accountKeys": [{"pubkey": w}]}}}
    b.handle("open", POS, 1.0)
    o = b.s.q("SELECT sol, tokens, note FROM live_order")[0]
    assert abs(o["sol"] - 0.043) < 1e-9 and o["tokens"] == 39_000_000_000 and not o["note"]   # real cost, real tokens
