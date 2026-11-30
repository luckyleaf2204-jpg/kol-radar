"""The dev facts of the New Coins table (insiders.devinfo): coins, ATH (not graduation), wins, followers, SOL."""
from insiders import devinfo as D
from insiders import track as T

PX = 100.0                                                    # SOL / USD in the tests


def store(tmp_path):
    st = T.Store(tmp_path / "insiders_track.db")
    coins = [("a1", "devA", 100, 50e-9, 0), ("a2", "devA", 200, 300e-9, 1), ("a3", "devA", 300, 10e-9, 0),
             ("b1", "devB", 100, 5e-9, 0)]
    for m, cr, t, mx, grad in coins:
        st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, price, dev_sold, signals) VALUES (?,?,?,?,?,?,'[]')",
                      (m, m.upper(), cr, t, mx / 2, 1 if m == "a3" else 0))
        st.db.execute("INSERT INTO nc_obs (mint, horizon, t, taken_at, max_price, migrated) VALUES (?, '1h', ?, ?, ?, ?)",
                      (m, t + 3600, t + 3600, mx, grad))
    st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, price, signals) VALUES ('new', 'NEW', 'devA', 400, 1e-9, '[]')")
    st.db.commit()
    return st


def test_record_uses_ath_and_leaves_the_coin_itself_out(tmp_path):
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX)
    rows = [{"mint": "new", "creator": "devA"}, {"mint": "b1", "creator": "devB"}]
    di.for_list(rows)
    a, b = rows[0]["dev"], rows[1]["dev"]
    assert a["coins"] == 3 and a["ath_best_usd"] == 30_000 and a["ath_best_grad"] and a["ath_best_symbol"] == "A2"
    assert a["wins"] == 1 and a["win_rate"] == round(1 / 3, 3) and a["n10k"] == 1 and a["ath_median_usd"] == 5_000
    assert a["dev_sold"] == 1 and "recent" not in a
    assert b["coins"] == 0 and b["win_rate"] is None             # its only coin is the coin itself
    full = di.for_coin("devA", "a1")
    assert full["coins"] == 3 and [x["mint"] for x in full["recent"]] == ["new", "a3", "a2"] and full["win_usd"] == D.DEV_WIN_USD


def test_followers_and_sol_come_from_the_side_thread(tmp_path):
    calls, fail = [], [True]

    def get_user(url):
        calls.append(url)
        if url.endswith("/devA"):
            if fail[0]:
                raise OSError("timed out")                      # network trouble: unknown, asked again later
            return {"username": "bob", "followers": 1234, "x_username": "bobx"}
        return None                                             # 404: the wallet has no pump.fun profile

    def rpc(method, params):
        assert method == "getMultipleAccounts" and len(params[0]) <= 100
        return {"value": [{"lamports": 2_500_000_000} if w == "devA" else None for w in params[0]]}
    t = [1000.0]
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX, pumpinfo=True, rpc=rpc, sleep=lambda s: None, get_user=get_user,
                   now=lambda: t[0])
    rows = [{"mint": "new", "creator": "devA"}, {"mint": "b1", "creator": "devB"}]
    di.for_list(rows)
    assert rows[0]["dev"]["followers"] is None and not rows[0]["dev"]["profile_known"]   # the page never waits
    assert di.work() == 3                                        # 2 SOL in one call + the newest profile (devA)
    assert di.work() == 1 and di.work() == 0                    # devB's profile, then nothing
    di.for_list(rows)
    a, b = rows[0]["dev"], rows[1]["dev"]
    assert a["sol"] == 2.5 and a["sol_usd"] == 250.0 and not a["profile_known"] and a["followers"] is None   # error: unknown
    assert b["profile_known"] and not b["has_profile"] and b["followers"] == 0 and b["sol"] == 0.0
    fail[0] = False
    di.for_list(rows)
    assert di.work() == 1                                        # devA asked again
    di.for_list(rows)
    a = rows[0]["dev"]
    assert a["has_profile"] and a["followers"] == 1234 and a["username"] == "bob" and a["x"] == "bobx"
    n = len(calls)
    di.for_list(rows)
    assert di.work() == 0 and len(calls) == n                    # cached: no new call


def test_tokens_only_when_balances_are_given(tmp_path):
    class Bal:
        def tokens(self, w):
            return {"tokens_usd": 50.0, "total_usd": 300.0, "tokens": [{"mint": "x", "symbol": "X", "usd": 50.0}]}
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX)
    assert "tokens_usd" not in di.for_coin("devA", "new")
    d = di.for_coin("devA", "new", Bal())
    assert d["tokens_usd"] == 50.0 and d["total_usd"] == 300.0 and d["tokens"][0]["symbol"] == "X"


def test_a_create_signed_by_another_wallet_keeps_both_apart(tmp_path):
    """pump.fun CreateEvent: user (signs the create) != creator. Both are the dev side; the page shows them apart."""
    import base64
    import struct

    from test_newcoins import CURVE, DEV, MINT, T0, W, drain, eng, key, logs, s, trade
    from insiders import pumplog as P
    signer = W[5]
    b = P.CREATE + s("Megan Fox") + s("FOX") + s("ipfs://x") + key(MINT) + key(CURVE) + key(signer) + key(DEV) + \
        struct.pack("<q", T0) + struct.pack("<QQ", 1_073_000_000_000_000, 30_000_000_000)
    st, e = eng(tmp_path)
    e.put("c", 100, logs("Program data: " + base64.b64encode(b).decode()), T0 + 1)
    e.put("b1", 101, logs(trade(signer, 1.0, 1000, ts=T0 + 2)), T0 + 3)
    e.put("b2", 102, logs(trade(W[0], 0.5, 400, ts=T0 + 4)), T0 + 5)
    e.step(drain(e))
    assert st.q("SELECT signer FROM nc_signer WHERE mint=?", (MINT,)) == [{"signer": signer}]
    assert st.q("SELECT creator FROM nc_coin WHERE mint=?", (MINT,))[0]["creator"] == DEV
    tr = {r["wallet"]: r["dev"] for r in st.q("SELECT wallet, dev FROM nc_trade WHERE mint=?", (MINT,))}
    assert tr == {signer: 1, W[0]: 0}                            # the signer's buy is a dev buy, not an outside buyer
    c = e.coins[MINT]
    assert signer not in c.buyers and W[0] in c.buyers
    di = D.DevInfo(st, sol_usd=lambda: PX)
    rows = [{"mint": MINT, "creator": DEV}]
    di.for_list(rows)
    assert rows[0]["dev"]["wallet"] == DEV and rows[0]["dev_signer"]["wallet"] == signer
    assert di.signer_for_coin(MINT)["wallet"] == signer
    other = [{"mint": "zzz", "creator": signer}]                  # the signer's own record counts the coin it signed
    di.stats_c.clear()
    di.for_list(other)
    assert other[0]["dev"]["coins"] == 1 and other[0]["dev"]["signed_for_others"] == 1


def test_an_impossible_curve_peak_is_not_an_ath(tmp_path):
    st = store(tmp_path)
    st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, price, signals) VALUES ('bad', 'BAD', 'devA', 50, 1e-9, '[]')")
    st.db.execute("INSERT INTO nc_obs (mint, horizon, t, taken_at, max_price) VALUES ('bad', '1h', 60, 60, 9e-7)")   # 900 SOL MC
    st.db.commit()
    d = D.DevInfo(st, sol_usd=lambda: PX).for_coin("devA", "new")
    assert d["ath_best_usd"] == 30_000 and next(x for x in d["recent"] if x["mint"] == "bad")["ath_usd"] is None


def test_new_coin_dev_wallets_rich_or_followed_call_the_paper_plans(tmp_path):
    t = [1000.0]
    hits = []

    def rpc(method, params):
        return {"value": [{"lamports": 25_000_000_000} if w == "rich" else {"lamports": 1_000_000} for w in params[0]]}

    def get_user(url):
        return {"username": "star", "followers": 4321} if url.endswith("/famous") else None
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX, pumpinfo=True, rpc=rpc, sleep=lambda s: None, get_user=get_user,
                   now=lambda: t[0])
    di.on_hit = lambda kind, mint, why, tc: hits.append((kind, mint, why))
    di.on_create("m1", ["poor", "rich"], 999.0)                  # the signer holds 25 SOL
    di.on_create("m2", ["famous", None], 999.5)
    di.on_create("m3", ["nobody"], 999.7)
    for _ in range(6):
        di.work()
    kinds = {(k, m) for k, m, _ in hits}
    assert kinds == {("DB", "m1"), ("DF", "m2")}
    why = dict(((k, m), w) for k, m, w in hits)
    assert "ví bấm tạo có 25.0 SOL" in why[("DB", "m1")] and "4,321 follower" in why[("DF", "m2")]
    assert di.stat["born"] == 3 and di.stat["born_sol_checked"] == 3 and di.stat["born_prof_checked"] == 3
    di.on_create("m4", ["late"], 1000.0)                         # never checked in time: counted as missed
    di.pi = None
    t[0] += D.BORN_MAX_AGE_S + 1
    di.work()
    assert di.stat["born_prof_missed"] == 1 and not di.born


def test_serial_maker_read_capped_but_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "DEV_CAP", 2)
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX)           # devA has 4 coins > cap 2: newest 2 read
    rows = [{"mint": "zz", "creator": "devA"}]
    di.for_list(rows)
    assert len(di.stats_c["devA"][1]) == 2 and rows[0]["dev"]["coins"] == 3 and rows[0]["dev"]["capped"] == 2


def test_expired_record_is_not_reread_while_another_request_refreshes(tmp_path):
    t = [1000.0]
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX, now=lambda: t[0])
    di.raw(["devA"])
    first = di.stats_c["devA"][0]
    t[0] += D.STATS_TTL_S + 1
    di.fetch_lock.acquire()                                        # another page request is refreshing
    try:
        assert len(di.raw(["devA"])["devA"]) == 4 and di.stats_c["devA"][0] == first   # old record, no wait
    finally:
        di.fetch_lock.release()
    di.raw(["devA"])
    assert di.stats_c["devA"][0] == t[0]                           # refreshed once the lock is free


def test_strong_dev_alert_needs_followers_money_and_a_past_ath(tmp_path):
    """Owner 2026-11-30: Telegram when the dev has > 3,000 followers, a wallet > $10K and a past coin ATH > $20K."""
    t = [1000.0]
    sent = []
    sol = {"devA": 150, "devA2": 150, "devB": 500, "devC": 1}           # x PX 100 = $15K / $15K / $50K / $100
    fol = {"devA": 5000, "devA2": 2000, "devB": 9000, "devC": 9000}

    def rpc(method, params):
        return {"value": [{"lamports": int(sol.get(w, 0) * 1e9)} for w in params[0]]}

    def get_user(url):
        w = url.rsplit("/", 1)[-1]
        return {"username": "u_" + w, "followers": fol[w]} if w in fol else None
    st = store(tmp_path)
    st.db.execute("UPDATE nc_coin SET creator='devA2' WHERE mint='a1'")   # devA2: a past coin with ATH $5K only... 
    st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, price, signals) VALUES ('c9', 'C9', 'devC', 50, 1e-9, '[]')")
    st.db.execute("INSERT INTO nc_obs (mint, horizon, t, taken_at, max_price, migrated) VALUES ('c9', '1h', 60, 60, 400e-9, 0)")
    st.db.commit()
    di = D.DevInfo(st, sol_usd=lambda: PX, pumpinfo=True, rpc=rpc, sleep=lambda s: None, get_user=get_user, now=lambda: t[0])
    di.alert = sent.append
    di.on_create("new", ["devA"], 999.0)       # all three: alert
    di.on_create("x2", ["devA2"], 999.0)       # money but ATH $5K and 2,000 followers: none
    di.on_create("x3", ["devB"], 999.0)        # money + followers, no past coin: none
    di.on_create("x4", ["devC"], 999.0)        # followers + ATH $40K, $100 wallet: none
    for _ in range(10):
        di.work()
    assert len(sent) == 1 and "DEV MẠNH" in sent[0] and "pump.fun/coin/new" in sent[0]
    assert "5,000" in sent[0] and "150.0 SOL" in sent[0] and "$15,000" in sent[0] and "$30,000" in sent[0] and "A2" in sent[0]
    assert di.stat["alerts"] == 1 and di.alerts[0]["mint"] == "new" and di.stat["alert_cands"] == 1
    for _ in range(3):
        di.work()
    assert len(sent) == 1                                                  # once per coin


def test_strong_dev_alert_any_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "ALERT_MODE", "any")
    sent = []
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX, pumpinfo=None, sleep=lambda s: None,
                   rpc=lambda m, p: {"value": [{"lamports": int(200e9)} for _ in p[0]]}, now=lambda: 1000.0)
    di.alert = sent.append
    di.on_create("zz", ["devZ"], 999.0)                                     # only rich: enough in "any" mode
    di.work()
    assert len(sent) == 1 and "$20,000" in sent[0]


def test_status_lists_the_dev_alerts_for_the_page(tmp_path):
    from insiders import site as S
    di = D.DevInfo(store(tmp_path), sol_usd=lambda: PX)
    di.alerts = [{"mint": "new", "symbol": "NEW", "t": 1.0, "followers": 5000, "sol": 150, "usd": 15000, "ath": 30000}]
    eng = type("E", (), {"devinfo": di, "s": None, "metrics": lambda self: {}})()
    code, d = S.nc_get((eng, None), None, "/api/nc/status", "")
    assert code == 200 and d["dev_alerts"][0]["mint"] == "new"
    assert d["dev_alert_rule"] == {"followers": D.ALERT_FOLLOWERS, "usd": D.ALERT_USD, "ath": D.ALERT_ATH_USD, "mode": D.ALERT_MODE,
                                   "streak_n": D.ALERT_STREAK_N, "streak_usd": D.ALERT_STREAK_USD,
                                   "max_coins": D.ALERT_MAX_COINS}


def test_strong_dev_alert_skips_a_dev_whose_last_3_coins_stayed_under_20k(tmp_path, monkeypatch, serial=False):
    """Owner 2026-11-30: a dev whose last 3 coins in a row never passed MC $20K is not alerted; wallet only > $5K."""
    assert D.ALERT_USD == 5_000 and D.ALERT_STREAK_N == 3 and D.ALERT_STREAK_USD == 20_000 and D.ALERT_MAX_COINS == 20
    if serial:
        monkeypatch.setattr(D, "ALERT_MAX_COINS", 4)            # both devs have 4 past coins: serial makers
    sent = []
    st = store(tmp_path)
    #            dev    old $50K win, then three coins         (price x 1e9 supply x $100)
    for dev, last in (("devF", (50e-9, 80e-9, 30e-9)), ("devG", (50e-9, 250e-9, 30e-9))):
        for i, mx in enumerate((500e-9,) + last):
            m = f"{dev}{i}"
            st.db.execute("INSERT INTO nc_coin (mint, symbol, creator, t_create, price, signals) VALUES (?,?,?,?,?,'[]')",
                          (m, m.upper(), dev, 10 + i, mx / 2))
            st.db.execute("INSERT INTO nc_obs (mint, horizon, t, taken_at, max_price, migrated) VALUES (?, '1h', ?, ?, ?, 0)",
                          (m, 3600 + i, 3600 + i, mx))
    st.db.commit()
    di = D.DevInfo(st, sol_usd=lambda: PX, pumpinfo=True, sleep=lambda s: None, now=lambda: 1000.0,
                   rpc=lambda m, p: {"value": [{"lamports": int(60e9)} for _ in p[0]]},           # 60 SOL = $6K
                   get_user=lambda url: {"username": "u", "followers": 5000})
    di.alert = sent.append
    di.on_create("nf", ["devF"], 999.0)        # last three $5K / $8K / $3K: skipped
    di.on_create("ng", ["devG"], 999.0)        # last three $5K / $25K / $3K: alerted
    for _ in range(10):
        di.work()
    if serial:
        assert not sent and di.stat["alert_skip_serial"] == 2
        return
    assert len(sent) == 1 and "pump.fun/coin/ng" in sent[0] and "$6,000" in sent[0]
    assert di.stat["alert_skip_streak"] == 1 and di.stat["alert_skip_serial"] == 0


def test_strong_dev_alert_skips_a_serial_maker(tmp_path, monkeypatch):
    """Owner 2026-11-30: a dev with ALERT_MAX_COINS+ past coins (200 launches, nearly all pump-and-dumps) is never alerted."""
    test_strong_dev_alert_skips_a_dev_whose_last_3_coins_stayed_under_20k(tmp_path, monkeypatch, serial=True)
