"""2026-12-15: Helius credits used up -> public RPC; the priority groups have their own poller and live slots."""
from insiders import quota as Q
from insiders import vip as VP
from insiders import watch as WT

A, B, KID = "A" * 43, "B" * 43, "C" * 43


def test_only_a_used_up_quota_drops_the_key():
    env = {"HELIUS_API_KEY": "k", "INSIDER_POLL_GAP_S": "2"}
    assert not Q.guard(env, lambda k: (200, "{}")) and not Q.guard(env, lambda k: (429, "rate limited"))

    def down(k):
        raise OSError("no network")
    assert not Q.guard(env, down, sleep=lambda x: None) and env["HELIUS_API_KEY"] == "k"
    ans = [OSError("hiccup"), (429, "max usage reached")]                        # 12-15: one hiccup kept the dead key

    def flaky(k):
        a = ans.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    assert Q.guard({"HELIUS_API_KEY": "k"}, flaky, sleep=lambda x: None)
    assert Q.guard(env, lambda k: (429, "max usage reached")) and "HELIUS_API_KEY" not in env
    assert env["INSIDER_ESM"] == "0" and env["INSIDER_POLL_GAP_S"] == "2"          # a value set by hand wins
    assert not Q.guard({}, lambda k: (429, "max usage reached"))


def test_running_out_while_running_restarts_after_two_checks():
    left = []
    Q.watch({"HELIUS_API_KEY": "k"}, lambda k: (429, "max usage reached"), every_s=0.001, leave=left.append)
    assert left == [3]


def stream(tmp_path, rpc, now=10_000.0):
    r = {"tokens": [], "tickers": {}, "vip": {"holders": [], "successors": [], "external": [
        {"wallet": B, "group": "STANK", "role": "x"}, {"wallet": A, "group": "DEVNET", "role": "dev"}]}}
    w = WT.Watcher(r, tmp_path / "w.json", rpc=rpc, now=lambda: now)
    return w, VP.VipStream(w, r, rpc=rpc, now=lambda: now, focus="STANK,DEVNET")


def test_priority_wallets_and_the_wallets_they_fund_come_first(tmp_path):
    w, v = stream(tmp_path, lambda m, p: [])
    v.state["last_seen"] = {B: 9_999}
    v.state["children"] = {KID: {"parent": A, "since": 9_000, "bal": 20}}
    assert v.prio_set() == [A, KID] and v.ws_set() == [A, KID, B]


def test_prio_round_reads_the_recent_past_once_then_only_what_is_new(tmp_path):
    sigs = [{"signature": "new", "blockTime": 9_900, "err": None}, {"signature": "bad", "blockTime": 9_800, "err": {}},
            {"signature": "old", "blockTime": 1_000, "err": None}]
    w, v = stream(tmp_path, lambda m, p: [])
    got = []
    v.handle = lambda a, s, t, src, rpc: got.append((a, s, src))
    last = {}
    rpc = lambda m, p: list(sigs)                                                  # noqa: E731
    assert v.prio_round(rpc, last) == 1 and got == [(A, "new", "prio")]
    assert v.prio_round(rpc, last) == 0
    sigs.insert(0, {"signature": "n2", "blockTime": 9_950, "err": None})
    assert v.prio_round(rpc, last) == 1 and got[-1][1] == "n2" and v.prio_stat["rounds"] == 3


def test_stale_trades_are_not_sent_and_a_priority_dev_is_never_dropped(tmp_path):
    sent = []
    w, v = stream(tmp_path, lambda m, p: [])
    w.notify, w.notify_levels, w.rug_dev = (lambda t: sent.append(t) or True), {"vip"}, (lambda a, m: "rug")
    e = {"level": "vip", "kind": "CREATE", "mint": "M1", "wallet": A, "grp": "group:DEVNET", "sig": "s"}
    w._send([{**e, "ts": 10_000 - 7_200}])
    assert not sent
    w._send([{**e, "ts": 9_990}])
    assert len(sent) == 1 and "MẠNG DEV" in sent[0] and "M1" in sent[0] and not w.state["vip"].get("rug_devs")
