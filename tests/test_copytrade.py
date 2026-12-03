"""Paper copy trading (insiders.copytrade): CP (our delay) and CP0 (no delay) open on the copied wallet's buy and sell
the share the wallet sells, read from its token balance."""
from insiders import copytrade as CT
from insiders import ncbot as NB
from test_newcoins import MINT, T0, W, create, drain, eng, logs, trade

GURU = W[3]


def setup(tmp_path):
    st, e = eng(tmp_path)
    e.sol_usd = 100.0
    e.copy_wallets = {GURU: "guru"}
    e.put("c", 100, logs(create()), T0 + 1)
    e.step(drain(e))
    return st, e


def rows(st):
    return {r["cfg"]: r for r in st.q("SELECT * FROM nc_paper WHERE cfg IN ('CP','CP0')")}


def test_copy_opens_on_the_wallets_buy_and_follows_its_selling(tmp_path):
    st, e = setup(tmp_path)
    e.put("dust", 101, logs(trade(GURU, 0.01, 10, ts=T0 + 5, vsol=30_010_000_000)), T0 + 6)    # dust: not copied
    e.step(drain(e))
    assert not rows(st)
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.step(drain(e))
    r = rows(st)
    assert r["CP0"]["status"] == "open" and r["CP"]["status"] == "pending" and "chép guru" in r["CP"]["note"]
    assert CT.wallet_of(r["CP"]["note"]) == GURU
    e.put("buy2", 103, logs(trade(GURU, 1.0, 500, ts=T0 + 12, vsol=33_000_000_000, vtok=975_000_000_000_000)), T0 + 13)
    e.put("x", 104, logs(trade(W[0], 0.5, 100, ts=T0 + 16, vsol=33_500_000_000, vtok=960_000_000_000_000)), T0 + 16)
    e.step(drain(e))
    assert len(st.q("SELECT 1 FROM nc_paper WHERE cfg='CP'")) == 1                    # once per coin
    assert rows(st)["CP"]["status"] == "open"

    bal = {"v": 1000.0}

    def rpc(method, params):
        assert method == "getTokenAccountsByOwner" and params[0] == GURU and params[1] == {"mint": MINT}
        return {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"amount": str(int(bal["v"]))}}}}}}]}
    t = [T0 + 30]
    cw = CT.CopyWatch(e.bot, rpc, now=lambda: t[0])
    assert cw.poll_once() == 1
    bal["v"] = 400.0                                             # the wallet sold 60 %
    t[0] += CT.POLL_S + 1
    cw.poll_once()
    e.put("y", 105, logs(trade(W[1], 0.2, 50, ts=T0 + 50, vsol=33_700_000_000, vtok=955_000_000_000_000)), T0 + 50)
    e.step(drain(e))
    r = rows(st)
    assert abs(r["CP"]["sold"] - 0.6) < 1e-3 and r["CP"]["stage"] == 1 and r["CP"]["status"] == "open"
    bal["v"] = 0.0                                               # out
    t[0] += CT.POLL_S + 1
    cw.poll_once()
    e.put("z", 106, logs(trade(W[2], 0.2, 50, ts=T0 + 70, vsol=33_900_000_000, vtok=950_000_000_000_000)), T0 + 70)
    e.step(drain(e))
    r = rows(st)
    assert all(x["status"] == "closed" and x["reason"] == "ví gốc đã bán hết" for x in r.values())
    assert r["CP0"]["ratio"] > r["CP"]["ratio"]                  # the delay costs: CP bought higher


def test_restart_knows_the_copied_wallet(tmp_path):
    st, e = setup(tmp_path)
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.step(drain(e))
    bot = NB.PaperBot(st, lambda: T0 + 20)
    got = [p for ps in bot.pos.values() for p in ps if p["cfg"] in ("CP", "CP0")]
    assert len(got) == 2 and all(p["copy_wallet"] == GURU for p in got)


def test_the_list_shows_what_the_copied_trader_did(tmp_path):
    st, e = setup(tmp_path)
    e.put("dust", 101, logs(trade(GURU, 0.01, 10, ts=T0 + 5, vsol=30_010_000_000)), T0 + 6)
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.put("sell", 103, logs(trade(GURU, 1.5, 600, buy=False, ts=T0 + 40, vsol=31_000_000_000, vtok=1_038_000_000_000_000)), T0 + 41)
    e.step(drain(e))
    for p in e.bot.pos[MINT]:
        p["his_left"] = 0.4
    coins = [{"mint": MINT, "t_create": T0}, {"mint": "other", "t_create": T0}]
    CT.for_list(st, coins, {GURU: "guru"}, e.bot)
    a = coins[0]["copy"][0]
    assert a["label"] == "guru" and a["buys"] == 1 and a["buy_sol"] == 2.0 and a["sells"] == 1 and a["sell_sol"] == 1.5
    assert a["first_t"] == T0 + 10 and abs(a["first_mc_sol"] - 32_000_000_000 / 1_006_000_000_000_000 * 1e6) < 1e-6
    assert a["left"] == 0.4 and "copy" not in coins[1]


def test_the_copied_traders_coins_are_listed_past_the_newest_limit(tmp_path):
    from insiders import newcoins as N
    st, e = setup(tmp_path)
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.step(drain(e))
    assert CT.traded_mints(st, {GURU: "guru"}, T0) == [MINT]
    got = N.coins(st, mints=[MINT])
    assert [c["mint"] for c in got] == [MINT] and N.coins(st, mints=[]) == []


def test_the_page_knows_when_the_trader_sold_off_the_curve(tmp_path):
    st, e = setup(tmp_path)
    e.copy_wallets = {}                                          # no paper position: only the page's view
    st.db.execute("INSERT INTO nc_trade (mint, sig, wallet, buy, sol, tokens, price, t, slot, seen_at, dev, smart) "
                  "VALUES (?, 's1', ?, 1, 2.0, 1000, 3e-8, ?, 1, ?, 0, 0)", (MINT, GURU, T0 + 10, T0 + 11))
    st.db.commit()
    bal = {"v": 0.0}

    def rpc(method, params):
        return {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"amount": str(int(bal["v"]))}}}}}}]}
    cw = CT.CopyWatch(e.bot, rpc, now=lambda: T0 + 100, store=st, wallets_map={GURU: "guru"})
    assert cw.poll_once() == 1
    coins = [{"mint": MINT, "t_create": T0}]
    CT.for_list(st, coins, {GURU: "guru"}, e.bot, watch=cw)
    assert coins[0]["copy"][0]["left"] == 0.0                    # sold everything elsewhere (PumpSwap...)


def test_no_copy_over_one_million_mc(tmp_path, monkeypatch):
    st, e = setup(tmp_path)
    monkeypatch.setattr(CT, "COPY_MAX_MC_USD", 1_000.0)          # the curve tops out ~$29K: test the rule with a low line
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.step(drain(e))
    assert not rows(st) and e.bot.stat["copy_skipped_mc"] == 1


# -- off the curve (2026-11-29): the wallet's whole token list, every venue
DEXM = "92f4YuXA7FWrpxghHGRrViDZ236UE22Jv6wjdMkCpump"
SPAM = "5k5FYHGvyaFrzxC8CpmJuFjrd9LdRkThmK3QQsmPvyvy"


def acct(mint, ui):
    return {"account": {"data": {"parsed": {"info": {"mint": mint, "tokenAmount": {"uiAmountString": str(ui)}}}}}}


def scanner(st, e, held, info):
    def rpc(method, params):
        assert method == "getTokenAccountsByOwner" and params[0] == GURU
        if params[1]["programId"] != CT.TOKEN_PROGRAMS[1]:
            return {"value": []}
        return {"value": [acct(m, ui) for m, ui in held.items()]}
    t = [T0 + 100]
    cw = CT.CopyWatch(e.bot, rpc, now=lambda: t[0], store=st, wallets_map={GURU: "guru"})
    cw.info = lambda ms: {m: info[m] for m in ms if m in info}
    cw.on_buy = e.copy_hit
    return cw, t


INFO = {DEXM: {"id": DEXM, "symbol": "AI", "name": "All Inu", "usdPrice": 3e-5, "mcap": 30_000, "liquidity": 6_000},
        SPAM: {"id": SPAM, "symbol": "Ban", "usdPrice": 1.0, "mcap": 1e6, "liquidity": 0}}


def test_a_dex_buy_is_seen_from_the_token_list_and_copied_at_the_jupiter_price(tmp_path):
    st, e = setup(tmp_path)
    held = {SPAM: 100.0}
    cw, t = scanner(st, e, held, INFO)
    assert cw.scan_once() == 0                                   # the first read is the baseline
    held[DEXM] = 26_000_000.0                                    # bought ~$780 on PumpSwap
    held[SPAM] = 900.0                                           # spam pushed in: no pool -> skipped
    t[0] += CT.SCAN_S
    assert cw.scan_once() == 1 and cw.stat["spam_skipped"] == 1
    ev = st.q("SELECT * FROM nc_copy_ev")
    assert len(ev) == 1 and ev[0]["buy"] == 1 and ev[0]["mint"] == DEXM and abs(ev[0]["usd"] - 780) < 1e-6
    p = [p for p in e.bot.pos[DEXM] if p["cfg"] == "CP"][0]
    assert p["mode"] == "ext" and p["status"] == "open" and p["copy_wallet"] == GURU and "trên sàn" in p["note"]
    assert CT.wallet_of(p["note"]) == GURU
    held[DEXM] = 6_500_000.0                                     # sold 75 %
    t[0] += CT.SCAN_S + CT.FIRST_POLL_S
    assert cw.scan_once() == 1
    assert abs(p["his_left"] - 0.25) < 1e-9
    e.bot.px[DEXM] = (6e-5, e.bot.now())                          # the price doubled
    e.bot.tick(st.db, {}, e.bot.now())
    assert abs(p["sold"] - 0.75) < 1e-6 and p["status"] == "open"
    # the page: the coin is listed (stub: the stream never saw it) with the DEX buy and sell
    assert CT.traded_mints(st, {GURU: "guru"}, T0) == [DEXM]
    rows = CT.stub_rows(st, [DEXM], 100.0)
    assert rows[0]["symbol"] == "AI" and rows[0]["stub"] and abs(rows[0]["mc_sol"] - 300) < 1e-6
    CT.for_list(st, rows, {GURU: "guru"}, e.bot, since=T0, watch=cw, sol_usd=100.0)
    a = rows[0]["copy"][0]
    assert a["dex"] and a["buys"] == 1 and a["sells"] == 1 and abs(a["first_mc_sol"] - 300) < 1e-6 and abs(a["left"] - 0.25) < 1e-9


def test_a_dex_buy_over_one_million_mc_is_not_copied(tmp_path):
    st, e = setup(tmp_path)
    held = {}
    info = {DEXM: dict(INFO[DEXM], mcap=2_000_000)}
    cw, t = scanner(st, e, held, info)
    cw.scan_once()
    held[DEXM] = 26_000_000.0
    t[0] += CT.SCAN_S
    assert cw.scan_once() == 1                                   # shown on the page
    assert DEXM not in e.bot.pos and e.bot.stat["copy_skipped_mc"] == 1


def test_a_curve_buy_the_stream_missed_is_copied_on_the_curve(tmp_path):
    st, e = setup(tmp_path)
    e.put("x", 101, logs(trade(W[0], 0.5, 100, ts=T0 + 5, vsol=30_500_000_000, vtok=1_055_000_000_000_000)), T0 + 6)
    e.step(drain(e))                                             # the coin trades on the curve
    held = {}
    cw, t = scanner(st, e, held, {MINT: {"id": MINT, "symbol": "FOX", "usdPrice": 3e-6, "mcap": 3_000, "liquidity": 5_000}})
    cw.scan_once()
    held[MINT] = 100_000_000.0                                   # $300 of the coin still on the curve
    t[0] += CT.SCAN_S
    cw.scan_once()
    r = rows(st)
    assert r["CP"]["status"] == "pending" and r["CP0"]["status"] == "open"   # the curve path, not the price feed


def test_a_buy_with_a_small_pool_is_kept(tmp_path):
    st, e = setup(tmp_path)
    held = {}
    cw, t = scanner(st, e, held, {DEXM: dict(INFO[DEXM], liquidity=2_050)})   # INSIDOOR, 2026-11-29: a $2K pool
    cw.scan_once()
    held[DEXM] = 10_000_000.0                                    # $300
    t[0] += CT.SCAN_S
    assert cw.scan_once() == 1 and cw.stat["spam_skipped"] == 0


def test_split_small_buys_add_up(tmp_path):
    st, e = setup(tmp_path)
    held = {}
    cw, t = scanner(st, e, held, INFO)
    cw.scan_once()
    held[DEXM] = 1_000_000.0                                     # $30: under COPY_MIN_USD
    t[0] += CT.SCAN_S
    assert cw.scan_once() == 0
    held[DEXM] = 2_000_000.0                                     # another $30: $60 since the last kept read
    t[0] += CT.SCAN_S
    assert cw.scan_once() == 1
    ev = st.q("SELECT * FROM nc_copy_ev")
    assert len(ev) == 1 and abs(ev[0]["usd"] - 60) < 1e-6


def test_a_buy_during_a_restart_is_seen_from_the_saved_token_list(tmp_path):
    st, e = setup(tmp_path)
    held = {}
    path = str(tmp_path / "copy_base.json")
    cw, t = scanner(st, e, held, INFO)
    cw.base_path = path
    cw.scan_once()                                               # baseline, saved
    held[DEXM] = 26_000_000.0                                    # bought while the server restarts
    cw2 = CT.CopyWatch(e.bot, cw.rpc, now=lambda: t[0] + CT.SCAN_S, store=st, wallets_map={GURU: "guru"}, base_path=path)
    cw2.info = cw.info
    assert cw2.stat["base_loaded"] == 1
    assert cw2.scan_once() == 1


def test_winner_alert_only_when_two_watched_wallets_buy_the_same_coin(tmp_path):
    """Owner 2026-12-03: Telegram only when 2 different copied wallets bought the same coin (one line per coin, sent
    at the second wallet's buy); one wallet alone, even a big buy, sends nothing. MC <= $50K still required."""
    from insiders import site as S
    assert sum(1 for v in CT.DEFAULT_WALLETS.values() if v.startswith(CT.WIN_LABEL)) == 5
    st, e = setup(tmp_path)
    e.copy_wallets = {GURU: CT.WIN_LABEL + " test", W[0]: "guru"}
    sent = []
    e.bot.on_copy = S.win_alert(sent.append, CT.WIN_LABEL, CT.WIN_ALERT_MIN_SOL)
    e.put("buy", 102, logs(trade(GURU, 2.0, 1000, ts=T0 + 10, vsol=32_000_000_000, vtok=1_006_000_000_000_000)), T0 + 11)
    e.step(drain(e))
    assert not sent                                              # one wallet: nothing
    e.put("b2", 103, logs(trade(W[0], 2.5, 1000, ts=T0 + 12, vsol=34_000_000_000, vtok=950_000_000_000_000)), T0 + 13)
    e.step(drain(e))
    assert len(sent) == 1 and "2 ví theo dõi cùng mua" in sent[0] and MINT in sent[0] and "guru" in sent[0] and "2.00 SOL" in sent[0]
    clock = [1000.0]
    out = []
    n = S.win_alert(out.append, CT.WIN_LABEL, 1.0, max_mc=CT.WIN_ALERT_MAX_MC, now=lambda: clock[0])
    n("A", "wa", "M1", "FOX", "mua 1.2 SOL", 1.2, 30_000)
    n("A", "wa", "M1", "FOX", "mua lại", 1.2, 30_000)          # the same wallet again: still one wallet
    assert not out
    clock[0] += 1801
    n("B", "wb", "M1", "FOX", "mua 1 SOL", 1.0, 30_000)        # too late after A: not a group
    assert not out
    n("C", "wc", "M1", "FOX", "mua 1 SOL", 1.0, 120_000)       # a group, but the MC is over $50K
    assert not out
    n("D", "wd", "M1", "FOX", "mua 1 SOL", 1.0, 40_000)
    n("E", "we", "M1", "FOX", "mua 1 SOL", 1.0, 40_000)        # one line per coin
    assert len(out) == 1 and "3 ví" in out[0] and CT.WIN_ALERT_MAX_MC == 50_000
    two = []
    m = S.win_alert(two.append, CT.WIN_LABEL, CT.WIN_ALERT_MIN_SOL, CT.WIN_ALERT_MAX_MC)
    m("A", "wa", "M2", "X", "mua 3 SOL", 3.0, 20_000)
    m("B", "wb", "M2", "X", "mua 1.9 SOL", 1.9, 20_000)   # owner: each buy >= 2 SOL
    assert not two and CT.WIN_ALERT_MIN_SOL == 2.0
    m("C", "wc", "M2", "X", "mua 2 SOL", 2.0, 20_000)
    assert len(two) == 1 and "1.9" not in two[0]
