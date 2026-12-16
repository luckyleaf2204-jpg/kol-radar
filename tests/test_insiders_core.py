"""Insider scan of the call channel (src/insiders): parsing, wallet filtering, aggregation, service and API.
Synthetic transactions and a fake chain only — no network."""
import asyncio
import json
import threading
import time

import pytest

from insiders import scan as S
from insiders.service import InsiderService

WALLET = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"      # a normal (on-curve) key
PDA = "4wTV1YmiEkRvAtNtsSGPtUrqRYQMe5SKy2uB4Jjaxnjf"         # pump.fun global PDA (off-curve)
MINT = "CAjtTHvC878f8cZ4zEwdvgjkjFM7rbYN8Mb1go1cpump"


def bal(owner, amount, mint=MINT):
    return {"owner": owner, "mint": mint, "uiTokenAmount": {"amount": str(amount)}}


def tx(ts, payer, pre, post, transfers=(), err=None, sig="s"):
    return {"blockTime": ts, "meta": {"err": err, "preTokenBalances": pre, "postTokenBalances": post,
                                      "innerInstructions": [{"instructions": [
                                          {"programId": S.SYSTEM, "parsed": {"type": "transfer", "info": {
                                              "source": a, "destination": b, "lamports": lam}}}
                                          for a, b, lam in transfers]}]},
            "transaction": {"signatures": [sig], "message": {"accountKeys": [{"pubkey": payer}], "instructions": []}}}


def test_on_curve_separates_wallets_from_program_accounts():
    assert S.on_curve(WALLET) and not S.on_curve(PDA)
    assert S.is_solana_address(MINT) and not S.is_solana_address("xBEEA1D618e533a387D941F58a7d4c9b7bD377777")


def test_load_calls_dedups_and_converts_utc7():
    calls = S.load_calls()
    mints = [c["mint"] for c in calls]
    assert len(mints) == len(set(mints)) == 97
    cr7 = next(c for c in calls if c["ticker"] == "CR7")
    assert cr7["call_ts"] == 1776989095                     # 24.04.2026 07:04:55 UTC+7 = 00:04:55 UTC


def test_token_deltas_and_sol_transfers():
    t = tx(1, WALLET, [bal(PDA, 1000)], [bal(PDA, 400), bal(WALLET, 600)],
           transfers=[("F" * 44, WALLET, 5 * 10 ** 9)])
    assert S.token_deltas(t, MINT) == {PDA: -600, WALLET: 600}
    assert S.sol_transfers(t) == [("F" * 44, WALLET, 5 * 10 ** 9)]


class FakeChain:
    def __init__(self, pages: dict, mint_ok=True):
        self.pages, self.mint_ok, self.calls, self.cached = pages, mint_ok, 0, 0

    def rpc(self, method, params, cache=True):
        self.calls += 1
        if self.mint_ok:
            return {"result": {"value": {"owner": next(iter(S.TOKEN_PROGRAMS)),
                                         "data": {"parsed": {"type": "mint"}}}}}
        return {"result": {"value": None}}

    def history(self, address, gte=None, token=None, order="asc", limit=100):
        self.calls += 1
        return self.pages.get((address, order, gte if address != MINT else 0), {"data": []})


def test_scan_token_deployer_receivers_pre_call_and_pda_excluded():
    dep, b1, b2 = WALLET, "8qNzt6DxDtZYj8jhrm8NP7sNsMz1QzudymKxS5GPCX4Q", "CD5YMZ8Kkwn7Q41a2Wo2re4t61DaD2j6MMYc4i5kW8Vb"
    page = {"data": [
        tx(100, dep, [], [bal(PDA, 900), bal(dep, 100), bal(b1, 50)]),          # create + bundle to b1
        tx(150, b2, [bal(PDA, 900)], [bal(PDA, 800)], err={"x": 1}),            # failed: ignored
        tx(200, b2, [bal(PDA, 900)], [bal(PDA, 800), bal(b2, 100)]),            # after the call
    ]}
    r = S.scan_token(FakeChain({(MINT, "asc", 0): page}), {"mint": MINT, "call_ts": 180, "ticker": "X"})
    assert r["status"] == "ok" and r["deployer"] == dep and r["created_ts"] == 100
    got = {b["wallet"]: b["pre_call"] for b in r["buyers"]}
    assert got == {b1: True, b2: False}                                         # PDA (curve) never a buyer


def test_scan_token_rejects_non_mints_and_evm_addresses():
    assert S.scan_token(FakeChain({}), {"mint": "xc6E8C393d46B685C2Fb2177F759F2b16eB7A7D54", "call_ts": 0})["status"] \
        == "not_solana"
    assert S.scan_token(FakeChain({}, mint_ok=False), {"mint": MINT, "call_ts": 0})["status"] == "not_a_mint"


BOSS = "G2YxRa6wt1qePMwfJzdXZG62ej4qaTC7YURzuh2Lwd3t"     # real on-curve wallets (used as fixtures only)
CEX = "DQ5JWbJyWdJeyBxZuuyu36sUBud6L6wo3aN1QC1bRmsR"
SINK = "21wG4F3ZR8gwGC47CkpD6ySBUgH9AABtYMBWFiYdTTgv"


def test_trace_wallet_first_funder_and_cash_out_sinks():
    hist = {"data": [tx(10, CEX, [], [], transfers=[(BOSS, WALLET, 2 * 10 ** 9)]),
                     tx(20, CEX, [], [], transfers=[(CEX, WALLET, 10 ** 9)]),
                     tx(50, WALLET, [], [], transfers=[(WALLET, SINK, 3 * 10 ** 9), (WALLET, CEX, 1000),
                                                       (WALLET, PDA, 5 * 10 ** 9)])]}
    tr = S.trace_wallet(FakeChain({(WALLET, "asc", 0): hist}), WALLET, after_ts=40)
    assert tr["first_funder"]["address"] == BOSS
    assert tr["funders"] == {BOSS: 2 * 10 ** 9, CEX: 10 ** 9}
    assert tr["sinks"] == {SINK: 3 * 10 ** 9}           # dust < 0.01 SOL and program accounts (a buy) ignored


def test_run_links_fresh_wallets_to_one_funder_across_tokens(monkeypatch):
    """Two tokens, a different fresh wallet in each, both funded by the same address -> one entity, 2 tokens."""
    boss = BOSS
    calls = [{"mint": "M1", "call_ts": 0, "ticker": "A"}, {"mint": "M2", "call_ts": 0, "ticker": "B"}]
    monkeypatch.setattr(S, "scan_token", lambda ch, c, n=40: {**c, "status": "ok", "deployer": None,
                                                                "created_ts": 1, "buyers": [
                                                                    {"wallet": "w_" + c["mint"], "ts": 5,
                                                                     "pre_call": True, "rank": 1}]})
    monkeypatch.setattr(S, "trace_wallet", lambda ch, w, ts: {"wallet": w, "first_funder": None,
                                                              "funders": {boss: 10 ** 9}, "sinks": {}})
    monkeypatch.setattr(S, "activity", lambda ch, a: {"hub": False, "per_min": 0.1, "txs": 3})
    r = S.run(FakeChain({}), calls)
    top = r["entities"][0]
    assert top["address"] == boss and top["n_tokens"] == 2 and top["funded_wallets"] == 2 and not top["hub"]


def test_small_fee_like_receivers_are_not_the_wallet_behind(monkeypatch):
    fee = "axmWxBPqgRmcBN2cV12quqaQzsk16SazVXq8397KFKu"
    calls = [{"mint": m, "call_ts": 0, "ticker": m} for m in ("M1", "M2")]
    monkeypatch.setattr(S, "scan_token", lambda ch, c, n=40: {**c, "status": "ok", "deployer": None, "created_ts": 1,
                                                                "buyers": [{"wallet": "w" + c["mint"], "ts": 5,
                                                                            "pre_call": True, "rank": 1}]})
    monkeypatch.setattr(S, "trace_wallet", lambda ch, w, ts: {"wallet": w, "funders": {}, "sinks": {fee: 5 * 10 ** 7}})
    monkeypatch.setattr(S, "activity", lambda ch, a: {"hub": False, "per_min": 0.0, "txs": 5})
    e = S.run(FakeChain({}), calls)["entities"][0]
    assert e["kind"] == "fee" and e["hub"] is True


def test_hubs_are_flagged_not_reported_as_the_wallet_behind(monkeypatch):
    hub = CEX
    calls = [{"mint": m, "call_ts": 0, "ticker": m} for m in ("M1", "M2")]
    monkeypatch.setattr(S, "scan_token", lambda ch, c, n=40: {**c, "status": "ok", "deployer": None, "created_ts": 1,
                                                                "buyers": [{"wallet": "w" + c["mint"], "ts": 5,
                                                                            "pre_call": True, "rank": 1}]})
    monkeypatch.setattr(S, "trace_wallet", lambda ch, w, ts: {"wallet": w, "funders": {hub: 10 ** 9}, "sinks": {}})
    monkeypatch.setattr(S, "activity", lambda ch, a: {"hub": True, "per_min": 400.0, "txs": 100})
    r = S.run(FakeChain({}), calls)
    assert r["entities"][0]["hub"] is True


def test_service_runs_in_background_and_keeps_the_result(tmp_path):
    svc = InsiderService(result_path=tmp_path / "r.json", key="k")
    assert svc.start(runner=lambda log: (log("x"), {"tokens": [], "ok": 1})[1])
    for _ in range(100):
        if not svc.running:
            break
        time.sleep(0.02)
    assert svc.status()["result"] == {"tokens": [], "ok": 1} and (tmp_path / "r.json").exists()
    assert not InsiderService(result_path=tmp_path / "n.json", key="").start()   # no key: cannot run


# ---------------------------------------------------------------- deep trace (3-4 hops)
from insiders import deep as D  # noqa: E402


def graph_flows(g_back, g_fwd, busy=()):
    """Fake flows(): g_back[a] = {funder: lamports}, g_fwd[a] = {sink: lamports}."""
    def flows(chain, a, after_ts):
        f = {k: (v, 1) for k, v in g_back.get(a, {}).items()}
        s = {k: (v, 2) for k, v in g_fwd.get(a, {}).items()}
        return {"busy": a in busy, "first_funder": next(iter(f), None), "funders": f, "sinks": s}
    return flows


def test_deep_trace_finds_the_common_funder_three_hops_back(monkeypatch):
    """seed A <- fa <- ga <- BOSS and seed B <- fb <- BOSS: fresh wallets per token, one boss 2-3 hops back."""
    sol = 10 * 10 ** 9
    back = {"A": {"fa": sol}, "fa": {"ga": sol}, "ga": {"BOSS": sol}, "B": {"fb": sol}, "fb": {"BOSS": sol}}
    monkeypatch.setattr(D, "flows", graph_flows(back, {}))
    seeds = {"A": {"tokens": {"M1"}, "ts": 0}, "B": {"tokens": {"M2"}, "ts": 0}}
    d = D.deep_trace(FakeChain({}), seeds, max_hops=3, workers=1)
    boss = d["nodes"]["BOSS"]
    assert boss["tok"]["back"] == {"M1", "M2"} and boss["back"] == 2
    top = D.summarize(d, seeds, {})["top"][0]
    assert top["address"] == "BOSS" and top["n_tokens"] == 2
    path = next(p["path"] for p in top["paths"] if p["token"] == "M1")
    assert [x["from"] for x in path] == ["ga", "fa", "A"]                   # BOSS <- ga <- fa <- seed A


def test_deep_trace_stops_at_exchanges_and_marks_deposits(monkeypatch):
    sol = 10 * 10 ** 9
    cex = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"                    # Binance 2 (labelled)
    back = {"A": {cex: sol}, "B": {cex: sol}, cex: {"WHALE": sol}}
    fwd = {"A": {"dep": sol}, "dep": {cex: sol}}
    monkeypatch.setattr(D, "flows", graph_flows(back, fwd))
    seeds = {"A": {"tokens": {"M1"}, "ts": 0}, "B": {"tokens": {"M2"}, "ts": 0}}
    d = D.deep_trace(FakeChain({}), seeds, max_hops=4, workers=1)
    assert "WHALE" not in d["nodes"]                                         # never traced through an exchange
    assert d["nodes"]["dep"]["pays_into"] == "Binance 2"
    s = D.summarize(d, seeds, {})
    assert all(r["address"] != cex for r in s["top"]) and any(r["address"] == cex for r in s["hubs"])


def test_deep_trace_does_not_go_through_busy_wallets(monkeypatch):
    sol = 10 * 10 ** 9
    back = {"A": {"fa": sol}, "fa": {"BOT": sol}, "BOT": {"X": sol}, "B": {"fb": sol}, "fb": {"BOT": sol}}
    monkeypatch.setattr(D, "flows", graph_flows(back, {}, busy={"BOT"}))
    seeds = {"A": {"tokens": {"M1"}, "ts": 0}, "B": {"tokens": {"M2"}, "ts": 0}}
    d = D.deep_trace(FakeChain({}), seeds, max_hops=4, workers=1)
    assert "X" not in d["nodes"] and d["nodes"]["BOT"]["busy"]


def test_seeds_skip_sniper_bots():
    r = {"tokens": [{"mint": "M1", "status": "ok", "deployer": "DEP", "created_ts": 1,
                     "buyers": [{"wallet": "BOTW", "ts": 2, "pre_call": True, "rank": 1},
                                {"wallet": "W2", "ts": 3, "pre_call": True, "rank": 2}]}],
         "repeat_wallets": [{"wallet": "BOTW", "bot_like": True}]}
    assert set(D.seeds_from(r)) == {"DEP", "W2"}


def test_deep_trace_never_mixes_directions(monkeypatch):
    """X funded seed A's funder (back) and paid Y (forward): Y must NOT inherit A's token."""
    sol = 10 * 10 ** 9
    back = {"A": {"fa": sol}, "fa": {"X": sol}}
    fwd = {"B": {"X": sol}, "X": {"Y": sol}}
    monkeypatch.setattr(D, "flows", graph_flows(back, fwd))
    seeds = {"A": {"tokens": {"M1"}, "ts": 0}, "B": {"tokens": {"M2"}, "ts": 0}}
    d = D.deep_trace(FakeChain({}), seeds, max_hops=4, workers=1)
    assert d["nodes"]["X"]["tok"]["back"] == {"M1"} and d["nodes"]["X"]["tok"]["fwd"] == {"M2"}
    assert d["nodes"]["Y"]["tok"]["fwd"] == {"M2"} and not d["nodes"]["Y"]["tok"]["back"]


# ---------------------------------------------------------------- profit per wallet (pool-side pricing)
from insiders import pnl as PN  # noqa: E402

POOL = "6zZHQtPqiBzwm4qR21BHaKp5VJEYhzjccamfd6x8cjsP"   # a PumpSwap pool (program account)
W2 = "9qhkWvC7K2wtsn3H8sbEWAGv82LD12uKxmyN7YdmxS8D"


def ptx(ts, wallet_tok, pool_tok, pool_wsol, extra=(), wallet_sol=(0, 0)):
    """pre/post token balances: (owner, mint, pre, post)."""
    rows = [(WALLET, MINT, *wallet_tok), (POOL, MINT, *pool_tok), (POOL, PN.WSOL, *pool_wsol), *extra]
    pre = [{"owner": o, "mint": m, "uiTokenAmount": {"amount": str(a)}} for o, m, a, _ in rows]
    post = [{"owner": o, "mint": m, "uiTokenAmount": {"amount": str(b)}} for o, m, _, b in rows]
    return {"blockTime": ts, "meta": {"err": None, "preTokenBalances": pre, "postTokenBalances": post,
                                      "preBalances": [wallet_sol[0]], "postBalances": [wallet_sol[1]]},
            "transaction": {"signatures": ["x"], "message": {"accountKeys": [{"pubkey": WALLET}]}}}


def test_pnl_prices_trades_on_the_pool_side_even_when_proceeds_go_to_a_bot_vault():
    sol = 10 ** 9
    txs = [ptx(1, (0, 100), (1000, 900), (50 * sol, 52 * sol), wallet_sol=(10 * sol, 8 * sol)),     # buy 2 SOL
           ptx(2, (100, 0), (900, 1000), (60 * sol, 50 * sol), wallet_sol=(8 * sol, 8 * sol))]      # sell 10 SOL,
    ch = FakeChain({(PN.ata(WALLET, MINT), "asc", 0): {"data": txs}})                               # paid elsewhere
    r = PN.pair_pnl(ch, WALLET, MINT)
    assert (r["spent_sol"], r["received_sol"], r["net_sol"], r["n_buy"], r["n_sell"]) == (2.0, 10.0, 8.0, 1, 1)


def test_pnl_splits_a_bundle_by_token_amounts_and_tracks_transfers():
    sol = 10 ** 9
    bundle = ptx(1, (0, 100), (1000, 700), (0, 3 * sol), extra=[(W2, MINT, 0, 200)])        # 3 SOL for 300 tokens
    out = ptx(2, (100, 40), (700, 700), (3 * sol, 3 * sol), extra=[(W2, MINT, 200, 260)])  # 60 tokens to W2
    ch = FakeChain({(PN.ata(WALLET, MINT), "asc", 0): {"data": [bundle, out]}})
    r = PN.pair_pnl(ch, WALLET, MINT)
    assert r["spent_sol"] == 1.0 and r["tokens_out"] == 60 and r["sent_to"] == [W2] and r["tokens_left"] == 40


def test_ata_derivation_matches_a_known_account():
    # CfkigDD8... DUMBMONEY (Token-2022) ATA seen on chain: DbT81ECHUd...
    a = PN.ata("CfkigDD8ig77boQNw9pqXMYaBu14XekugqzgeupGoJU6", "CAjtTHvC878f8cZ4zEwdvgjkjFM7rbYN8Mb1go1cpump",
               "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
    assert a.startswith("DbT81ECHUd") and not S.on_curve(a)


def test_pnl_prices_the_dev_buy_inside_the_create_transaction():
    """Create: the curve is minted the supply (its tokens go UP) while the dev buys; the dev's cost is the curve's
    SOL increase shared by the buyers' token amounts."""
    sol = 10 ** 9
    create = ptx(1, (0, 100), (0, 800), (0, 0), extra=[(W2, MINT, 0, 100)])
    create["meta"]["preBalances"], create["meta"]["postBalances"] = [0, 0], [0, 4 * sol]   # curve lamports +4 SOL
    create["transaction"]["message"]["accountKeys"] = [{"pubkey": WALLET}, {"pubkey": POOL}]
    del create["meta"]["preTokenBalances"][2], create["meta"]["postTokenBalances"][2]     # no WSOL on the curve
    ch = FakeChain({(PN.ata(WALLET, MINT), "asc", 0): {"data": [create]}})
    r = PN.pair_pnl(ch, WALLET, MINT)
    assert r["spent_sol"] == 2.0 and r["n_buy"] == 1 and r["tokens_in"] == 0


# ---------------------------------------------------------------- deployer watch (5 min)
from insiders import watch as WT  # noqa: E402

NEWMINT = "7uqfEqdd9strJVYiju6kasjCj6AzjBF2S1GmWRhdpump"
TWIN = "8xvHWupToGmcv5NoWek7J11LFGGJ7Nkx9Myp6n9LcSLH"


def wtx(wallet, sig, ts, mint=None, tok=(0, 0), sol=(0, 0), create=False, transfer=None):
    keys = [{"pubkey": wallet}] + ([{"pubkey": WT.PUMP}] if create else [])
    pre = [{"owner": wallet, "mint": mint, "uiTokenAmount": {"amount": str(tok[0])}}] if mint else []
    post = [{"owner": wallet, "mint": mint, "uiTokenAmount": {"amount": str(tok[1])}}] if mint else []
    ins = [{"parsed": {"type": "transfer", "info": {"source": wallet, "destination": transfer[0],
                                                     "lamports": transfer[1]}}}] if transfer else []
    return {"blockTime": ts, "meta": {"err": None, "preTokenBalances": pre, "postTokenBalances": post,
                                      "preBalances": [sol[0]] + [0] * (len(keys) - 1),
                                      "postBalances": [sol[1]] + [0] * (len(keys) - 1),
                                      "logMessages": ["Program log: Instruction: Create"] if create else [],
                                      "innerInstructions": []},
            "transaction": {"signatures": [sig], "message": {"accountKeys": keys, "instructions": ins}}}


def test_analyse_create_buy_receive_and_fund():
    sol = 10 ** 9
    assert WT.analyse(wtx(WALLET, "a", 1, NEWMINT, (0, 5), (2 * sol, sol), create=True), WALLET)[0]["kind"] == "CREATE"
    assert WT.analyse(wtx(WALLET, "b", 1, NEWMINT, (0, 5), (2 * sol, sol)), WALLET)[0]["kind"] == "BUY"
    assert WT.analyse(wtx(WALLET, "c", 1, NEWMINT, (0, 5), (sol, sol)), WALLET)[0]["kind"] == "RECEIVE"
    ev = WT.analyse(wtx(WALLET, "d", 1, transfer=(BOSS, sol)), WALLET)
    assert ev[0]["kind"] == "FUND" and ev[0]["to"] == BOSS
    assert WT.analyse(wtx(WALLET, "e", 1, transfer=(PDA, sol)), WALLET) == []        # program account: a trade
    sell = WT.analyse(wtx(WALLET, "f", 1, NEWMINT, (5, 0), (sol, 2 * sol)), WALLET)
    assert sell[0]["kind"] == "SELL" and sell[0]["sol"] == 1.0                     # recorded, never alerted
    assert WT.analyse(wtx(WALLET, "g", 1, NEWMINT, (5, 0), (sol, sol)), WALLET)[0]["kind"] == "SEND"


class FakeRpc:
    def __init__(self, sigs, txs, mint_sigs=1, fresh=True):
        self.sigs, self.txs, self.mint_sigs, self.fresh, self.calls = sigs, txs, mint_sigs, fresh, 0

    def __call__(self, method, params):
        self.calls += 1
        if method == "getTransaction":
            return self.txs[params[0]]
        a, opts = params
        if a in self.sigs:
            out = self.sigs[a]
            if opts.get("until"):
                out = out[:[s["signature"] for s in out].index(opts["until"])]
            return out
        if a == NEWMINT:
            return [{"signature": "m", "blockTime": 1_000}] * self.mint_sigs
        return [{"signature": "x"}] * (1 if self.fresh else 5)


def watcher(tmp_path, rpc, now=2_000.0, wallets=(WALLET, CEX)):
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": w} for w in wallets], "tickers": {}}
    return WT.Watcher(r, tmp_path / "w.json", rpc=rpc, now=lambda: now)


def test_first_poll_only_records_then_new_coin_buys_alert_and_two_wallets_are_strong(tmp_path):
    sol = 10 ** 9
    txs = {"b1": wtx(WALLET, "b1", 1_500, NEWMINT, (0, 5), (12 * sol, 6 * sol)),
           "b2": wtx(CEX, "b2", 1_600, NEWMINT, (0, 9), (13 * sol, 8 * sol))}
    rpc = FakeRpc({WALLET: [{"signature": "old"}], CEX: [{"signature": "old2"}]}, txs)
    w = watcher(tmp_path, rpc)
    assert w.poll_once() == []                                              # baseline
    rpc.sigs = {WALLET: [{"signature": "b1"}, {"signature": "old"}], CEX: [{"signature": "b2"}, {"signature": "old2"}]}
    al = w.poll_once()
    assert {a["kind"] for a in al} == {"BUY"} and all(a["level"] == "strong" and a["n_wallets"] == 2 for a in al)
    assert al[0]["age_h"] == round(1_000 / 3600, 2)
    assert WT.Watcher({"tokens": []}, tmp_path / "w.json", rpc=rpc).state["polls"] == 2      # state persisted


def test_old_or_channel_coins_do_not_alert(tmp_path):
    sol = 10 ** 9
    txs = {"b1": wtx(WALLET, "b1", 1_500, NEWMINT, (0, 5), (2 * sol, sol)),
           "c1": wtx(WALLET, "c1", 1_500, MINT, (0, 5), (2 * sol, sol))}
    rpc = FakeRpc({WALLET: [{"signature": "old"}]}, txs, mint_sigs=1000)          # >= 1000 sigs: an old coin
    w = watcher(tmp_path, rpc, wallets=(WALLET,))
    w.poll_once()
    rpc.sigs = {WALLET: [{"signature": "c1"}, {"signature": "b1"}, {"signature": "old"}]}
    assert w.poll_once() == []


def test_funding_a_fresh_wallet_adds_it_to_the_watch_for_72h(tmp_path):
    txs = {"f1": wtx(WALLET, "f1", 1_500, transfer=(BOSS, 5 * 10 ** 9))}
    rpc = FakeRpc({WALLET: [{"signature": "old"}]}, txs)
    w = watcher(tmp_path, rpc, wallets=(WALLET,))
    w.poll_once()
    rpc.sigs = {WALLET: [{"signature": "f1"}, {"signature": "old"}]}
    al = w.poll_once()
    assert al[0]["kind"] == "FUND" and BOSS in w.wallets()
    w.now = lambda: 2_000.0 + WT.CHILD_TTL_S + 1
    assert BOSS not in w.wallets()


def test_tier_b_rotates_and_snipers_are_muted(tmp_path):
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": WALLET,
                     "buyers": [{"wallet": w, "rank": i, "pre_call": True} for i, w in enumerate([CEX, BOSS, SINK], 1)]}],
         "tickers": {}}
    asked = []

    def rpc(method, params):
        asked.append(params[0])
        return []
    w = WT.Watcher(r, tmp_path / "w.json", rpc=rpc, now=lambda: 2_000.0)
    assert set(w.base) == {WALLET} and set(w.tier_b) == {CEX, BOSS, SINK}
    w.poll_once()
    assert asked.count(WALLET) == 1 and len(set(asked) & {CEX, BOSS, SINK}) == 1      # one slice of tier B
    for _ in range(WT.B_SLICES - 1):
        w.poll_once()
    assert asked.count(WALLET) == WT.B_SLICES and set(asked) >= {CEX, BOSS, SINK}   # all of B within B_SLICES polls
    for i in range(WT.BOT_NEW_COINS):
        muted = w._is_bot(CEX, f"m{i}")
    assert muted and CEX in w.state["muted"]


def test_family_tree_one_direction_ancestors_and_pruning(monkeypatch):
    """BOSS -> fa -> A (coin M1), BOSS -> fb -> B (coin M2), GRAND -> BOSS; a dead branch is pruned."""
    sol = 10 * 10 ** 9
    back = {"A": {"fa": sol}, "fa": {"BOSS": sol}, "B": {"fb": sol}, "fb": {"BOSS": sol}, "BOSS": {"GRAND": sol}}
    monkeypatch.setattr(D, "flows", graph_flows(back, {}))
    seeds = {"A": {"tokens": {"M1"}, "ts": 0}, "B": {"tokens": {"M2"}, "ts": 0}}
    d = D.deep_trace(FakeChain({}), seeds, max_hops=4, workers=1)
    roles = {"A": [["M1", "dev", 5.0]], "B": [["M2", "#3", None]]}
    trees = D.build_trees(d["nodes"], seeds, ["BOSS", "GRAND"], roles)
    kept = D.dedupe_trees(trees)
    assert len(kept) == 1 and kept[0]["a"] in ("BOSS", "GRAND") and kept[0]["n_coins"] == 2
    t = kept[0] if kept[0]["a"] == "BOSS" else kept[0]["c"][0]
    assert {c["a"] for c in t["c"]} == {"fa", "fb"} and t["c"][0]["c"][0]["coins"]


def test_alerts_are_pushed_by_level_and_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(WT, "NOTIFY_KINDS", {"ALL"})                      # every kind (owner default: CREATE only)
    sent = []
    w = WT.Watcher({"tokens": [], "tickers": {NEWMINT: "NEW"}}, tmp_path / "w.json", rpc=lambda m, p: [],
                   notify=lambda txt: sent.append(txt) or True, notify_levels=("strong", "high"))
    al = [{"level": "medium", "kind": "BUY", "mint": NEWMINT, "wallet": WALLET, "sig": "s"},
          {"level": "strong", "kind": "BUY", "mint": NEWMINT, "wallet": WALLET, "sig": "s", "n_wallets": 2, "age_h": 0.3}]
    w._send(al)
    assert len(sent) == 1 and "MẠNH" in sent[0] and "×2" in sent[0] and NEWMINT in sent[0] and "dexscreener" in sent[0]
    sent.clear()
    w._send([{"level": "high", "kind": "CREATE", "mint": NEWMINT, "wallet": WALLET, "sig": str(i)} for i in range(20)])
    assert len(sent) == 16 and "5 cảnh báo khác" in sent[-1] and w.status()["notified"] == 1 + 15
    assert w.status()["telegram"] is True


def test_telegram_only_for_creates_and_rug_makers_are_dropped(tmp_path):
    """Owner 2026-11-30: no Telegram for SOL moves / buys / sells, only when a followed wallet creates a coin; a wallet
    whose past coins were mostly create-and-rug (dev sold, <= 15 buyers) is dropped from the list, its create unsent."""
    import sqlite3
    assert WT.NOTIFY_KINDS == {"CREATE"}
    dbp = tmp_path / "t.db"
    db = sqlite3.connect(dbp)
    db.execute("CREATE TABLE nc_coin (mint TEXT, creator TEXT, t_create REAL, buyers INT, dev_sold INT)")
    db.execute("CREATE TABLE nc_signer (mint TEXT PRIMARY KEY, signer TEXT)")
    db.executemany("INSERT INTO nc_coin VALUES (?,?,?,?,?)", [("r1", "RUGGER", 1, 9, 1), ("r2", "RUGGER", 2, 10, 1),
                                                              ("r3", "RUGGER", 3, 80, 0), ("g1", "GOOD", 1, 200, 1),
                                                              ("g2", "GOOD", 2, 120, 0)])
    db.commit()
    db.close()
    sent = []
    w = WT.Watcher({"tokens": [], "tickers": {}}, tmp_path / "w.json", rpc=lambda m, p: [],
                   notify=lambda txt: sent.append(txt) or True, notify_levels=("vip", "vipstrong"))
    w.rug_dev = WT.rug_dev_check(dbp)
    w._send([{"level": "vip", "kind": k, "mint": NEWMINT, "wallet": WALLET, "sig": k, "sol": 9.0}
             for k in ("SOL_IN", "FUND", "SEND", "BUY", "SELL")] + [{"level": "vipstrong", "kind": "GROUPBUY",
                                                                     "mint": NEWMINT, "wallet": WALLET, "sig": "g"}])
    assert not sent
    w._send([{"level": "vip", "kind": "CREATE", "mint": "n1", "wallet": "GOOD", "sig": "c1"},
             {"level": "vip", "kind": "CREATE", "mint": "n2", "wallet": "RUGGER", "sig": "c2"}])
    assert len(sent) == 1 and "n1" in sent[0]
    assert set(w.state["vip"]["rug_devs"]) == {"RUGGER"} and "2/3" in w.state["vip"]["rug_devs"]["RUGGER"]["why"]
    sent.clear()                                                           # the group buys a coin: only a young one
    w._send([{"level": "vipstrong", "kind": "GROUPBUY", "mint": "young", "wallet": WALLET, "sig": "g1", "age_h": 0.2},
             {"level": "vipstrong", "kind": "GROUPBUY", "mint": "old", "wallet": WALLET, "sig": "g2", "age_h": 5.0},
             {"level": "vipstrong", "kind": "VIPSTRONG", "mint": "unknown", "wallet": WALLET, "sig": "g3"}])
    assert len(sent) == 1 and "young" in sent[0]


def test_priority_group_buys_are_sent_at_once_whatever_the_coin_age(tmp_path):
    """Owner 2026-12-02: the DEEP group (Ronnie's STANK -> MACCA -> DEEP chain): its buys / receives / creates go to
    Telegram at once, any coin age; its sells and SOL moves do not; other groups keep the CREATE-only rule."""
    assert "DEEP" in WT.NOTIFY_GROUPS and WT.GROUP_MIN_SOL == 1.0
    sent = []
    w = WT.Watcher({"tokens": [], "tickers": {}}, tmp_path / "w.json", rpc=lambda m, p: [],
                   notify=lambda txt: sent.append(txt) or True, notify_levels=("vip", "vipstrong"))
    deep = {"level": "vip", "wallet": WALLET, "grp": "group:DEEP", "sol": 1.5, "age_h": 900.0}
    w._send([{**deep, "kind": "BUY", "mint": "oldcoin", "sig": "b"}, {**deep, "kind": "SELL", "mint": "oldcoin", "sig": "s"},
             {**deep, "kind": "SOL_IN", "sig": "i"}, {**deep, "kind": "BUY", "mint": "x", "sig": "o", "grp": "group:STANK"}])
    assert len(sent) == 1 and "NHÓM DEEP" in sent[0] and "oldcoin" in sent[0]


def test_the_key_wallet_has_its_own_headline_and_its_exits_are_sent(tmp_path):
    """Owner 2026-12-16: 8rJB1pHY bought MACCA, DEEP and HACK before Ronnie's calls: buys AND sells, loud; its SOL moves
    and the sells of other group wallets stay quiet; a wallet it funds is not the key wallet."""
    key = "8rJB1pHYphPG9C4jiFh9Utd8RLYtUJWDTKgxpd9ooKNB"
    assert key in WT.KEY_WALLETS
    sent = []
    w = WT.Watcher({"tokens": [], "tickers": {}}, tmp_path / "w.json", rpc=lambda m, p: [],
                   notify=lambda txt: sent.append(txt) or True, notify_levels=("vip", "vipstrong"))
    a = {"level": "vip", "wallet": key, "grp": "group:DEEP", "sol": 5.0, "mint": "M1", "sig": "s"}
    w._send([{**a, "kind": "BUY"}])
    w._send([{**a, "kind": "SELL"}])
    w._send([{**a, "kind": "SEND", "to": WALLET}])
    assert [("VỪA MUA" in t, "ĐANG BÁN" in t, "CHUYỂN TOKEN" in t) for t in sent] == [
        (True, False, False), (False, True, False), (False, False, True)]
    assert "mẫu nhỏ" in sent[0] and "mẫu nhỏ" not in sent[1] and "NHÓM DEEP" not in sent[0]
    w._send([{**a, "kind": "FUND", "mint": None, "to": WALLET}, {**a, "kind": "SELL", "wallet": WALLET}])
    assert len(sent) == 3
    w._send([{**a, "kind": "BUY", "wallet": WALLET}])
    assert "NHÓM DEEP" in sent[3] and "RONNIE VỪA MUA" not in sent[3]


def test_no_notifier_without_telegram_env(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setenv("INSIDER_VIP", "0")                                 # no live websocket in a unit test
    svc = InsiderService(result_path=tmp_path / "r.json", key="")
    svc.result = {"tokens": [], "tickers": {}}
    monkeypatch.setattr(WT.Watcher, "run_forever", lambda self, stop, progress=print, every_s=0: None)
    assert svc.start_watch(tmp_path / "w.json") and svc.watcher.notify is None
    assert svc.status()["watch"]["telegram"] is False


def test_new_wallet_funded_then_buying_right_away_makes_a_strong_alert(tmp_path):
    """Group wallet funds a fresh wallet (seen in poll 2); the fresh wallet had ALREADY bought the new coin before
    poll 3 looked at it: the buy is still read (from the funding signature) and with the group's own buy -> STRONG."""
    sol = 10 ** 9
    txs = {"f1": wtx(WALLET, "f1", 1_500, transfer=(BOSS, 6 * sol)),
           "kb": wtx(BOSS, "kb", 1_550, NEWMINT, (0, 7), (6 * sol, sol)),
           "wb": wtx(WALLET, "wb", 1_560, NEWMINT, (0, 5), (9 * sol, sol))}
    rpc = FakeRpc({WALLET: [{"signature": "old"}]}, txs)
    w = watcher(tmp_path, rpc, wallets=(WALLET,))
    w.poll_once()                                                            # baseline
    rpc.sigs = {WALLET: [{"signature": "f1"}, {"signature": "old"}]}
    assert w.poll_once()[0]["kind"] == "FUND"
    rpc.sigs = {WALLET: [{"signature": "wb"}, {"signature": "f1"}, {"signature": "old"}],
                BOSS: [{"signature": "kb"}, {"signature": "f1"}]}             # BOSS bought before we looked at it
    al = w.poll_once()
    strong = [a for a in al if a["level"] == "strong"]
    assert {a["wallet"] for a in strong} == {WALLET, BOSS} and strong[0]["n_wallets"] == 2


# ---------------------------------------------------------------- paper $500 on STRONG alerts
from insiders import paper as PP  # noqa: E402


def test_paper_opens_once_per_strong_coin_and_values_at_the_marks():
    clock = {"t": 10_000.0}
    price = {"v": 1.0}                                                 # USDC per 1e6 raw tokens

    def quote(inp, out, amount):
        if inp == PP.USDC:
            return int(amount / price["v"])                           # tokens for $amount
        return int(amount * price["v"] * 0.95)                       # selling loses 5 % (impact)
    st = {}
    book = PP.PaperBook(st, usd=500, quote=quote, now=lambda: clock["t"])
    assert book.open({"level": "medium", "mint": NEWMINT}) is None   # only STRONG
    p = book.open({"level": "strong", "mint": NEWMINT, "n_wallets": 2})
    assert p["status"] == "open" and p["entry_value"] == round(500 * 0.95 - PP.FEE_USD, 2)
    assert book.open({"level": "strong", "mint": NEWMINT}) is None   # once per coin
    for dt, px in ((900, 2.0), (3600, 3.0), (6 * 3600, 0.5), (24 * 3600, 0.1)):
        clock["t"] = 10_000.0 + dt
        price["v"] = px
        book.update()
    m = p["marks"]
    assert m["15m"] == round(500 * 2 * 0.95 - 1, 2) and m["24h"] == round(500 * 0.1 * 0.95 - 1, 2)
    assert p["status"] == "closed"
    s = book.summary()
    assert s["positions"] == 1 and s["marks"]["1h"]["wins"] == 1 and s["marks"]["24h"]["avg_pct"] < 0


def test_paper_no_route_is_recorded_not_traded():
    book = PP.PaperBook({}, usd=500, quote=lambda i, o, a: None)
    assert book.open({"level": "strong", "mint": NEWMINT})["status"] == "no_route"
    assert book.summary()["positions"] == 0 and book.summary()["no_route"] == 1


def test_hold_confirmation_opens_the_paper_trade_and_flippers_do_not_count(tmp_path):
    """Two group wallets buy >= 4 SOL; 10 minutes later both still hold -> one MẠNH · ĐANG GIỮ alert + paper.
    A third wallet that sold half within 5 minutes is a flip: no confirmation from it, and a second flip mutes it."""
    sol = 10 ** 9
    clock = {"t": 2_000.0}
    txs = {"b1": wtx(WALLET, "b1", 1_990, NEWMINT, (0, 5), (12 * sol, 6 * sol)),
           "b2": wtx(CEX, "b2", 1_995, NEWMINT, (0, 9), (13 * sol, 8 * sol)),
           "b3": wtx(BOSS, "b3", 1_990, NEWMINT, (0, 10), (12 * sol, 6 * sol)),
           "x3": wtx(BOSS, "x3", 2_050, NEWMINT, (10, 2), (6 * sol, 14 * sol))}           # flips in 60 s
    rpc = FakeRpc({WALLET: [{"signature": "o1"}], CEX: [{"signature": "o2"}], BOSS: [{"signature": "o3"}]}, txs)
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": w} for w in (WALLET, CEX, BOSS)], "tickers": {}}
    w = WT.Watcher(r, tmp_path / "w.json", rpc=rpc, now=lambda: clock["t"], paper_quote=lambda i, o, a: a)
    w.poll_once()
    rpc.sigs = {WALLET: [{"signature": "b1"}, {"signature": "o1"}], CEX: [{"signature": "b2"}, {"signature": "o2"}],
                BOSS: [{"signature": "x3"}, {"signature": "b3"}, {"signature": "o3"}]}
    al = w.poll_once()
    assert not any(a["level"] == "hold" for a in al)                                # not 10 minutes yet
    assert w.status()["paper"]["summary"]["positions"] == 0
    ledger = w.state["coins"][NEWMINT]["wallets"]
    assert ledger[BOSS]["flip"] is True and ledger[BOSS]["half_s"] == 60
    clock["t"] = 2_000.0 + WT.HOLD_CONFIRM_S + 5
    rpc.sigs = {WALLET: [{"signature": "b1"}], CEX: [{"signature": "b2"}], BOSS: [{"signature": "x3"}]}
    al = w.poll_once()
    hold = [a for a in al if a["level"] == "hold"]
    assert len(hold) == 1 and hold[0]["n_wallets"] == 2 and set(hold[0]["holders"]) == {WALLET, CEX}
    assert w.status()["paper"]["summary"]["positions"] == 1
    assert not [a for a in w.poll_once() if a["level"] == "hold"]                   # once per coin
    w._ledger({"ts": 3_000, "kind": "BUY", "mint": "OTHERpump", "wallet": BOSS, "sol": 5.0, "tokens": 4}, "x")
    w._ledger({"ts": 3_030, "kind": "SELL", "mint": "OTHERpump", "wallet": BOSS, "sol": 6.0, "tokens": 4}, "x")
    assert BOSS in w.state["muted"]                                                 # second flip: muted


def test_wallet_styles_from_history():
    r = {"pnl": {"rows": [
        {"wallet": "F", "trades": [[0, "buy", 1, 10], [30, "sell", 2, 10]]},
        {"wallet": "H", "trades": [[0, "buy", 1, 10], [900, "sell", 2, 6]]},
        {"wallet": "H", "trades": [[0, "buy", 1, 10], [20, "sell", 2, 6]]}]}}
    st = WT.wallet_styles(r)
    assert st["F"]["style"] == "flip" and st["H"]["style"] == "hold" and st["H"]["positions"] == 2


def test_alerts_carry_name_links_age_and_busy_new_coins_are_not_missed(tmp_path):
    """RPC cannot date a busy coin (>= 1000 signatures): the creation time from DexScreener / Jupiter is used."""
    sol = 10 ** 9
    txs = {"b1": wtx(WALLET, "b1", 1_500, NEWMINT, (0, 5), (12 * sol, 6 * sol))}
    rpc = FakeRpc({WALLET: [{"signature": "old"}]}, txs, mint_sigs=1000)
    meta = lambda m: {"name": "Frog Coin", "symbol": "FROG", "mcap": 12345.0, "created_ts": 2_000 - 1_800,   # noqa: E731
                      "chart": "https://dexscreener.com/solana/pair1"}
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": WALLET}], "tickers": {}}
    w = WT.Watcher(r, tmp_path / "w.json", rpc=rpc, now=lambda: 2_000.0, meta=meta)
    w.poll_once()
    rpc.sigs = {WALLET: [{"signature": "b1"}, {"signature": "old"}]}
    a = w.poll_once()[0]
    assert a["symbol"] == "FROG" and a["age_h"] == 0.5 and a["mcap"] == 12345.0
    txt = WT.alert_text({**a, "level": "strong"})
    assert "$FROG" in txt and "Frog Coin" in txt and "pump.fun/coin/" + NEWMINT in txt and "pair1" in txt
    assert "0.5 giờ tuổi" in txt and "MC $12,345" in txt


def test_coin_meta_falls_back_to_jupiter():
    def get(url):
        if "dexscreener" in url:
            return []
        return [{"id": NEWMINT, "name": "Frog", "symbol": "FRG", "mcap": 9.0, "createdAt": "2026-10-10T22:33:50Z"}]
    m = WT.coin_meta(NEWMINT, get=get)
    assert m["symbol"] == "FRG" and m["src"] == "jupiter" and m["created_ts"] > 0
    assert WT.coin_meta(NEWMINT, get=lambda u: (_ for _ in ()).throw(OSError("down"))) == {}



def test_only_buys_of_at_least_min_sol_alert_but_every_trade_is_in_the_coin_tab(tmp_path):
    """A 1 SOL buy stays out of the alert list; the 6 SOL buy alerts and opens the coin tab, whose ledger then has
    both wallets' buys and the later sell."""
    sol = 10 ** 9
    txs = {"s1": wtx(CEX, "s1", 1_500, NEWMINT, (0, 3), (2 * sol, sol)),              # 1 SOL: no alert
           "b1": wtx(WALLET, "b1", 1_600, NEWMINT, (0, 5), (12 * sol, 6 * sol)),       # 6 SOL: alert
           "x1": wtx(WALLET, "x1", 1_700, NEWMINT, (5, 1), (6 * sol, 15 * sol)),       # sells for 9 SOL
           "f1": wtx(WALLET, "f1", 1_800, transfer=(BOSS, 2 * sol))}                   # 2 SOL fund: watched, hidden
    rpc = FakeRpc({WALLET: [{"signature": "old"}], CEX: [{"signature": "old2"}]}, txs)
    w = watcher(tmp_path, rpc)
    w.poll_once()
    rpc.sigs = {WALLET: [{"signature": s} for s in ("f1", "x1", "b1", "old")],
                CEX: [{"signature": "s1"}, {"signature": "old2"}]}
    al = w.poll_once()
    assert [(a["kind"], a["wallet"]) for a in al] == [("BUY", WALLET)]
    assert BOSS in w.wallets()                                                    # the 2 SOL wallet is still watched
    c = w.status()["coins"][0]
    assert c["mint"] == NEWMINT and c["n_wallets"] == 2 and c["buy_sol"] == 7.0 and c["sell_sol"] == 9.0
    me = next(x for x in c["wallets"] if x["wallet"] == WALLET)
    assert (me["n_buy"], me["n_sell"], me["tok_in"], me["tok_out"]) == (1, 1, 5, 4)


def test_received_tokens_are_valued_before_they_can_alert(tmp_path):
    sol = 10 ** 9
    txs = {"r1": wtx(WALLET, "r1", 1_500, NEWMINT, (0, 1000), (sol, sol))}           # tokens in, no SOL out
    rpc = FakeRpc({WALLET: [{"signature": "old"}]}, txs)
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": WALLET}], "tickers": {}}
    for value, alerted in ((3 * sol, False), (5 * sol, True)):
        w = WT.Watcher(r, tmp_path / f"w{value}.json", rpc=rpc, now=lambda: 2_000.0,
                       paper_quote=lambda i, o, a, v=value: v if o == WT.WSOL else a)
        rpc.sigs = {WALLET: [{"signature": "old"}]}
        w.poll_once()
        rpc.sigs = {WALLET: [{"signature": "r1"}, {"signature": "old"}]}
        al = w.poll_once()
        assert bool(al) is alerted and (not al or (al[0]["kind"] == "RECEIVE" and al[0]["sol"] == value / sol))



# ---------------------------------------------------------------- real-time special wallets (45 holders + successors)
from insiders import vip as VP  # noqa: E402


def vip_watcher(tmp_path, quote=None):
    r = {"tokens": [{"mint": MINT, "status": "ok", "deployer": CEX}], "tickers": {},
         "vip": {"holders": [{"wallet": WALLET, "profit_sol": 120.0, "coins": ["CR7"]}],
                 "successors": [{"wallet": SINK, "kind": "deposit", "sol": 500, "from": [WALLET]},
                                {"wallet": BOSS, "kind": "person", "sol": 300, "token_tx": 0, "from": [WALLET]}]}}
    w = WT.Watcher(r, tmp_path / "w.json", rpc=lambda m, p: [], now=lambda: 2_000.0, paper_quote=quote)
    return w, r


def test_vip_list_is_holders_plus_personal_successors(tmp_path):
    w, r = vip_watcher(tmp_path)
    lst = VP.vip_list(r)
    assert set(lst) == {WALLET, BOSS} and "held >= 10 min" in lst[WALLET]       # a deposit address is not followed
    assert WALLET in w.base and w.base[WALLET].startswith("special:")             # also polled as a fallback


def test_vip_pushes_every_trade_or_transfer_of_at_least_min_sol_and_adopts_new_wallets(tmp_path, monkeypatch):
    monkeypatch.setattr(WT, "NOTIFY_KINDS", {"ALL"})                      # every kind (owner default: CREATE only)
    sol = 10 ** 9
    sent = []
    w, r = vip_watcher(tmp_path)
    w.notify, w.notify_levels = (lambda txt: sent.append(txt) or True), {"vip"}
    fresh = "8xvHWupToGmcv5NoWek7J11LFGGJ7Nkx9Myp6n9LcSLH"
    txs = {"big": wtx(WALLET, "big", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol)),           # buys for 6 SOL
           "small": wtx(WALLET, "small", 1_910, NEWMINT, (0, 5), (3 * sol, 2 * sol)),         # 1 SOL: ignored
           "fund": wtx(WALLET, "fund", 1_920, transfer=(fresh, 9 * sol))}                       # 9 SOL to a person
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    assert vs.handle(WALLET, "big")[0]["kind"] == "BUY"
    assert vs.handle(WALLET, "small") == [] and vs.handle(WALLET, "big") == []                # dedup
    al = vs.handle(WALLET, "fund")
    assert al[0]["kind"] == "FUND" and al[0]["to"] == fresh and fresh in vs.wallets()        # followed from now on
    assert len(sent) == 2 and "VÍ ĐẶC BIỆT" in sent[0]
    assert {a["level"] for a in w.state["alerts"]} == {"vip"}


def test_vip_counts_sol_received():
    sol = 10 ** 9
    t = wtx(WALLET, "in", 1, transfer=(WALLET, 0))
    t["transaction"]["message"]["instructions"] = [{"parsed": {"type": "transfer", "info": {
        "source": CEX, "destination": WALLET, "lamports": 7 * sol}}}]
    assert VP.sol_in(t, WALLET) == (7.0, CEX)


class StreamOnce:
    """Confirms every subscription, pushes one notification for the first wallet, then the test stops it."""
    def __init__(self, stop, sig):
        self.stop, self.sig, self.out = stop, sig, []
        self.ids = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, m):
        self.ids.append(json.loads(m)["id"])

    async def recv(self):
        if self.ids:
            k = self.ids.pop(0)
            return json.dumps({"jsonrpc": "2.0", "id": k, "result": 100 + k})
        if self.sig:
            s, self.sig = self.sig, None
            return json.dumps({"params": {"subscription": 101, "result": {"value": {"signature": s, "err": None}}}})
        self.stop.set()
        raise ConnectionError("closed")


def test_vip_websocket_subscribes_and_handles_a_push(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"big": wtx(WALLET, "big", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol))}
    stop = threading.Event()
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], connect=lambda: StreamOnce(stop, "big"), now=lambda: 2_000.0)
    asyncio.run(vs.run(stop))
    assert vs.stat["subscribed"] == 2 and w.state["vip"]["events"] == 1
    assert w.state["alerts"][0]["wallet"] == WALLET and w.state["alerts"][0]["level"] == "vip"


# ---------------------------------------------------------------- balances of the special wallets
from insiders import portfolio as PO  # noqa: E402


def test_portfolio_keeps_only_holdings_worth_more_than_one_sol_and_groups_by_coin():
    good, junk, mid = "GoodMint1111", "JunkMint2222", "MidMint33333"

    def rpc(m, p):
        if m == "getBalance":
            return {"value": 3 * 10 ** 9}
        if p[1]["programId"] != PO.TOKEN_PROGRAMS[0]:
            return {"value": []}
        acc = lambda mint, amt: {"account": {"data": {"parsed": {"info": {"mint": mint, "tokenAmount": {"amount": "1", "uiAmountString": str(amt)}}}}}}  # noqa: E731
        return {"value": [acc(good, 1000), acc(junk, 5_000_000), acc(mid, 10)]}

    def get(url):
        if "price" in url:
            return {PO.SOL: {"usdPrice": 100.0}, good: {"usdPrice": 0.5}, mid: {"usdPrice": 5.0}}   # junk: no price
        return [{"baseToken": {"address": good, "symbol": "GOOD", "name": "Good"}, "url": "https://dexscreener.com/x"}]
    pf = PO.Portfolio(lambda: {WALLET: "held", CEX: "received"}, rpc, get=get, now=lambda: 1.0)
    v = pf.refresh()
    w = v["wallets"][0]
    assert w["sol"] == 3.0 and [t["symbol"] for t in w["tokens"]] == ["GOOD"]   # 500 $ = 5 SOL kept
    assert w["tokens"][0]["sol"] == 5.0 and w["dust"] == 2                         # junk (no price) + 50 $ (0.5 SOL)
    c = v["coins"][0]
    assert c["mint"] == good and c["n_holders"] == 2 and v["total_sol"] == 6.0
    assert junk in pf.prices.dead                                                  # not asked again for 6 h


def test_two_special_wallets_on_one_coin_fire_once_and_open_the_paper_trade(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path, quote=lambda i, o, a: a)
    txs = {"a": wtx(WALLET, "a", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol)),
           "b": wtx(BOSS, "b", 1_950, NEWMINT, (0, 7), (20 * sol, 12 * sol)),
           "c": wtx(BOSS, "c", 1_960, NEWMINT, (7, 9), (12 * sol, 5 * sol))}
    txs["d"] = wtx(TWIN, "d", 1_970, NEWMINT, (0, 5), (20 * sol, 14 * sol))
    r["vip"]["holders"].append({"wallet": TWIN, "profit_sol": 5.0, "coins": ["X"]})   # a second, unrelated holder
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    assert not [a for a in vs.handle(WALLET, "a") if a["level"] == "vipstrong"]
    # BOSS is WALLET's successor: the same person, one vote
    assert not [a for a in vs.handle(BOSS, "b") if a["level"] == "vipstrong"]
    strong = [a for a in vs.handle(TWIN, "d") if a["level"] == "vipstrong"]
    assert len(strong) == 1 and strong[0]["n_families"] == 2 and strong[0]["paper"] == "open"
    assert not [a for a in vs.handle(BOSS, "c") if a["level"] == "vipstrong"]    # once per coin
    assert w.status()["coins"][0]["mint"] == NEWMINT                               # the coin got its tab


# ---------------------------------------------------------------- early-signal board
from insiders import chart as CH  # noqa: E402


def test_new_wallet_funded_with_half_a_sol_is_followed_without_an_alert(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    fresh = "8xvHWupToGmcv5NoWek7J11LFGGJ7Nkx9Myp6n9LcSLH"
    txs = {"f": wtx(WALLET, "f", 1_900, transfer=(fresh, sol))}                    # 1 SOL: below the alert level
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs.get(p[0]), now=lambda: 2_000.0)
    vs.retry_sleep = False
    assert vs.handle(WALLET, "f") == [] and fresh in vs.wallets()


def test_board_lists_every_trade_with_supply_and_what_is_still_held(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"a": wtx(WALLET, "a", 1_900, NEWMINT, (0, 5_000_000), (20 * sol, 14 * sol)),
           "b": wtx(WALLET, "b", 1_960, NEWMINT, (5_000_000, 2_000_000), (14 * sol, 18 * sol))}

    def rpc(m, p):
        if m == "getTokenSupply":
            return {"value": {"uiAmountString": "1000000000", "decimals": 6}}
        return txs[p[0]]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    vs.handle(WALLET, "a")
    vs.handle(WALLET, "b")

    class PF:
        raw = {WALLET: (1.0, [(NEWMINT, 2.0)])}
        updated = 2_000.0
    w.portfolio = PF()
    b = w.board_view()[0]
    assert b["mint"] == NEWMINT and b["supply"] == {"ui": 1e9, "decimals": 6}
    me = b["wallets"][0]
    assert [x[1] for x in me["trades"]] == ["BUY", "SELL"] and me["trades"][0][2] == 6.0 and me["held_ui"] == 2.0


def test_charts_merge_curve_and_amm_candles_and_cache():
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("/pools?page=1"):
            return {"data": [
                {"attributes": {"address": "CURVE", "reserve_in_usd": "10"}, "relationships": {
                    "dex": {"data": {"id": "pump-fun"}}, "base_token": {"data": {"id": "solana_M"}}}},
                {"attributes": {"address": "AMM", "reserve_in_usd": "900"}, "relationships": {
                    "dex": {"data": {"id": "pumpswap"}}, "base_token": {"data": {"id": "solana_M"}}}}]}
        if "/CURVE/" in url:
            return {"data": {"attributes": {"ohlcv_list": [[60, 1, 2, 1, 2, 10], [120, 2, 3, 2, 3, 10]]}}}
        return {"data": {"attributes": {"ohlcv_list": [[120, 2, 4, 2, 4, 99], [180, 4, 5, 4, 5, 50]]}}}
    ch = CH.Charts(get=get, now=lambda: 1_000.0)
    d = ch.candles("M", created_ts=0)
    assert [c[0] for c in d["candles"]] == [60, 120, 180] and d["candles"][1][5] == 99   # overlap: larger volume
    n = len(calls)
    ch.candles("M", created_ts=0)
    assert len(calls) == n                                                          # cached



def test_board_hides_wallets_whose_buys_stay_under_the_threshold(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"big": wtx(WALLET, "big", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol)),       # 6 SOL
           "tiny": wtx(BOSS, "tiny", 1_910, NEWMINT, (0, 5), (2 * sol, int(1.7 * sol))),  # 0.3 SOL
           "dust": wtx(BOSS, "dust", 1_920, "OTHERpump", (0, 5), (2 * sol, int(1.9 * sol)))}

    def rpc(m, p):
        if m == "getTokenSupply":
            return {"value": {"uiAmountString": "1000000000", "decimals": 6}}
        return txs[p[0]]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    for s_ in ("big", "tiny", "dust"):
        vs.handle(WALLET if s_ == "big" else BOSS, s_)
    b = w.board_view()
    assert [c["mint"] for c in b] == [NEWMINT]                                     # the dust-only coin has no tab
    assert [x["wallet"] for x in b[0]["wallets"]] == [WALLET]                      # the 0.3 SOL buyer is hidden


# ---------------------------------------------------------------- expert review: P0 / P1 fixes
def test_strong_uses_chain_time_window_and_can_fire_again_a_day_later(tmp_path, monkeypatch):
    sol = 10 ** 9
    monkeypatch.setattr(VP, "STRONG_WINDOW_S", 900)
    w, r = vip_watcher(tmp_path)
    r["vip"]["holders"].append({"wallet": TWIN, "profit_sol": 5.0, "coins": ["X"]})
    buy = lambda who, s, ts: wtx(who, s, ts, NEWMINT, (0, 5), (20 * sol, 14 * sol))  # noqa: E731
    txs = {"a": buy(WALLET, "a", 10_000), "b": buy(TWIN, "b", 12_000),               # 33 min apart: not together
           "c": buy(WALLET, "c", 12_300),                                             # 5 min after b: together
           "d": buy(TWIN, "d", 12_300 + 86_400), "e": buy(WALLET, "e", 12_400 + 86_400)}
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 1.0)              # machine clock is irrelevant
    vs.retry_sleep = False
    lv = lambda s, who: [a for a in vs.handle(who, s) if a["level"] == "vipstrong"]  # noqa: E731
    assert not lv("a", WALLET) and not lv("b", TWIN)
    assert len(lv("c", WALLET)) == 1
    assert not lv("d", TWIN)
    assert len(lv("e", WALLET)) == 1                                                  # a day later: STRONG again


def test_sol_in_is_not_repeated_for_sale_proceeds_or_list_transfers(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)

    def recv(sig, src, tok=None):
        tx = wtx(WALLET, sig, 1_900, NEWMINT if tok else None, tok or (0, 0), (sol, 9 * sol))
        tx["transaction"]["message"]["instructions"].append(
            {"parsed": {"type": "transfer", "info": {"source": src, "destination": WALLET, "lamports": 8 * sol}}})
        return tx
    txs = {"sale": recv("sale", CEX, (5, 0)), "plain": recv("plain", CEX), "inner": recv("inner", BOSS)}
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    kinds = lambda s: [a["kind"] for a in vs.handle(WALLET, s)]  # noqa: E731
    assert "SOL_IN" not in kinds("sale")                  # the SELL already said it
    assert "SOL_IN" in kinds("plain")
    assert "SOL_IN" not in kinds("inner")                 # from a wallet of the list: an internal move


def test_children_are_capped_newest_first_and_expire(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    clock = [1_000.0]
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: clock[0])
    monkeypatch.setattr(VP, "MAX_CHILDREN", 1)
    vs._adopt(TWIN, WALLET, 2.0)
    clock[0] += 10
    vs._adopt(CEX, WALLET, 2.0)                           # full: the older child makes room
    assert set(vs.state["children"]) == {CEX} and set(vs.base) <= set(vs.wallets())
    clock[0] += VP.CHILD_TTL_S
    assert vs.prune_children() == [CEX] and set(vs.wallets()) == set(vs.base)


def test_websocket_survives_bad_messages_and_slow_transactions(tmp_path):
    w, r = vip_watcher(tmp_path)
    stop = threading.Event()
    done, sent = [], []
    msgs = ["{not json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": 11}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "error": {"code": -32000, "message": "busy"}})]

    def note(sig):
        return json.dumps({"method": "logsNotification", "params": {"subscription": 11,
                           "result": {"value": {"signature": sig, "err": None}}}})
    msgs += [note("slow"), note("fast")]

    class WS:
        async def send(self, s):
            sent.append(json.loads(s))

        async def recv(self):
            if msgs:
                return msgs.pop(0)
            if len(done) >= 2:
                stop.set()
            await asyncio.sleep(0.02)
            raise asyncio.TimeoutError

    class Ctx:
        async def __aenter__(self):
            return WS()

        async def __aexit__(self, *a):
            return False
    vs = VP.VipStream(w, r, connect=lambda: Ctx(), now=lambda: 2_000.0)

    def handle(addr, sig, *_):
        time.sleep(0.4 if sig == "slow" else 0)
        done.append(sig)
    vs.handle = handle
    asyncio.run(asyncio.wait_for(vs.run(stop), 10))
    assert done == ["fast", "slow"]                        # the slow fetch did not hold the fast one back
    assert vs.stat["bad_json"] == 1 and vs.stat["sub_errors"] == 1 and vs.stat["reconnects"] == 0
    subs = [m["params"][0]["mentions"][0] for m in sent if m["method"] == "logsSubscribe"]
    assert subs.count(BOSS) == 1 and BOSS in vs.ws_refused      # refused: polled from then on, never re-asked in a loop
    assert BOSS not in vs.ws_set()


def test_rpc_waits_retry_after_and_does_not_retry_final_errors():
    import urllib.error
    slept = []
    rpc = WT.Rpc(gap_s=0, sleep=slept.append)
    answers = [urllib.error.HTTPError("u", 429, "busy", {"Retry-After": "3"}, None), b'{"result": 7}']

    def op(req):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    rpc._open = op
    assert rpc("getSlot", []) == 7 and max(slept) >= 3
    assert rpc.gap_s == 0.1                                           # rate limited: slower from now on
    rpc._open = lambda req: b'{"result": 1}'
    for _ in range(WT.Rpc.RECOVER_EVERY * 12):
        rpc("getSlot", [])
    assert rpc.gap_s < 0.01                                          # quiet again: back toward the plan's pace
    calls = []
    rpc._open = lambda req: calls.append(1) or b'{"error": {"code": -32602, "message": "bad params"}}'
    with pytest.raises(RuntimeError):
        rpc("getSlot", [])
    assert len(calls) == 1                                 # a final answer is not asked again


def test_insider_modules_never_sign_or_send_transactions():
    import pathlib
    import re
    forbidden = re.compile(r"Keypair|solders|nacl\.signing|sendTransaction|sendRawTransaction|/swap/v1/swap\b|"
                           r"/swap-instructions|private_key|secret_key")
    for f in pathlib.Path(WT.__file__).parent.glob("*.py"):
        if f.name == "livebot.py":                       # the ONE real-money module (2026-11-27, the owner's request)
            continue
        assert not forbidden.search(f.read_text(encoding="utf-8")), f.name
    src = (pathlib.Path(WT.__file__).parent / "livebot.py").read_text(encoding="utf-8")
    assert '(os.environ.get("LIVEBOT_DRY") or "1") != "0"' in src           # dry-run unless the owner says otherwise
    site = (pathlib.Path(WT.__file__).parent / "site.py").read_text(encoding="utf-8")
    assert 'if os.environ.get("LIVEBOT") != "1":\n        return None' in site  # not even started without LIVEBOT=1


# ---------------------------------------------------------------- wallet quality per (wallet, coin)
from insiders import pairs as PR  # noqa: E402


def test_pair_win_needs_a_hold_and_a_profit_and_counts_unsold_positions():
    hold_win = [[0, "buy", 2.0, 100], [900, "sell", 3.0, 60], [2000, "sell", 1.0, 40]]
    flip = [[0, "buy", 2.0, 100], [60, "sell", 4.0, 100]]
    hold_loss = [[0, "buy", 2.0, 100], [900, "sell", 1.0, 100]]
    unsold = [[0, "buy", 2.0, 100]]
    assert PR.pair_result(hold_win, 5000)["win"] is True
    assert PR.pair_result(flip, 5000)["win"] is False                              # sold half within a minute
    assert PR.pair_result(hold_loss, 5000)["win"] is False                         # held, but lost
    u = PR.pair_result(unsold, 5000, mark_sol_per_token=0.05)
    assert u["unsold"] and u["hold_s"] == 5000 and u["win"] is True and u["pnl_mult"] == 2.5
    assert PR.pair_result(unsold, 5000)["win"] is False                            # no price: marked at zero
    free = PR.pair_result([[0, "in", 0, 100], [900, "sell", 1.0, 100]], 5000)
    assert free["cost"] == "transfer" and free["pnl_mult"] is None and free["win"] is True


def test_main_list_needs_two_winning_coins():
    def w(win):
        return {"win": win, "pnl_sol": 1.0}
    pairs = {("A", "m1"): w(True), ("A", "m2"): w(True), ("B", "m1"): w(True), ("B", "m3"): w(False),
             ("X", "m1"): w(True), ("X", "m2"): w(True)}
    main, watch, wins = PR.build_lists(pairs, exclude={"X"})
    assert main == {"A"} and watch == {"B"} and "X" not in wins
    s = PR.summary(pairs, main, watch, drop={"A"})
    assert s["main"] == 0 and s["watch"] == 1


# ---------------------------------------------------------------- shadow measurement of live signals
from insiders import shadow as SH  # noqa: E402


class Clock:
    def __init__(self, t=1_000.0):
        self.t = t

    def __call__(self):
        return self.t


def shadow(prices, sold=None):
    clk, state = Clock(), {}
    feed = {"p": prices}
    sh = SH.Shadow(state, prices=lambda ids: {m: {"usdPrice": feed["p"]} for m in ids} if feed["p"] else {},
                   now=clk, sold_half=sold or (lambda m, w: False))
    return sh, clk, feed


def test_shadow_one_single_signal_per_coin_and_day_later_wallets_join():
    sh, clk, feed = shadow(1.0)
    assert sh.signal("single", NEWMINT, WALLET, 1_000, 5.0, "main")["entry"] == 1.0
    assert sh.signal("single", NEWMINT, BOSS, 1_100, 6.0, "none") is None
    x = sh.s["signals"][0]
    assert [w["wallet"] for w in x["wallets"]] == [WALLET, BOSS] and x["tier"] == "main"
    assert sh.signal("strong", NEWMINT, BOSS, 1_100, 6.0, "main")["kind"] == "strong"   # its own record
    assert sh.signal("single", NEWMINT, BOSS, 1_000 + 90_000, 6.0, "none") is not None  # a day later: new


def test_shadow_waits_for_a_price_then_gives_up():
    sh, clk, feed = shadow(None)
    x = sh.signal("single", NEWMINT, WALLET, 1_000, 5.0, "watch")
    assert x["status"] == "wait_price"
    clk.t += 60
    feed["p"] = 2.0
    sh.tick()
    assert x["status"] == "live" and x["entry"] == 2.0 and x["entry_ts"] == clk.t     # the delay is real
    feed["p"] = None
    y = sh.signal("single", MINT, WALLET, 1_000, 5.0, "watch")
    clk.t += SH.NO_PRICE_GIVEUP_S + 1
    sh.tick()
    assert y["status"] == "no_price"


def run_path(path, sold=None):
    """Prices every 30 s along `path` (multiples of the entry); returns the record."""
    sh, clk, feed = shadow(1.0, sold)
    x = sh.signal("single", NEWMINT, WALLET, 1_000, 5.0, "main")
    for m in path:
        clk.t += 30
        feed["p"] = m
        sh.tick()
    return x, sh


def test_paper_takes_half_at_2x_then_trails():
    x, _ = run_path([1.5, 2.2, 3.0, 2.0])               # half at 2.2, peak 3.0, -33 % from the peak: out
    p = x["paper"]
    assert p["status"] == "closed" and p["exit"] == "trail" and p["half"]
    exp = (500 / 1.03) * (0.5 * 2.2 + 0.5 * 2.0) * 0.97 - 500
    assert abs(p["pnl_usd"] - round(exp, 2)) < 0.02
    assert x["max"]["15m"] == 3.0 and x["dip"] == 1.0


def test_paper_stop_time_wallet_exit_and_crash():
    assert run_path([0.9, 0.6])[0]["paper"]["exit"] == "stop"
    assert run_path([1.1] * 61)[0]["paper"]["exit"] == "time30"            # never 1.5x in 30 min
    assert run_path([1.6] * 121)[0]["paper"]["exit"] == "time60"
    assert run_path([1.2], sold=lambda m, w: True)[0]["paper"]["exit"] == "wallet_exit"
    assert run_path([1.8, 0.5])[0]["paper"]["exit"] == "crash"              # -72 % between two polls


def test_shadow_summary_counts_hits_with_intervals_and_without_the_best():
    sh, clk, feed = shadow(1.0)
    for i, peak in enumerate([3.0, 1.2, 2.5]):
        x = sh.signal("single", f"M{i}", WALLET, 1_000, 5.0, "main")
        x["max"].update({"1h": peak, "24h": peak})
        x["paper"].update(status="closed", pnl_usd=100.0 * (peak - 1.5), exit="trail")
    clk.t += 90_000
    row = next(r for r in sh.summary() if r["tier"] == "main")
    assert row["n"] == 3 and row["hit2x_24h"] == 2 and row["ci_24h"] == SH.wilson(2, 3)
    assert row["paper_usd"] == 220.0 and row["paper_usd_wo_best"] == 70.0         # 150 - 30 + 100; best (150) out
    assert SH.wilson(0, 0) is None


def test_vip_buy_records_a_shadow_signal_with_the_family_tier(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"a": wtx(BOSS, "a", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol))}
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    vs.tiers = {WALLET: "main"}                          # BOSS is WALLET's successor: inherits main
    w.shadow = SH.Shadow(w.state, prices=lambda ids: {m: {"usdPrice": 1.0} for m in ids}, now=lambda: 2_000.0,
                         lock=w.lock)
    vs.handle(BOSS, "a")
    x = w.state["shadow"]["signals"][0]
    assert x["kind"] == "single" and x["tier"] == "main" and x["wallets"][0]["family"] == WALLET
    assert w.status()["shadow"]["rows"][0]["mint"] == NEWMINT


# ---------------------------------------------------------------- dashboard data (display only)
def test_board_counts_independent_families_and_wallet_view(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    r["vip"]["holders"].append({"wallet": TWIN, "profit_sol": 5.0, "coins": ["X"]})
    r["pnl"] = {"rows": [{"wallet": WALLET, "mint": MINT, "status": "ok", "net_sol": 3.0, "spent_sol": 1.0,
                          "received_sol": 4.0, "trades": [[1, "buy", 1.0, 10], [900, "sell", 4.0, 10]]}]}
    txs = {"a": wtx(WALLET, "a", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol)),
           "b": wtx(BOSS, "b", 1_950, NEWMINT, (0, 7), (20 * sol, 12 * sol)),      # WALLET's successor: same family
           "c": wtx(TWIN, "c", 1_960, NEWMINT, (0, 7), (20 * sol, 12 * sol))}

    def rpc(m, p):
        if m == "getTokenSupply":
            return {"value": {"uiAmountString": "1000000000", "decimals": 6}}
        return txs[p[0]]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    for s_, who in (("a", WALLET), ("b", BOSS), ("c", TWIN)):
        vs.handle(who, s_)
    c = w.board_view()[0]
    assert len(c["wallets"]) == 3 and c["n_families"] == 2 and c["buy_sol"] == 6.0 + 8.0 + 8.0
    assert {x["family"] for x in c["wallets"]} == {WALLET, TWIN}
    d = w.wallet_view(WALLET)
    assert d["role"] == "holder" and d["successors"] == [BOSS] and d["coins"][0]["mint"] == NEWMINT
    assert d["history"][0]["net_sol"] == 3.0
    b = w.wallet_view(BOSS)
    assert b["role"] == "successor" and b["parent"] == WALLET and b["family"] == WALLET
    assert w.wallet_view("8bAVCeuQd9akudbotz4Ug3nv7e2KHVL2NTPtDaZLjvee") is None   # not followed: nothing returned
    st = w.status()
    assert st["config"]["min_sol"] == WT.MIN_SOL and st["config"]["max_wallets"] == VP.MAX_WALLETS
    assert set(st["sources"]) == {"stream", "poll"} and st["sources"]["stream"]["ok"] is False   # no balances / prices: off
    roles = {x["wallet"]: x["role"] for x in st["vip"]["list"]}
    assert roles[WALLET] == "holder" and roles[BOSS] == "successor"


def test_coin_view_lists_every_wallet_whatever_the_size(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"a": wtx(WALLET, "a", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol)),          # 6 SOL
           "b": wtx(BOSS, "b", 1_950, NEWMINT, (0, 7), (2 * sol, int(1.5 * sol))),       # 0.5 SOL: below the board
           "c": wtx(BOSS, "c", 1_990, NEWMINT, (7, 2), (int(1.5 * sol), 3 * sol))}       # sells 5 of 7 for 1.5 SOL

    def rpc(m, p):
        if m == "getTokenSupply":
            return {"value": {"uiAmountString": "1000000000", "decimals": 6}}
        return txs[p[0]]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    for s_, who in (("a", WALLET), ("b", BOSS), ("c", BOSS)):
        vs.handle(who, s_)
    assert [x["wallet"] for x in w.board_view()[0]["wallets"]] == [WALLET]          # the board hides the small one
    c = w.coin_view(NEWMINT)
    by = {x["wallet"]: x for x in c["wallets"]}
    assert set(by) == {WALLET, BOSS} and by[BOSS]["role"] == "successor"
    assert by[BOSS]["tok_in"] == 7 and by[BOSS]["tok_out"] == 5 and by[BOSS]["sell_sol"] == 1.5
    assert w.coin_view("Nope1111111111111111111111111111") is None


def test_shadow_price_error_clears_after_a_good_tick():
    sh, clk, feed = shadow(1.0)
    sh.signal("single", NEWMINT, WALLET, 1_000, 5.0, "main")
    good = sh.prices
    sh.prices = lambda ids: (_ for _ in ()).throw(OSError("down"))
    clk.t += 30
    sh.tick()
    assert sh.stat["error"] == "price: OSError"
    sh.prices = good
    clk.t += 30
    sh.tick()
    assert sh.stat["error"] is None and sh.stat["last"] == clk.t


# ---------------------------------------------------------------- pump.fun facts (dev, description, profile names)
from insiders import pumpinfo as PI  # noqa: E402


def test_pumpinfo_coin_user_metadata_and_caching():
    calls, metas = [], []
    clock = [1_000.0]

    def get(url):
        calls.append(url)
        if url.endswith("/coins-v2/" + NEWMINT):
            return {"mint": NEWMINT, "creator": BOSS, "name": "Demo", "symbol": "DEMO", "twitter": "https://x.com/demo",
                    "website": "javascript:alert(1)", "metadata_uri": "https://ipfs.io/ipfs/abc", "usd_market_cap": 90000.0,
                    "ath_market_cap": 250000.0, "created_timestamp": 1_000_000, "complete": False}
        if url.endswith("/users/" + BOSS):
            return {"username": "bossdev", "followers": 12, "x_username": "boss"}
        return None                                                          # 404: no profile / not a coin

    def get_meta(url):
        metas.append(url)
        return {"description": "  a demo coin  ", "telegram": "https://t.me/demo"}
    p = PI.PumpInfo(get=get, now=lambda: clock[0], get_meta=get_meta)
    c = p.coin(NEWMINT)
    assert c["creator"] == BOSS and c["description"] == "a demo coin" and c["telegram"] == "https://t.me/demo"
    assert c["website"] is None and c["twitter"] == "https://x.com/demo" and c["ath_mcap_usd"] == 250000.0
    assert p.user(BOSS) == {"username": "bossdev", "followers": 12, "x": "boss", "bio": None}
    assert p.user(WALLET) is None
    n = len(calls)
    p.coin(NEWMINT), p.user(BOSS), p.user(WALLET)
    assert len(calls) == n                                                   # cached, misses included
    clock[0] += PI.MISS_TTL_S + 1
    p.user(WALLET)
    assert len(calls) == n + 1                                               # a miss is asked again later


def test_pumpinfo_never_fetches_private_metadata_hosts():
    for bad in ("http://ipfs.io/x", "https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.5/meta",
                "https://metadata.internal/x", "https://[::1]/x", "https://intranet/x"):
        assert PI._public_https(bad) is None, bad
    assert PI._public_https("https://ipfs.io/ipfs/abc") == "https://ipfs.io/ipfs/abc"


def test_coin_view_adds_dev_and_profile_names(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"a": wtx(WALLET, "a", 1_900, NEWMINT, (0, 5), (20 * sol, 14 * sol))}

    def rpc(m, p):
        if m == "getTokenSupply":
            return {"value": {"uiAmountString": "1000000000", "decimals": 6}}
        return txs[p[0]]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    vs.handle(WALLET, "a")

    class P:
        def coin(self, m):
            return {"creator": BOSS, "description": "hi"}

        def user(self, a):
            return {"username": "u_" + a[:3]}
    w.pump = P()
    c = w.coin_view(NEWMINT)
    assert c["pump"]["description"] == "hi" and c["dev"]["wallet"] == BOSS and c["dev"]["listed"] is True
    assert c["dev"]["user"]["username"] == "u_" + BOSS[:3] and c["wallets"][0]["pump_user"]["username"] == "u_" + WALLET[:3]


def test_vip_mode_records_the_channels_old_coins_too(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)
    txs = {"a": wtx(WALLET, "a", 1_900, MINT, (0, 5), (3 * sol, 2 * sol))}           # MINT is one of the channel's coins
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    w.vip = vs
    w.mode = "broad"
    vs.handle(WALLET, "a")
    assert MINT not in w.state.get("coins", {})                                     # the broad watch skips it
    w.mode = "vip"
    vs.seen.clear()
    vs.handle(WALLET, "a")
    assert w.coin_view(MINT)["wallets"][0]["buy_sol"] == 1.0


# ---------------------------------------------------------------- tracing: poller, flows, payers, external groups
OUTSIDER = "7GSMwnWB5YWmCwQax4bzfeDMvSZEogp6TAehxrJddDyr"


def test_external_groups_join_the_list_with_their_role(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["external"] = [{"wallet": OUTSIDER, "group": "VALENTINO", "role": "ví gom (root)", "note": None}]
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: 2_000.0)
    assert vs.base[OUTSIDER].startswith("VALENTINO · ví gom")
    i = vs.info(OUTSIDER)
    assert i["role"] == "external" and i["group"] == "VALENTINO" and i["role_note"] == "ví gom (root)"
    assert vs.info(WALLET)["group"] == "INSIDERS"


def test_ws_set_takes_the_most_recently_active_and_skips_refused(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: 2_000.0)
    vs.state["last_seen"] = {BOSS: 1_900, WALLET: 1_000}
    assert vs.ws_set()[:2] == [BOSS, WALLET]
    monkeypatch.setattr(VP, "WS_MAX", 1)
    assert vs.ws_set() == [BOSS]
    vs.ws_refused.add(BOSS)
    assert vs.ws_set() == [WALLET]


def test_poller_baselines_then_handles_new_signatures_oldest_first(tmp_path):
    w, r = vip_watcher(tmp_path)
    handled = []
    pages = {WALLET: [[{"signature": "s1", "err": None}]],
             BOSS: [[{"signature": "b1", "err": None}]]}

    def rpc(m, p):
        return pages[p[0]][-1]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs.handle = lambda a, s, *_: handled.append((a, s))
    vs.subs = {7: BOSS}                                               # BOSS is live on the socket: not polled
    assert vs.poll_once() == 0 and handled == []                      # first round: positions only
    pages[WALLET].append([{"signature": "s4", "err": None}, {"signature": "s3", "err": {"x": 1}},
                          {"signature": "s2", "err": None}, {"signature": "s1", "err": None}])
    assert vs.poll_once() == 2 and handled == [(WALLET, "s2"), (WALLET, "s4")]   # failed tx skipped, oldest first
    assert vs.pstat["rounds"] == 2 and vs.pstat["wallets"] == 1


def test_continuous_scan_polls_every_wallet_and_switches_itself_off(tmp_path):
    w, r = vip_watcher(tmp_path)
    t = [2_000.0]
    asked = []

    def rpc(m, p):
        asked.append(p[0])
        return [{"signature": "x" + p[0][:4], "err": None}]
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: t[0])
    vs.subs = {7: BOSS}
    assert not vs.turbo() and vs.set_turbo(True) == 2_000.0 + VP.TURBO_MAX_S and vs.turbo()
    vs.poll_once()
    assert BOSS in asked and set(asked) == set(vs.wallets())         # live wallets too
    assert vs.status()["turbo"] is True
    t[0] += VP.TURBO_MAX_S + 1
    assert not vs.turbo()                                             # off by itself
    vs.set_turbo(True)
    vs.set_turbo(False)
    asked.clear()
    vs.poll_once()
    assert BOSS not in asked


def test_flows_record_who_paid_whom_and_payers_are_followed(tmp_path):
    sol = 10 ** 9
    w, r = vip_watcher(tmp_path)

    def recv(sig, src, lam):
        tx = wtx(WALLET, sig, 1_900, None, (0, 0), (sol, sol + lam))
        tx["transaction"]["message"]["instructions"].append(
            {"parsed": {"type": "transfer", "info": {"source": src, "destination": WALLET, "lamports": lam}}})
        return tx
    send_tok = wtx(WALLET, "t", 1_950, NEWMINT, (9, 4), (sol, sol))
    send_tok["meta"]["preTokenBalances"].append({"owner": TWIN, "mint": NEWMINT, "uiTokenAmount": {"amount": "0"}})
    send_tok["meta"]["postTokenBalances"].append({"owner": TWIN, "mint": NEWMINT, "uiTokenAmount": {"amount": "5"}})
    cheap = wtx(WALLET, "t2", 1_960, NEWMINT, (4, 3), (sol, sol))
    cheap["meta"]["preTokenBalances"].append({"owner": TWIN, "mint": NEWMINT, "uiTokenAmount": {"amount": "5"}})
    cheap["meta"]["postTokenBalances"].append({"owner": TWIN, "mint": NEWMINT, "uiTokenAmount": {"amount": "6"}})
    txs = {"in": recv("in", OUTSIDER, 2 * sol), "dust": recv("dust", CEX, sol // 10),
           "fund": wtx(WALLET, "fund", 1_920, transfer=(TWIN, sol)), "t": send_tok, "t2": cheap}
    w.state["supply"] = {NEWMINT: {"ui": 1e9, "decimals": 0}}
    w.meta = lambda m: {"symbol": "NEW", "name": "New coin", "price_usd": 20.0}
    vs = VP.VipStream(w, r, rpc=lambda m, p: txs[p[0]], now=lambda: 2_000.0)
    vs.retry_sleep = False
    for s_ in ("in", "dust", "fund", "t", "t2"):
        vs.handle(WALLET, s_)
    fl = {(f["sig"], f["dir"]): f for f in w.state["flows"]}
    assert fl[("in", "in")]["other"] == OUTSIDER and fl[("in", "in")]["sol"] == 2.0
    assert ("dust", "in") not in fl                                   # 0.1 SOL: below FLOW_MIN_SOL
    assert fl[("fund", "out")]["other"] == TWIN and fl[("fund", "out")]["sol"] == 1.0
    assert fl[("t", "out")]["other"] == TWIN and fl[("t", "out")]["mint"] == NEWMINT and fl[("t", "out")]["tokens"] == 5
    assert fl[("t", "out")]["usd"] == 100.0 and fl[("t", "out")]["symbol"] == "NEW"   # 5 tokens at $20
    assert ("t2", "out") not in fl                                    # 1 token = $20: below TOKEN_FLOW_MIN_USD
    kids = vs.state["children"]
    assert kids[OUTSIDER]["dir"] == "in" and kids[OUTSIDER]["parent"] == WALLET     # the payer is followed now
    assert kids[TWIN]["dir"] == "out"
    st = w.status()
    assert st["flows"][0]["sig"] in {"t", "fund", "in"} and isinstance(st["bots"], list)


def test_a_wallet_trading_many_coins_a_day_is_a_bot(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    monkeypatch.setattr(WT, "BOT_COINS_24H", 3)
    w.state["coins"] = {f"M{i}": {"wallets": {BOSS: {"last_ts": 1_990}, **({WALLET: {"last_ts": 1_990}} if i == 0 else {})}}
                        for i in range(3)}
    assert w.bots() == [BOSS]


def test_one_external_project_is_one_family(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["external"] = [{"wallet": OUTSIDER, "group": "VALENTINO", "role": "bundle"},
                            {"wallet": TWIN, "group": "VALENTINO", "role": "bundle"}]
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: 2_000.0)
    assert vs.family(OUTSIDER) == vs.family(TWIN) == "group:VALENTINO"
    vs.state["children"][CEX] = {"parent": TWIN, "since": 2_000.0, "sol": 1.0}
    assert vs.family(CEX) == "group:VALENTINO"                         # its linked wallets too
    assert vs.family(WALLET) == WALLET


def test_keys_never_reach_a_status_line():
    s = VP.redact("InvalidURI: wss://mainnet.helius-rpc.com/?api-key=SECRET-1234&x=1 isn't valid")
    assert "SECRET" not in s and "api-key=REDACTED" in s


def test_bots_do_not_take_the_live_slots_and_quiet_wallets_are_polled_less(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 100_000.0)
    vs.state["last_seen"] = {BOSS: 99_000, WALLET: 50_000}
    monkeypatch.setattr(w, "bots", lambda: [BOSS])
    assert vs.ws_set()[0] == WALLET                                    # the bot is most active but goes last
    asked = []
    vs.subs = {}
    vs.state["poll_last"] = {WALLET: "x", BOSS: "y"}
    vs.pstat["rounds"] = 1                                             # not a full round
    vs.poll_once(rpc=lambda m, p: asked.append(p[0]) or [])
    assert asked == [BOSS]                                             # WALLET silent for > 6 h: skipped this round
    vs.pstat["rounds"] = VP.QUIET_EVERY
    asked.clear()
    vs.poll_once(rpc=lambda m, p: asked.append(p[0]) or [])
    assert set(asked) == {WALLET, BOSS}


def test_wallets_funded_by_a_bot_are_not_followed(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: 2_000.0)
    monkeypatch.setattr(w, "bots", lambda: [WALLET])
    vs._adopt(TWIN, WALLET, 2.0)
    assert TWIN not in vs.state["children"]
    vs._adopt(TWIN, BOSS, 2.0)
    assert vs.state["children"][TWIN]["parent"] == BOSS
    vs.state["children"][CEX] = {"parent": WALLET, "since": 2_000.0, "sol": 1.0}
    assert vs.prune_children() == []                                  # a listed wallet flagged for a day keeps its links
    vs.state["children"][SINK] = {"parent": TWIN, "since": 2_000.0, "sol": 1.0}
    monkeypatch.setattr(w, "bots", lambda: [TWIN])
    assert set(vs.prune_children()) == {TWIN, SINK}                   # an adopted bot and its fresh wallets leave


# ---------------------------------------------------------------- parents / children: found, followed, bots removed
def test_a_busy_wallet_is_not_followed_and_never_asked_again(tmp_path):
    w, r = vip_watcher(tmp_path)
    calls = []

    def rpc(m, p):
        calls.append(p[0])
        return [{"signature": f"s{i}", "blockTime": 1_990} for i in range(VP.BOT_TX_48H)]   # 100 tx in 10 s
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: 2_000.0)
    vs._adopt(TWIN, WALLET, 2.0)
    assert TWIN not in vs.state["children"] and vs.state["removed"][TWIN]["reason"].startswith("bot")
    vs._adopt(TWIN, WALLET, 2.0)
    assert calls == [TWIN]                                             # remembered: not checked again


def test_a_linked_wallet_that_turns_bot_is_dropped(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    vs._adopt(TWIN, WALLET, 2.0, direction="in")
    assert vs.state["children"][TWIN]["dir"] == "in" and "ví cha" in vs.wallets()[TWIN]
    monkeypatch.setattr(w, "bots", lambda: [TWIN])
    assert vs.prune_children() == [TWIN] and TWIN not in vs.wallets()
    assert vs.status()["removed"][0]["wallet"] == TWIN
    monkeypatch.setattr(w, "bots", lambda: [])
    vs._adopt(TWIN, WALLET, 2.0)
    assert TWIN not in vs.state["children"]                           # a known bot never comes back


def test_history_links_are_seeded_and_active_ones_stay(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["linked"] = [{"wallet": TWIN, "parent": WALLET, "dir": "in", "sol": 5.0}]
    clock = [1_000.0]
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: clock[0])
    assert TWIN in vs.wallets() and vs.info(TWIN)["dir"] == "in"
    clock[0] += 10 * VP.CHILD_TTL_S                                   # a history link never expires
    assert vs.prune_children() == [] and TWIN in vs.wallets()
    vs._adopt(CEX, WALLET, 2.0)                                       # a live adoption stays while it moves
    clock[0] += VP.CHILD_TTL_S - 10
    vs.state["last_seen"] = {CEX: clock[0]}
    clock[0] += 20
    assert CEX in vs.wallets()
    clock[0] += VP.CHILD_TTL_S
    assert vs.prune_children() == [CEX] and vs.state["removed"][CEX]["reason"].startswith("hết hạn")


def test_wallets_dropped_for_going_quiet_come_back(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["linked"] = [{"wallet": TWIN, "parent": WALLET, "dir": "in", "sol": 5.0}]
    w.state["vip"] = {"children": {}, "events": 0, "removed": {
        TWIN: {"reason": "hết hạn (7 ngày không hoạt động)", "ts": 1.0, "parent": WALLET},
        CEX: {"reason": "hết hạn (7 ngày không hoạt động)", "ts": 1.0, "parent": WALLET},
        SINK: {"reason": "bot (giao dịch rất nhiều coin mỗi ngày)", "ts": 1.0, "parent": WALLET}}}
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    assert TWIN in vs.wallets() and vs.state["children"][TWIN]["seed"] and vs.info(TWIN)["dir"] == "in"
    assert CEX in vs.wallets() and SINK not in vs.wallets() and set(vs.state["removed"]) == {SINK}


def test_a_wallet_leaving_never_takes_its_descendants_along(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    r["vip"]["external"] = [{"wallet": OUTSIDER, "group": "DEPTH", "role": "root"}]
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0, focus="DEPTH")
    kids = vs.state["children"]
    kids[TWIN] = {"parent": OUTSIDER, "since": 2_000.0, "sol": 1.0}
    kids[CEX] = {"parent": TWIN, "since": 2_000.0, "sol": 1.0}
    kids[SINK] = {"parent": CEX, "since": 2_000.0, "sol": 1.0}
    monkeypatch.setattr(w, "bots", lambda: [TWIN])
    assert set(vs.prune_children()) == {TWIN, CEX}                    # the bot and its direct child
    assert kids[SINK]["parent"] == OUTSIDER and vs.group(SINK).endswith("DEPTH")
    monkeypatch.setattr(w, "bots", lambda: [])
    kids[TWIN] = {"parent": "gone-wallet", "since": 2_000.0, "sol": 1.0}
    assert vs.prune_children() == [] and TWIN in vs.wallets()         # a lost chain is not "another group"


def test_the_cap_keeps_history_links_and_drops_the_longest_quiet_adoption(tmp_path, monkeypatch):
    w, r = vip_watcher(tmp_path)
    r["vip"]["linked"] = [{"wallet": TWIN, "parent": WALLET, "dir": "in", "sol": 5.0}]
    clock = [1_000.0]
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: clock[0])
    monkeypatch.setattr(VP, "MAX_CHILDREN", 3)
    vs._adopt(CEX, WALLET, 2.0)
    clock[0] += 10
    quiet = "GuBsW6Gfj4GsJt1fXngR81B4fnDD8WQ3gw37o8qJrjUj"
    vs._adopt(quiet, WALLET, 2.0)
    vs.state["last_seen"] = {CEX: clock[0] + 5}                        # the older one moved since
    clock[0] += 10
    vs._adopt(OUTSIDER, WALLET, 2.0)
    assert set(vs.state["children"]) == {TWIN, CEX, OUTSIDER} and vs.state["removed"][quiet]["reason"] == "hết chỗ"


def test_wallets_lost_to_the_cascade_come_back_once(tmp_path):
    w, r = vip_watcher(tmp_path)
    w.state["vip"] = {"children": {}, "events": 0, "removed": {
        TWIN: {"reason": "ngoài nhóm đang tập trung", "ts": 1.0, "parent": WALLET},
        CEX: {"reason": "ví nguồn là bot", "ts": 2.0, "parent": WALLET},
        SINK: {"reason": "bot (giao dịch rất nhiều coin mỗi ngày)", "ts": 3.0, "parent": WALLET}}}
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    assert {TWIN, CEX} <= set(vs.wallets()) and SINK not in vs.wallets()
    assert "None" not in vs.wallets()[TWIN]
    vs._remove(TWIN, "ngoài nhóm đang tập trung", WALLET)
    del vs.state["children"][TWIN]
    vs2 = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    assert TWIN not in vs2.wallets()                                  # one-off


def test_only_parents_and_children_holding_enough_sol_are_followed(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["linked"] = [{"wallet": TWIN, "parent": WALLET, "dir": "in", "sol": 5.0}]
    clock = [2_000.0]
    bal = {TWIN: 0.4, CEX: 40.0}                                       # threshold: CHILD_MIN_SOL (1 SOL)
    calls = []

    def rpc(m, p):
        if m == "getMultipleAccounts":
            calls.append(len(p[0]))
            return {"value": [{"lamports": int(bal.get(a, 0) * 1e9)} if a in bal else None for a in p[0]]}
        return []
    vs = VP.VipStream(w, r, rpc=rpc, now=lambda: clock[0])
    vs._adopt(CEX, WALLET, 1.0)
    assert {TWIN, CEX} <= set(vs.wallets())                          # not read yet: followed
    assert vs.refresh_balances(force=True) == 1 and vs.ws_dirty
    assert TWIN not in vs.wallets() and CEX in vs.wallets() and set(vs.base) <= set(vs.wallets())
    assert TWIN in vs.state["children"] and vs.status()["parked"] == 1  # kept, just not followed
    add, drop = vs.ws_diff({TWIN, WALLET}, set())
    assert TWIN in drop and CEX in add and WALLET not in add
    bal[TWIN] = 9.0
    assert vs.refresh_balances() == 0                                  # not due yet
    clock[0] += VP.BAL_EVERY_S
    assert vs.refresh_balances() == 1 and TWIN in vs.wallets()        # funded again: back


def test_a_coin_created_on_any_launchpad_is_a_create():
    sol = 10 ** 9
    tx = wtx(WALLET, "mk", 1, NEWMINT, (0, 5), (2 * sol, sol))
    tx["meta"]["innerInstructions"] = [{"instructions": [{"parsed": {"type": "initializeMint2", "info": {"mint": NEWMINT}}}]}]
    assert WT.analyse(tx, WALLET)[0]["kind"] == "CREATE"
    bare = wtx(WALLET, "mk2", 1, transfer=None)                       # created, no dev buy
    bare["meta"]["innerInstructions"] = [{"instructions": [{"parsed": {"type": "initializeMint", "info": {"mint": NEWMINT}}}]}]
    bare["meta"]["postTokenBalances"] = [{"owner": "someone", "mint": NEWMINT, "uiTokenAmount": {"amount": "9"}}]
    assert [(e["kind"], e["mint"]) for e in WT.analyse(bare, WALLET)] == [("CREATE", NEWMINT)]
    other = wtx(BOSS, "mk3", 1, NEWMINT, (0, 5), (2 * sol, sol))      # BOSS signs; WALLET only receives
    other["meta"]["innerInstructions"] = tx["meta"]["innerInstructions"]
    other["meta"]["postTokenBalances"].append({"owner": WALLET, "mint": NEWMINT, "uiTokenAmount": {"amount": "3"}})
    assert all(e["kind"] != "CREATE" for e in WT.analyse(other, WALLET))


def _stank(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["external"] = [{"wallet": a, "group": "STANK", "role": "launch"} for a in (OUTSIDER, TWIN, CEX)]
    w.meta = lambda m: {"symbol": "NEW", "name": "New coin", "price_usd": 100.0}
    w.state["supply"] = {NEWMINT: {"ui": 1e9, "decimals": 0}}
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0, focus="STANK")
    return w, vs


def test_three_wallets_of_a_watched_group_buying_one_coin_alert_once(tmp_path):
    w, vs = _stank(tmp_path)
    for i, a in enumerate((OUTSIDER, TWIN)):
        w._ledger({"ts": 1_000 + i, "sig": f"b{i}", "wallet": a, "kind": "BUY", "mint": NEWMINT, "sol": 1.0, "tokens": 5}, "x")
    ev = {"ts": 1_300, "sig": "b2", "wallet": CEX, "kind": "BUY", "mint": NEWMINT, "sol": 2.0, "tokens": 5}
    w._ledger(ev, "x")
    a = vs._group_buy(ev, "x")
    assert a["kind"] == "GROUPBUY" and a["group"] == "STANK" and a["n_wallets"] == 3 and a["sol"] == 4.0
    assert a["level"] == "vipstrong" and w.state["coins"][NEWMINT]["strong"]
    assert vs._group_buy(ev, "x") is None                              # once
    late = {"ts": 1_300 + VP.COHORT_WINDOW_S + 400, "sig": "b3", "wallet": OUTSIDER, "kind": "BUY", "mint": "M2", "sol": 1.0, "tokens": 1}
    w._ledger(late, "x")
    assert vs._group_buy(late, "x") is None                            # one wallet on M2


def test_buy_then_move_away_alerts_and_follows_the_store(tmp_path):
    w, vs = _stank(tmp_path)
    w._ledger({"ts": 1_000, "sig": "buy", "wallet": OUTSIDER, "kind": "BUY", "mint": NEWMINT, "sol": 1.0, "tokens": 10}, "x")
    tx = wtx(OUTSIDER, "mv", 1_200, NEWMINT, (10, 0), (10 ** 9, 10 ** 9))
    store = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
    tx["meta"]["preTokenBalances"].append({"owner": store, "mint": NEWMINT, "uiTokenAmount": {"amount": "0"}})
    tx["meta"]["postTokenBalances"].append({"owner": store, "mint": NEWMINT, "uiTokenAmount": {"amount": "10"}})
    ev = {"ts": 1_200, "sig": "mv", "wallet": OUTSIDER, "kind": "SEND", "mint": NEWMINT, "sol": 0, "tokens": 10}
    vs.sol_usd = 200.0
    a = vs._buy_send(tx, ev, "x")
    assert a["kind"] == "BUYSEND" and a["to"] == store and a["usd"] == 1000.0 and a["sol"] == 5.0
    kid = vs.state["children"][store]
    assert kid["store"] == NEWMINT and kid["parent"] == OUTSIDER
    kid["bal"] = 0.0
    assert store in vs.wallets() and "ví cất token" in vs.wallets()[store]   # followed whatever its SOL
    cheap = {**ev, "tokens": 1, "sig": "mv2"}
    assert vs._buy_send(tx, cheap, "x") is None                        # $100 < BUYSEND_MIN_USD
    w2, vs2 = _stank(tmp_path / "b")
    assert vs2._buy_send(tx, ev, "x") is None                          # nothing bought before


# ---------------------------------------------------------------- coin buys priced at what the wallet paid
def pool_tx(wallet, sig, mint, tok, sol_wallet, curve_sol, extra_mint=None, create=False):
    """A swap against a curve account (off-curve PDA) holding the coin and the SOL side."""
    tx = wtx(wallet, sig, 1_900, mint, tok, sol_wallet, create=create)
    keys = tx["transaction"]["message"]["accountKeys"]
    keys.append({"pubkey": PDA})
    tx["meta"]["preBalances"].append(curve_sol[0])
    tx["meta"]["postBalances"].append(curve_sol[1])
    tx["meta"]["preTokenBalances"].append({"owner": PDA, "mint": mint, "uiTokenAmount": {"amount": str(10 ** 12)}})
    tx["meta"]["postTokenBalances"].append({"owner": PDA, "mint": mint, "uiTokenAmount": {"amount": str(10 ** 12 - (tok[1] - tok[0]))}})
    if extra_mint:
        tx["meta"]["preTokenBalances"].append({"owner": wallet, "mint": extra_mint, "uiTokenAmount": {"amount": "0"}})
        tx["meta"]["postTokenBalances"].append({"owner": wallet, "mint": extra_mint, "uiTokenAmount": {"amount": "7"}})
    return tx


def test_a_one_coin_buy_is_priced_at_what_the_wallet_paid():
    sol = 10 ** 9
    # the curve got 0.985 SOL, the wallet paid 1.002 (fees): 1.002 is the buy, not 0.985 (which fell below 1 SOL)
    tx = pool_tx(WALLET, "b", NEWMINT, (0, 500), (5 * sol, 5 * sol - 1_002_000_000), (10 * sol, 10 * sol + 985_000_000))
    ev = [e for e in WT.analyse(tx, WALLET) if e["mint"] == NEWMINT][0]
    assert ev["kind"] == "BUY" and ev["sol"] == 1.002
    # the wallet also paid someone 5 SOL in the same transaction: the pool side stays
    tx2 = pool_tx(WALLET, "c", NEWMINT, (0, 500), (10 * sol, 10 * sol - 6_002_000_000), (10 * sol, 10 * sol + 985_000_000))
    assert [e for e in WT.analyse(tx2, WALLET) if e["mint"] == NEWMINT][0]["sol"] == 0.985


def test_the_dev_buy_inside_a_create_counts():
    sol = 10 ** 9
    tx = pool_tx(WALLET, "k", NEWMINT, (0, 900), (10 * sol, 10 * sol - 4_053_000_000), (0, 1_000_000), create=True)
    ev = [e for e in WT.analyse(tx, WALLET) if e["mint"] == NEWMINT][0]
    assert ev["kind"] == "CREATE" and ev["sol"] == round(4.053 - WT.CREATE_COST_SOL, 3)


def test_sol_price_for_dollars_is_kept_fresh_and_survives_failures(tmp_path):
    w, r = vip_watcher(tmp_path)
    clock = [1_000.0]
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: clock[0])
    assert vs.refresh_sol_usd(get=lambda: {WT.WSOL: {"usdPrice": 151.25}}) == 151.25
    assert vs.refresh_sol_usd(get=lambda: {WT.WSOL: {"usdPrice": 999}}) == 151.25        # cached for a minute
    clock[0] += VP.SOL_USD_EVERY_S + 1
    assert vs.refresh_sol_usd(get=lambda: (_ for _ in ()).throw(OSError("down"))) == 151.25   # kept on failure
    assert vs.status()["sol_usd"] == 151.25


# ---------------------------------------------------------------- dev track record (balance, coins, rugs, first hour)
from insiders import devstats as DV  # noqa: E402


def test_created_coins_reads_pump_creates_paid_by_the_dev():
    page = [{"type": "CREATE", "feePayer": BOSS, "timestamp": 300,
             "instructions": [{"programId": DV.PUMP_PROGRAM, "accounts": [NEWMINT, "x"]}]},
            {"type": "CREATE", "feePayer": BOSS, "timestamp": 200, "instructions": [],
             "tokenTransfers": [{"mint": MINT}]},
            {"type": "CREATE", "feePayer": WALLET, "timestamp": 100,                          # someone else paid
             "instructions": [{"programId": DV.PUMP_PROGRAM, "accounts": ["Other1111"]}]},
            {"type": "SWAP", "feePayer": BOSS, "timestamp": 50}]
    assert DV.created_coins(page, BOSS) == [(NEWMINT, 300.0), (MINT, 200.0)]


def test_first_hour_compares_the_launch_with_one_hour_later():
    c = [[1_000, 4e-6, 5e-6, 4e-6, 4.5e-6, 1], [2_000, 4.5e-6, 2e-5, 4e-6, 1.2e-5, 1], [5_000, 9e-6, 9e-6, 9e-6, 9e-6, 1]]
    fh = DV.first_hour(c, 990)
    assert fh["start"] == 4e-6 and fh["h1"] == 1.2e-5 and fh["mult_1h"] == 3.0 and fh["peak_mult_1h"] == 5.0
    assert DV.first_hour(c[2:], 990) is None                                          # no candle near the launch


def test_dev_stats_count_rugs_and_first_hour_winners():
    page = [{"type": "CREATE", "feePayer": BOSS, "timestamp": 1_000 + i,
             "instructions": [{"programId": DV.PUMP_PROGRAM, "accounts": [f"Mint{i}pump"]}]} for i in range(3)]
    mc = {"Mint0pump": (3_000, 9_000), "Mint1pump": (60_000, 80_000), "Mint2pump": (20_000, 400_000)}

    class P:
        def coin(self, m):
            return {"mcap_usd": mc[m][0], "ath_mcap_usd": mc[m][1], "complete": m == "Mint1pump", "symbol": m[:5]}

    def get(url):
        if "helius" in url:
            return page
        if "/pools?" in url:
            return {"data": [{"attributes": {"address": "P" + url.split("/tokens/")[1][:5]},
                              "relationships": {"dex": {"data": {"id": "pump-fun"}}}}]}
        k = url.split("/pools/P")[1][:5]
        mult = {"Mint0": 0.5, "Mint1": 3.0, "Mint2": 2.0}[k]
        t = 1_000
        return {"data": {"attributes": {"ohlcv_list": [[t, 1e-6, 1e-6, 1e-6, 1e-6, 1], [t + 3000, 1e-6, 1e-6, 1e-6, mult * 1e-6, 1]]}}}
    ds = DV.DevStats("k", lambda m, p: {"value": 3 * 10 ** 9}, P(), get=get, now=lambda: 100_000.0, sleep=lambda s: None)
    assert ds.stats(BOSS) == {"pending": True} and ds.todo == [BOSS]
    s = ds.compute(BOSS)
    assert s["balance_sol"] == 3.0 and s["created"] == 3 and s["judged"] == 3
    assert s["dead"] == 2                                     # under $5K, and 5 % of its peak
    assert s["graduated"] == 1 and s["hour_n"] == 3 and s["up2x_1h"] == 2 and s["median_1h"] == 2.0
    assert set(ds.coins) == {"Mint0pump", "Mint1pump", "Mint2pump"}                  # first hours over: kept


def test_focus_follows_only_the_chosen_groups(tmp_path):
    w, r = vip_watcher(tmp_path)
    r["vip"]["external"] = [{"wallet": OUTSIDER, "group": "DEPTH", "role": "root"},
                            {"wallet": TWIN, "group": "VALENTINO", "role": "bundle"}]
    r["vip"]["linked"] = [{"wallet": CEX, "parent": OUTSIDER, "dir": "in", "sol": 2.0},
                          {"wallet": SINK, "parent": WALLET, "dir": "out", "sol": 2.0}]
    vs = VP.VipStream(w, r, rpc=lambda m, p: None, now=lambda: 2_000.0, focus="DEPTH")
    assert set(vs.base) == {OUTSIDER} and set(vs.wallets()) == {OUTSIDER, CEX}       # SINK's parent is outside
    assert set(VP.vip_list(r, ["DEPTH", "INSIDERS"])) == {OUTSIDER, WALLET, BOSS}
    assert set(VP.vip_list(r, ["ALL"])) == set(VP.vip_list(r)) == {WALLET, BOSS, OUTSIDER, TWIN}
    assert vs.status()["focus"] == ["DEPTH"]
    vs.state["children"][TWIN] = {"parent": WALLET, "since": 2_000.0, "sol": 1.0}     # an INSIDERS wallet's child
    vs.state["children"][SINK] = {"parent": CEX, "since": 2_000.0, "sol": 1.0}       # a DEPTH grandchild
    assert vs.prune_children() == [TWIN] and SINK in vs.wallets()
    assert vs.state["removed"][TWIN]["reason"] == "ngoài nhóm đang tập trung"


# ---------------------------------------------------------------- from kol-radar #1 (parent loop -> 502)
def _parent_cycle(kids, start):
    seen = set()
    w = start
    while w in kids and w not in seen:
        seen.add(w)
        nxt = (kids.get(w) or {}).get("parent")
        if nxt in seen:
            return True
        w = nxt
    return False


def test_readopt_under_own_child_does_not_loop(tmp_path):
    """7 days after A is funded, A is pruned but A's child still names A. A later payment from that child used to
    point A back at the child: group() then recursed forever and both insiders endpoints dropped the socket."""
    w, r = vip_watcher(tmp_path)
    now = VP.CHILD_TTL_S + 10_000.0
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: now)
    w.vip = vs
    vs._adopt(OUTSIDER, WALLET, 1.0)
    vs._adopt(TWIN, OUTSIDER, 1.0)
    assert vs.group(OUTSIDER) == "LIÊN KẾT INSIDERS" and vs.group(TWIN) == "LIÊN KẾT LIÊN KẾT INSIDERS"
    vs.state["children"][OUTSIDER]["since"] = now - VP.CHILD_TTL_S - 5          # quiet for 7 days; its child is not
    assert OUTSIDER in vs.prune_children() and vs.state["children"][TWIN]["parent"] == WALLET   # re-hung on the grandparent
    vs._adopt(OUTSIDER, TWIN, 2.0)                                 # the payment that used to close the loop
    assert vs.state["children"][OUTSIDER]["parent"] == TWIN and not _parent_cycle(vs.state["children"], TWIN)
    body = json.dumps(w.status())
    assert json.loads(body)["vip"]["wallets"] >= 2 and vs.group(TWIN) == "LIÊN KẾT INSIDERS"


def test_loaded_parent_cycle_is_broken_and_status_serialises(tmp_path):
    w, r = vip_watcher(tmp_path)
    w.state["vip"] = {"children": {OUTSIDER: {"parent": TWIN, "since": 2_000.0, "sol": 1.0, "dir": "out"},
                                   TWIN: {"parent": OUTSIDER, "since": 1_999.0, "sol": 1.0, "dir": "out"}},
                      "events": 0, "removed": {}}
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    w.vip = vs
    assert not _parent_cycle(vs.state["children"], OUTSIDER) and not _parent_cycle(vs.state["children"], TWIN)
    # a loop that appears while the process is up (saved state already loaded) must still not blow the stack
    vs.state["children"][OUTSIDER]["parent"] = TWIN
    vs.state["children"][TWIN]["parent"] = OUTSIDER
    assert vs.group(OUTSIDER) == "KHÁC"
    json.loads(json.dumps(w.status()))


def test_board_orders_a_null_block_time_without_crashing(tmp_path):
    w, r = vip_watcher(tmp_path)
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], now=lambda: 2_000.0)
    w.vip = vs
    w.state["coins"] = {NEWMINT: {"first_ts": None, "last_ts": 100, "qualified": True, "symbol": "X", "wallets": {
        WALLET: {"why": "a", "buy_sol": 2.0, "sell_sol": 0.0, "tok_in": 1, "tok_out": 0,
                 "trades": [[None, "BUY", 2.0, 5, "s1"]]},
        BOSS: {"why": "b", "buy_sol": 3.0, "sell_sol": 0.0, "tok_in": 1, "tok_out": 0,
               "trades": [[100, "BUY", 3.0, 5, "s2"]]}}}}
    board = w.board_view()
    assert [x["wallet"] for x in board[0]["wallets"]] == [BOSS, WALLET]   # a real blockTime before a null one
    assert board[0]["first_ts"] == 100
    json.loads(json.dumps(w.status()))


def test_pause_stops_polling_and_dev_stats_and_survives_a_restart(tmp_path):
    """'Tạm dừng quét': no polling round and no dev-stats call while paused, turbo off, flag saved with the state."""
    import threading
    from insiders.devstats import DevStats
    w, r = vip_watcher(tmp_path)
    asked = []
    vs = VP.VipStream(w, r, rpc=lambda m, p: asked.append(p[0]) or [], now=lambda: 5_000.0)
    vs.set_turbo(True)
    assert vs.set_paused(True) is True and not vs.turbo() and vs.status()["paused"] is True
    stop = threading.Event()
    th = threading.Thread(target=vs.poll_forever, args=(stop,), daemon=True)
    th.start()
    th.join(0.5)
    assert asked == []                                                # nothing asked while paused
    stop.set()
    th.join(3)
    w.save()
    assert json.loads(w.path.read_text(encoding="utf-8"))["vip"]["paused_at"] == 5_000.0
    ds = DevStats("k", vs.rpc, None, get=lambda url: asked.append(url) or [])
    ds.paused = vs.paused
    ds.todo = ["DEV"] if isinstance(getattr(ds, "todo", None), list) else ds.todo
    stop2 = threading.Event()
    t2 = threading.Thread(target=ds.run_forever, args=(stop2,), daemon=True)
    t2.start()
    t2.join(0.5)
    stop2.set()
    t2.join(5)
    assert asked == []
    assert vs.set_paused(False) is False and vs.status()["paused"] is False


def test_paused_stream_never_opens_the_socket(tmp_path):
    w, r = vip_watcher(tmp_path)
    opened = []

    def connect():
        opened.append(1)
        raise ConnectionError("should not connect")
    vs = VP.VipStream(w, r, rpc=lambda m, p: [], connect=connect)
    vs.set_paused(True)
    stop = threading.Event()
    th = threading.Thread(target=lambda: asyncio.run(vs.run(stop)), daemon=True)
    th.start()
    th.join(1.0)
    stop.set()
    th.join(5)
    assert opened == [] and vs.stat["connected"] is False


def test_alert_text_shows_the_pumpfun_name_of_each_wallet():
    """Every wallet line of a Telegram alert says who it is on pump.fun (profile link), or that it has no name."""
    W1, W2 = "2CWtQCD8zbUgjc74ANCKXynwUhEaK1RNteUh1zuWzkJP", "9PjVeywZNMR8prDYZy29eDxeQdEcsP52dwXyKi6LEZMc"
    a = {"level": "vip", "kind": "SEND", "wallet": W1, "to": W2, "why": "DEEP", "sig": "S", "mint": "M" * 32}
    profiles = {W1: {"username": "ronnie<b>", "followers": 1234}, W2: {}}
    txt = WT.alert_text(a, {}, lambda w: profiles.get(w))
    assert f'Ví: <a href="https://pump.fun/profile/{W1}"><b>ronnie&lt;b&gt;</b></a>\n<code>{W1}</code>' in txt
    assert f'Chuyển tới: <a href="https://pump.fun/profile/{W2}">chưa đặt tên trên pump</a>\n<code>{W2}</code>' in txt

    def broken(w):
        raise TimeoutError
    t = WT.alert_text(a, {}, broken)                                       # a failed lookup never blocks the alert,
    assert "chưa tra được tên" in t and "chưa đặt tên" not in t            # and is not reported as "no name"
    assert "pump.fun/profile" not in WT.alert_text(a, {})                 # no lookup given: the old text
