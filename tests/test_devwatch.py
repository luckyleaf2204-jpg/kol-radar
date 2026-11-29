"""Dev watch (coins created by watched dev wallets, or by wallets they funded) and the prices after graduation.
Synthetic logs and a fake RPC / price feed only, no network."""
import base64
import json
import struct

from insiders import devwatch as DW
from insiders import flow as F
from insiders import gradwatch as G
from insiders import pumplog as P
from test_flow import FakeRpc
from test_newcoins import CURVE, DEV, MINT, T0, create, drain, eng, key, logs, trade

NEWDEV = "HnNG8q3Uuz9yGzcTT6WamSeJiauobC5Anbjvxevjq6r9"


def watch(e, st, wallet, role="creator"):
    st.db.execute("INSERT OR REPLACE INTO dev_watch VALUES (?,?,?,?,?,'on',?)", (wallet, role, "OLDcoin", "OLD", 0, None))
    e.dw.watch[wallet] = {"wallet": wallet, "role": role, "coin": "OLDcoin", "symbol": "OLD"}


def test_seed_never_watches_bots_or_hubs_and_drops_junk_makers():
    d = json.loads(DW.SEED.read_text(encoding="utf-8"))
    ws = set(d["wallets"])
    assert ws and not ws & DW.BOTS and not ws & DW.HUBS
    junk = [x for x in d["dropped"] if "rác" in x["why"]]
    assert junk and not {x["wallet"] for x in junk} & ws


def test_a_watched_dev_creating_a_coin_is_caught_at_creation(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    watch(e, st, DEV)
    got = []
    e.alert = got.append
    e.put("c", 100, logs(create()), T0 + 1)
    e.step(drain(e))
    sig = st.q("SELECT * FROM nc_signal WHERE kind='DEV_WATCH'")
    assert len(sig) == 1 and "dev cũ dùng lại ví" in json.loads(sig[0]["evidence"])["why"]
    assert st.q("SELECT how FROM dev_hit")[0]["how"] == "creator"
    w = st.q("SELECT * FROM nc_paper WHERE cfg='W'")
    assert len(w) == 1 and w[0]["status"] == "pending"
    assert [a["kind"] for a in got] == ["DEV_WATCH"]


def test_a_new_wallet_funded_by_a_watched_dev_is_caught_and_then_watched(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    watch(e, st, NEWDEV)                                       # the old dev wallet; the coin's creator DEV is new
    e.dw.rpc = FakeRpc({DEV: NEWDEV})
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    e.put("c", 100, logs(create()), T0 + 1)
    vs = 60_000_000_000                                        # MC about 56 SOL = $14K: over DW_ASK_MC
    e.put("b", 101, logs(trade("9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM", 30, 1, vsol=vs, vtok=k // vs)), T0 + 11)
    e.step(drain(e))
    assert e.dw.q.qsize() == 1 and e.coins[MINT].dwq
    mint, creator, sig = e.dw.q.get_nowait()
    e.dw.res[mint] = e.dw.check(creator, sig)                   # what the side thread does
    e.step([])
    hit = st.q("SELECT * FROM dev_hit")
    assert hit[0]["how"] == "funded" and hit[0]["matched"] == NEWDEV and hit[0]["creator"] == DEV
    assert DEV in e.dw.watch and e.dw.watch[DEV]["role"] == "child"
    assert len(st.q("SELECT * FROM nc_paper WHERE cfg='W'")) == 1


def test_a_watched_dev_that_makes_junk_coins_is_switched_off(tmp_path):
    st, e = eng(tmp_path, now=T0 + 20)
    e.sol_usd = 250.0
    watch(e, st, DEV)
    for i in range(4):                                         # 4 earlier coins of this dev, all dead at launch MC
        st.db.execute("INSERT INTO nc_coin (mint, creator, t_create, mc_sol, platform, signals) VALUES (?,?,?,?, 'pump.fun', '[]')",
                      (f"old{i}", DEV, T0 - 3600 * (i + 1), 28.0))
    e.put("c", 100, logs(create()), T0 + 1)
    e.step(drain(e))
    assert not st.q("SELECT * FROM nc_signal WHERE kind='DEV_WATCH'")
    assert st.q("SELECT status FROM dev_watch WHERE wallet=?", (DEV,))[0]["status"] == "spam"
    assert DEV not in e.dw.watch and not st.q("SELECT * FROM nc_paper WHERE cfg='W'")


def complete(mint=MINT, ts=T0 + 600):
    b = P.COMPLETE + key(DEV) + key(mint) + key(CURVE) + struct.pack("<q", ts)
    return "Program data: " + base64.b64encode(b).decode()


def test_graduated_coins_are_followed_by_price_on_a_schedule(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("g", 200, logs(complete()), T0 + 600)
    e.step(drain(e))
    g = st.q("SELECT * FROM nc_grad")
    assert len(g) == 1 and g[0]["t_grad"] == T0 + 600
    now = [T0 + 610]
    gw = G.GradWatch(st, prices=lambda ms: {m: 0.0001 for m in ms}, now=lambda: now[0])
    gw.round()
    gw.round()                                                 # same minute: no second sample
    now[0] += 61
    gw.round()
    assert len(st.q("SELECT * FROM nc_grad_px")) == 2
    assert gw.due(now[0] + 30)[0] == []                       # first 2 h: one sample a minute
    assert gw.due(T0 + 600 + 3 * 3600)[0] == [MINT]            # later: every 5 min / 30 min
    now[0] = T0 + 600 + 73 * 3600
    gw.round()
    assert st.q("SELECT done FROM nc_grad")[0]["done"] == 1 and not gw.mints


def test_metrics_report_both_halves():
    rows = [{"ratio": 1.5 if i < 10 else 0.8, "signal_t": i, "exit_t": i + 1, "peak": 1.6, "trough": 0.7} for i in range(20)]
    h = F.metrics(rows)["halves"]
    assert h[0] > 0 > h[1]


def test_funder_lookup_skips_a_transaction_the_rpc_will_not_return():
    from insiders.ncbot import FundCheck

    def rpc(method, params):
        if method == "getSignaturesForAddress":
            return [{"signature": "v1tx"}, {"signature": "ok"}]
        if params[0] == "v1tx":
            raise RuntimeError("{'code': -32015, 'message': 'Transaction version (1) is not supported'}")
        return {"transaction": {"message": {"instructions": [{"program": "system", "parsed": {
            "type": "transfer", "info": {"source": NEWDEV, "destination": DEV}}}]}}, "meta": {}}
    assert FundCheck(rpc).funder(DEV, None) == NEWDEV


BUNDLER = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"


def test_old_group_wallets_are_watched_and_a_launch_buy_is_caught(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (BUNDLER, "DEPTH", "external:ví bundle SNACKS"))
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (NEWDEV, "INSIDERS", "successor:deposit"))
    st.db.commit()
    e.dw = DW.DevWatch(st, now=lambda: T0)                               # reload: the cohorts join the watch
    assert BUNDLER in e.dw.cohort and NEWDEV not in e.dw.cohort         # an exchange deposit address is not watched
    assert st.q("SELECT role FROM dev_watch WHERE wallet=?", (BUNDLER,))[0]["role"] == "cohort"
    assert st.q("SELECT cohort FROM wallets WHERE wallet=?", (BUNDLER,))[0]["cohort"] == "DEPTH"   # cohorts untouched
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("d", 101, logs(trade(BUNDLER, 0.8, 1, vsol=vs, vtok=k // vs)), T0 + 3)     # 0.8 SOL: under 1 SOL, nothing
    e.step(drain(e))
    assert st.q("SELECT * FROM dev_hit") == []
    e.put("b", 102, logs(trade(BUNDLER, 2.0, 1, vsol=vs, vtok=k // vs)), T0 + 5)     # 2 SOL at the launch: caught
    e.step(drain(e))
    hit = st.q("SELECT * FROM dev_hit")
    assert len(hit) == 1 and hit[0]["how"] == "buy" and "nhóm DEPTH" in hit[0]["note"]
    assert st.q("SELECT role FROM dev_watch WHERE wallet=?", (DEV,))[0]["role"] == "child"   # the creator is watched now
    assert len(st.q("SELECT * FROM nc_paper WHERE cfg='W'")) == 1


def test_a_busy_group_wallet_does_not_fire(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (BUNDLER, "STANK", "external:ví mua lúc ra coin STANK"))
    st.db.commit()
    e.dw = DW.DevWatch(st, now=lambda: T0)
    e.dw.freq[BUNDLER] = {f"m{i}": T0 - 60 for i in range(DW.COHORT_FREQ_MAX + 1)}   # bought 11 coins today: a trader / bot
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("b", 102, logs(trade(BUNDLER, 2.0, 1, vsol=vs, vtok=k // vs)), T0 + 5)
    e.step(drain(e))
    assert st.q("SELECT * FROM dev_hit") == []


class SendRpc:
    """A fake RPC for the child scan: each wallet has its transactions [(sig, block_time, [(destination, sol)])]."""

    def __init__(self, txs):
        self.txs, self.calls = txs, []

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "getSignaturesForAddress":
            w, p = params
            out = []
            for sig, bt, _ in self.txs.get(w, []):
                if sig == p.get("until"):
                    break
                out.append({"signature": sig, "blockTime": bt, "err": None})
            return out[:p["limit"]]
        for w, txs in self.txs.items():
            for sig, bt, sends in txs:
                if sig == params[0]:
                    return {"transaction": {"message": {"instructions": [
                        {"program": "system", "parsed": {"type": "transfer", "info": {"source": w, "destination": d, "lamports": int(s * 1e9)}}}
                        for d, s in sends]}}, "meta": {}}
        return {}


KID = "3Kz9TLYnrQkVBqtqUqfFm7nKzMfmZbZPj8CAd5ZPLy3K"
KID2 = "8FE27ioQh3T7o22QsYVT5Re8NnHFqmFNbdqwiF3mPJ4h"


def test_children_of_a_watched_wallet_are_found_and_watched(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    watch(e, st, NEWDEV, role="network")
    rpc = SendRpc({NEWDEV: [("s2", T0 - 60, [(KID, 2.0), (KID2, 0.01)]), ("s1", T0 - 3600, [])]})
    e.dw.rpc = rpc
    e.dw.now = lambda: T0
    assert e.dw.scan_one(NEWDEV, 0, T0) == 1                              # 2 SOL out: a child; 0.01 SOL: dust, no
    assert KID in e.dw.watch and KID2 not in e.dw.watch and KID in e.dw.cohort
    row = st.q("SELECT * FROM dev_watch WHERE wallet=?", (KID,))[0]
    assert row["role"] == "child" and "nhận 2.00 SOL" in row["note"] and "tầng 1" in row["note"]
    assert st.q("SELECT depth FROM dev_scan WHERE wallet=?", (KID,))[0]["depth"] == 1
    n = len(rpc.calls)
    assert e.dw.scan_one(NEWDEV, 0, T0 + 10) == 0 and rpc.calls[n:] == ["getSignaturesForAddress"]   # only what is new
    e.put("c", 100, logs(create()), T0 + 1)                               # the child creates a coin? no - it BUYS at launch
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    e.put("b", 101, logs(trade(KID, 1.5, 1, vsol=vs, vtok=k // vs)), T0 + 4)
    e.step(drain(e))
    hit = st.q("SELECT * FROM dev_hit")
    assert len(hit) == 1 and hit[0]["how"] == "buy" and hit[0]["matched"] == KID


def test_a_busy_wallet_is_not_scanned_for_children(tmp_path):
    st, e = eng(tmp_path)
    watch(e, st, NEWDEV, role="network")
    txs = [(f"s{i}", T0 - i * 60, [(KID, 1.0)]) for i in range(DW.SCAN_SIGS)]   # 25 transactions in 25 minutes
    e.dw.rpc = SendRpc({NEWDEV: txs})
    assert e.dw.scan_one(NEWDEV, 0, T0) == 0 and KID not in e.dw.watch
    assert st.q("SELECT busy FROM dev_scan WHERE wallet=?", (NEWDEV,))[0]["busy"] == 1
    assert e.dw.scan_round() == 0                                          # a child of depth KID_DEPTH is not scanned either


def test_the_old_network_file_is_loaded_without_hubs_or_bots(tmp_path):
    d = json.loads(DW.NETWORK.read_text(encoding="utf-8"))
    ws = set(d["wallets"])
    assert 400 < len(ws) < 1000 and not ws & DW.BOTS and not ws & DW.HUBS and not ws & set(d["dropped"])
    assert not any("holder" in "".join(x["src"]) or "liên kết vip" in x["src"] for x in d["wallets"].values())   # investors
    st, e = eng(tmp_path)
    n = st.q("SELECT COUNT(*) AS n FROM dev_watch WHERE role='network'")[0]["n"]
    assert e.dw.stat["cohort"] >= len(ws) and len(ws) - 60 <= n <= len(ws)   # a few already watched as dev-seed wallets


def test_investors_of_the_cohorts_are_not_watched_and_old_rows_go_off(tmp_path):
    st, e = eng(tmp_path)
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (BUNDLER, "DEPTH", "external:ví bundle SNACKS"))
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (KID, "INSIDERS", "holder"))
    st.db.execute("INSERT INTO wallets (wallet, cohort, source) VALUES (?,?,?)", (KID2, "STANK", "external:ví giữ STANK / liên kết"))
    st.db.execute("INSERT INTO dev_watch VALUES (?,?,?,?,?,'on',?)", (KID, "cohort", "INSIDERS", "INSIDERS", 0, "holder"))   # loaded before
    st.db.commit()
    dw = DW.DevWatch(st, now=lambda: T0)
    assert BUNDLER in dw.cohort and KID not in dw.cohort and KID2 not in dw.cohort and KID not in dw.watch
    assert st.q("SELECT status FROM dev_watch WHERE wallet=?", (KID,))[0]["status"] == "off"


def test_the_group_behind_a_big_launch_is_traced_and_its_next_launch_caught(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    FUND = "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY"
    e.dw.rpc = FakeRpc({DEV: FUND, BUNDLER: FUND})                       # the creator and its bundle: one funder
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("b", 100, logs(trade(BUNDLER, 3.0, 1, vsol=vs, vtok=k // vs)), T0 + 1)      # bought in the creation slot
    vs = 120_000_000_000                                                  # MC ~ 220 SOL = $55K: a big launch
    e.put("x", 130, logs(trade("9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM", 40, 1, vsol=vs, vtok=k // vs)), T0 + 60)
    e.step(drain(e))
    assert e.dw.bq.qsize() == 1 and e.coins[MINT].bgq
    b = e.dw.bq.get_nowait()
    assert {w for w, _, _ in b[3]} == {DEV, BUNDLER}
    assert e.dw.builder_trace(*b) == 3                                    # creator, bundle, their funder
    rows = {r["wallet"]: r for r in st.q("SELECT * FROM dev_watch WHERE role='builder'")}
    assert set(rows) == {DEV, BUNDLER, FUND} and "MC $" in rows[FUND]["note"] and "ví cấp vốn" in rows[FUND]["note"]
    assert BUNDLER in e.dw.cohort                                          # its launch buys are watched now


class BusyRpc(SendRpc):
    def __init__(self, txs, busy):
        super().__init__(txs)
        self.busy = set(busy)

    def __call__(self, method, params):
        if method == "getSignaturesForAddress" and params[0] in self.busy:
            return [{"signature": f"b{i}", "blockTime": T0 - 10 ** 6, "err": None} for i in range(params[1]["limit"])]
        return super().__call__(method, params)


def test_an_exchange_never_becomes_a_child_and_old_ones_go_off(tmp_path):
    st, e = eng(tmp_path)
    watch(e, st, NEWDEV, role="network")
    e.dw.rpc = BusyRpc({NEWDEV: [("s2", T0 - 60, [(KID, 20000.0), (KID2, 2.0)])]}, busy={KID})
    assert e.dw.scan_one(NEWDEV, 0, T0) == 1 and KID not in e.dw.watch and KID2 in e.dw.watch
    e.dw.fc.busy.clear()
    e.dw.rpc.busy = {KID2}                                               # an old child turns out to be a hub
    assert e.dw.verify_kids() == 1 and KID2 not in e.dw.watch
    assert st.q("SELECT status FROM dev_watch WHERE wallet=?", (KID2,))[0]["status"] == "off"
    e.dw.watch[KID] = {"wallet": KID, "role": "network"}                  # a watched hub funding a creator: no hit
    e.dw.rpc = FakeRpc({DEV: KID}, busy={KID})
    assert e.dw.check(DEV, None) is None


def test_a_builder_hit_is_shown_but_not_bought(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    watch(e, st, DEV, role="builder")                         # the maker of some $50K coin, not the group
    e.put("c", 100, logs(create()), T0 + 1)
    e.step(drain(e))
    assert len(st.q("SELECT * FROM nc_signal WHERE kind='DEV_WATCH'")) == 1
    assert st.q("SELECT * FROM nc_paper WHERE cfg='W'") == []


def test_the_page_marks_the_groups_new_coin_not_a_builders(tmp_path):
    for role, want in (("network", True), ("builder", False)):
        st, e = eng(tmp_path / role)
        e.sol_usd = 250.0
        watch(e, st, DEV, role=role)
        e.put("c", 100, logs(create()), T0 + 1)
        e.step(drain(e))
        assert (DW.group_mints(st, 0) == [MINT]) is want
        rows = [{"mint": MINT, "t_create": T0 + 1, "mc_sol": 100.0}]
        DW.group_list(st, rows)
        assert ("grp" in rows[0]) is want
        if want:
            g = rows[0]["grp"]
            assert g["how"] == "creator" and g["role"] == "network" and g["old"] == "OLD" and g["wallet"] == DEV


def test_a_serial_maker_is_not_the_group_and_dead_coins_are_hidden(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 250.0
    watch(e, st, DEV, role="network")
    for i, m in enumerate(("So1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa1", "So1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa2")):
        st.db.execute("INSERT INTO nc_coin (mint, creator, t_create, mc_sol) VALUES (?,?,?,?)", (m, DEV, T0 - 3600 * (i + 1), 30.0))
    e.put("c", 100, logs(create()), T0 + 1)
    e.step(drain(e))                                             # its 3rd coin in 48 h: off, no signal, no paper W
    assert st.q("SELECT * FROM nc_signal WHERE kind='DEV_WATCH'") == [] and st.q("SELECT * FROM nc_paper WHERE cfg='W'") == []
    assert st.q("SELECT status FROM dev_watch WHERE wallet=?", (DEV,))[0]["status"] == "spam" and DEV not in e.dw.watch
    rows = [{"mint": MINT, "t_create": 0, "mc_sol": 10.0}]       # an old coin under 40 SOL: dead, never shown
    DW.group_list(st, rows)
    assert "grp" not in rows[0]
