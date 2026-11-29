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
