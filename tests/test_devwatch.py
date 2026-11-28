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
    e.put("d", 101, logs(trade(BUNDLER, 0.05, 1, vsol=vs, vtok=k // vs)), T0 + 3)    # $12.5 at $250 / SOL: under $15, nothing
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
