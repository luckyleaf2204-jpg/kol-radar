"""The "Điểm chú ý" score and the PAPER bot (nothing is signed or sent). Synthetic pump.fun logs, no network."""
import json

from insiders import ncbot as B
from insiders import pumplog as P
from test_newcoins import DEV, MINT, T0, W, create, drain, eng, logs, trade


def addr(i: int) -> str:
    """A valid base58 address (32 bytes) for buyer i."""
    n, out = int.from_bytes((i + 7).to_bytes(4, "big") * 8, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = P._ALPH[r] + out
    return out


def test_curve_math_charges_fee_and_price_impact_both_ways():
    vsol, vtok = 30_000_000_000, 1_073_000_000_000_000
    tok = B.tokens_for(1.0, vsol, vtok)
    back = B.sol_for(tok, vsol + 1e9 * (1 - B.FEE), vtok - tok)        # sell right back on the curve it moved
    assert 0.97 < back < 0.976                                           # two fees (~2.5 %), no free money
    assert B.tokens_for(10.0, vsol, vtok) < 10 * tok                     # a bigger buy gets a worse price


def test_gates_exclude_bundles_dev_sales_and_concentration():
    f = {"dev_sold": False, "dev_share": 0.02, "bundle_share": 0.05, "top10_share": 0.3, "sell_ratio": 0.4, "buyers": 40}
    assert B.gates(f) == []
    assert B.gates({**f, "dev_sold": True}) == []                         # shown as a warning, no longer a gate (replay)
    assert B.gates({**f, "bundle_share": 0.35})[0].startswith("bundle")
    assert B.gates({**f, "top10_share": 0.6})[0].startswith("10 ví lớn")
    assert B.gates({**f, "buyers": 4})[0].startswith("mới 4")


def test_score_rewards_curve_momentum_buyers_and_independent_watched_groups():
    f = {"sol_per_min": 4.0, "buyers_per_min": 15, "sell_ratio": 0.3, "w_groups": 0, "w_verified_independent": 0}
    assert B.score(f)[0] == 65
    assert B.score({**f, "w_groups": 1})[0] == 77 and B.score({**f, "w_groups": 2})[0] == 90
    assert B.score({**f, "sol_per_min": 0.4, "buyers_per_min": 1.5, "sell_ratio": 0.9})[0] == 6


def _strong(tmp_path, monkeypatch, now):
    monkeypatch.setattr(B, "SCORE_MIN", 55)
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 250.0
    e.put("c", 100, logs(create()), T0 + 1)
    vs, vt = 30_000_000_000, 1_073_000_000_000_000
    for i in range(40):                                                  # 40 buyers in the first minute, the curve fills
        vs += 400_000_000
        vt -= 12_000_000_000_000
        e.put(f"b{i}", 101 + i, logs(trade(W[i % 7] if i < 7 else addr(i), 0.4, 12_000_000, ts=T0 + 1 + i, vsol=vs, vtok=vt)), T0 + 2 + i)
    e.step(drain(e))
    now[0] = T0 + 61
    e.step([])
    return st, e, vs, vt


def test_a_strong_coin_gets_scored_and_paper_bought_after_the_latency(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    sc = st.q("SELECT * FROM nc_score WHERE mint=?", (MINT,))
    assert [r["chk"] for r in sc] == [60] and json.loads(sc[0]["features"])["buyers"] >= 10
    assert json.loads(st.q("SELECT evidence FROM nc_signal WHERE mint=? AND kind='SCORE'", (MINT,))[0]["evidence"])["score"] >= 55
    pos = st.q("SELECT * FROM nc_paper WHERE mint=?", (MINT,))
    assert {p["cfg"] for p in pos} == set(B.OPEN_PLANS) and {p["status"] for p in pos if p["cfg"] != "DD"} == {"pending"}
    assert next(p for p in pos if p["cfg"] == "DD")["status"] == "wait"                 # DD: the X / sniper check first
    assert abs(pos[0]["size_sol"] - 10 / 250) < 1e-9                     # ~10 USD in SOL at the entry
    e.put("x1", 300, logs(trade(W[0], 0.2, 5_000_000, ts=T0 + 63, vsol=vs, vtok=vt)), T0 + 63)   # before the latency: no fill
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper WHERE cfg != 'DD'")} == {"pending"}
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper WHERE cfg != 'DD'")} == {"open"}
    e.put("x3", 302, logs(trade(W[2], 5.0, 1_000_000, ts=T0 + 90, vsol=vs * 2, vtok=vt // 2)), T0 + 90)   # ~x4
    e.step(drain(e))
    b = st.q("SELECT * FROM nc_paper WHERE cfg='B'")[0]
    assert b["status"] == "closed" and b["reason"].startswith("chốt lời") and b["ratio"] > 2
    ep = st.q("SELECT * FROM nc_paper WHERE cfg='E'")[0]
    assert ep["status"] == "open" and ep["stage"] == 1 and ep["sold"] == 0.5 and ep["got_sol"] > ep["size_sol"]   # stake back
    rep = B.report(st)
    assert rep["configs"]["B"]["closed"] == 1 and rep["configs"]["B"]["pnl_sol"] > 0 and rep["configs"]["E"]["partial"] == 1


def test_scale_out_rides_past_graduation_on_the_price_feed_and_trails(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    ep = next(p for p in e.bot.pos[MINT] if p["cfg"] == "E")
    usd_at_entry = ep["entry_price"] * 250                              # token price in USD at the fill
    e.coins[MINT].migrated = True                                        # graduates: leaves the curve
    now[0] = T0 + 100
    e.step([])
    assert ep["mode"] == "ext" and ep["status"] == "open" and e.bot.ext_mints() == [MINT]
    for mult, expect_stage in ((3.0, 1), (12.0, 2), (20.0, 2)):            # x3 -> half sold; x12 -> 25 % more; rides to x20
        e.bot.px[MINT] = (usd_at_entry * mult, e.now())
        now[0] += 60
        e.step([])
        assert ep["stage"] == expect_stage and ep["status"] == "open"
    e.bot.px[MINT] = (usd_at_entry * 11.0, e.now())                      # -45 % from the x20 peak: trailing stop
    now[0] += 60
    e.step([])
    r = st.q("SELECT * FROM nc_paper WHERE cfg='E'")[0]
    assert r["status"] == "closed" and r["reason"].startswith("trailing") and r["ratio"] > 5   # 0.5*3 + 0.25*12 + 0.25*11 (less fees)


def test_a_plain_plan_is_sold_at_the_pools_first_price_after_graduation(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    bp = next(p for p in e.bot.pos[MINT] if p["cfg"] == "B")
    usd_at_entry = bp["entry_price"] * 250
    e.coins[MINT].migrated = True                                        # graduates: the last curve price is NOT the exit
    now[0] = T0 + 100
    e.step([])
    assert bp["mode"] == "grad" and bp["status"] == "open" and MINT in e.bot.ext_mints()
    e.bot.px[MINT] = (usd_at_entry * 0.6, e.now())                      # the pool opens 40 % lower
    now[0] += 20
    e.step([])
    r = st.q("SELECT * FROM nc_paper WHERE cfg='B'")[0]
    assert r["status"] == "closed" and r["reason"].startswith("tốt nghiệp") and 0.55 < r["ratio"] < 0.6


def test_a_graduated_position_without_a_pool_price_is_booked_at_half(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    bp = next(p for p in e.bot.pos[MINT] if p["cfg"] == "B")
    e.coins[MINT].migrated = True
    now[0] = T0 + 100
    e.step([])
    last = bp["last_m"]
    now[0] += B.EXT_STALE_S + 1
    e.step([])
    r = st.q("SELECT * FROM nc_paper WHERE cfg='B'")[0]
    assert r["status"] == "closed" and "không có giá pool" in r["reason"] and r["ratio"] < last * 0.51


def test_scale_out_stop_loss_before_x2(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.put("x3", 302, logs(trade(W[2], 5.0, 1_000_000, buy=False, ts=T0 + 90, vsol=int(vs * 0.75), vtok=int(vt / 0.75))), T0 + 90)
    e.step(drain(e))
    r = st.q("SELECT * FROM nc_paper WHERE cfg='E'")[0]
    assert r["status"] == "closed" and r["reason"] == "cắt lỗ -35%" and r["ratio"] < 0.65


def test_a_dev_sale_is_shown_but_no_longer_excludes(tmp_path):
    now = [T0 + 5]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("d", 101, logs(trade(DEV, 1.0, 30_000_000)), T0 + 2)
    for i in range(30):
        e.put(f"b{i}", 102 + i, logs(trade(addr(i), 1.0, 10_000_000, ts=T0 + 3 + i)), T0 + 3 + i)
    e.put("s", 140, logs(trade(DEV, 1.0, 30_000_000, buy=False, ts=T0 + 40)), T0 + 40)
    e.step(drain(e))
    now[0] = T0 + 61
    e.step([])
    r = st.q("SELECT pass, gates, features FROM nc_score WHERE mint=?", (MINT,))[0]
    assert "dev đã bán" not in json.loads(r["gates"]) and json.loads(r["features"])["dev_sold"] is True


def test_positions_show_bought_sold_held_and_price_now(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.put("x3", 302, logs(trade(W[2], 5.0, 1_000_000, ts=T0 + 90, vsol=vs * 2, vtok=vt // 2)), T0 + 90)   # ~x4: E sold half
    e.step(drain(e))
    rows = {p["cfg"]: p for p in B.positions(st, e)}
    ep = rows["E"]
    assert ep["status"] == "open" and ep["sold_pct"] == 50 and ep["held_pct"] == 50 and ep["size_usd"] == 10.0
    assert ep["got_sol"] > ep["size_sol"] and ep["now_mult"] > 3 and ep["now_total"] > 2.5 and ep["entry_mc_sol"]
    assert rows["B"]["status"] == "closed" and rows["B"]["held_pct"] == 0 and rows["B"]["ratio"] > 2


def test_fixed_costs_are_in_the_result_and_the_real_fills_sit_beside_the_paper(tmp_path):
    from insiders import track as T
    assert abs(B.fixed_cost(0, True) - 2 * B.TX_SOL) < 1e-12      # buy + one sell (the token account's rent comes back)
    assert abs(B.fixed_cost(2, True) - 4 * B.TX_SOL) < 1e-12      # buy + x2 + x5 + the last sell
    assert abs(B.fixed_cost(0, False) - (B.RENT_SOL + B.TX_SOL)) < 1e-12          # still open: the rent is locked
    st = T.Store(tmp_path / "db.sqlite")
    st.x("INSERT INTO nc_paper (id, mint, symbol, cfg, signal_t, score, minute, size_sol, status, entry_price, ratio, reason, sold, got_sol, stage, mode) "
         "VALUES (1, 'M', 'X', 'E', 1, 70, 3, 0.04, 'closed', 0.00000004, 1.5, 'trailing', 1, 0.063, 1, 'curve')")
    st.x("INSERT INTO live_order (pos_id, mint, kind, t, status, dry, sol, tokens) VALUES (1, 'M', 'buy', 1, 'ok', 0, 0.0421, 1000000000000)")
    st.x("INSERT INTO live_order (pos_id, mint, kind, t, status, dry, sol, tokens) VALUES (1, 'M', 'sell_all', 2, 'ok', 0, 0.0600, 1000000000000)")
    x = B.positions(st)[0]
    assert x["live"]["dry"] is False and abs(x["live"]["entry_vs_paper"] - (0.0421 / 1e6 / 0.00000004 - 1)) < 1e-3   # paid 5 % more
    assert abs(x["live"]["result"] - (0.06 / 0.0421 - 1)) < 1e-4 and x["live"]["sells"] == 1


# ---------------------------------------------------------------------------------------------------------- plan DD
def test_x_link_kinds():
    assert B.x_link(None) == ("none", None)
    assert B.x_link("https://x.com/devguy") == ("profile", "devguy")
    assert B.x_link("https://twitter.com/devguy/") == ("profile", "devguy")
    assert B.x_link("https://x.com/elonmusk/status/123?s=20") == ("tweet", "elonmusk")
    assert B.x_link("https://x.com/i/communities/1789") == ("community", "1789")
    assert B.x_link("https://x.com/search?q=abc")[0] == "other"
    assert B.x_link("https://t.me/group")[0] == "other"


def test_xcheck_without_api_needs_an_own_profile():
    xc = B.XCheck(meta=lambda uri: {"twitter": uri})
    assert xc.check("https://x.com/devguy")["ok"] is True
    assert xc.check("https://x.com/someone/status/1")["ok"] is False
    assert xc.check(None)["ok"] is False and B.XCheck(meta=lambda u: None).check("u")["ok"] is False
    assert xc.check("https://x.com/retrofunlive/status/9", ("Retro", "Retro"))["ok"] is True     # the project's own post
    assert xc.check("https://x.com/elonmusk/status/9", ("Retro", "Retro"))["ok"] is False
    assert B.own_handle("carrysolfun", ("CARRY", "Carry the bag")) and not B.own_handle("cnn", ("AI", "Ai"))


def test_xcheck_with_api_needs_an_account_that_has_been_active():
    class X:
        enabled = True

        def __init__(self, u):
            self.u = u

        def user(self, h, fields=""):
            return self.u
    old = {"created_at": "2020-01-01T00:00:00Z", "public_metrics": {"tweet_count": 500, "followers_count": 900}}
    new = {"created_at": "2099-01-01T00:00:00Z", "public_metrics": {"tweet_count": 3, "followers_count": 1}}
    meta = lambda uri: {"twitter": "https://x.com/devguy"}
    assert B.XCheck(meta, X(old)).check("u")["ok"] is True
    assert B.XCheck(meta, X(new)).check("u")["ok"] is False
    assert B.XCheck(meta, X(None)).check("u")["ok"] is False                     # suspended / gone


def _dd(tmp_path, monkeypatch, now, x_ok=True, hot=False):
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    dd = next(p for p in e.bot.pos[MINT] if p["cfg"] == "DD")
    e.bot.xcheck.res[MINT] = {"kind": "profile", "ok": x_ok, "why": "có X @dev" if x_ok else "dev không gắn X"}
    c = e.coins[MINT]
    c.snipe5.clear(), c.slot_buyers.clear(), c.tx_buyers.clear()          # the fixture's first-seconds buyers: not snipers here
    if hot:                                                              # 3 snipers holding 6 % of the supply
        for i, w in enumerate((addr(900), addr(901), addr(902))):
            c.snipe5.add(w)
            c.hold[w] = 0.02 * P.SUPPLY
        c.row["mc_sol"] = 200.0                                          # 200 SOL x 250 USD = 50K USD > 10K
    return st, e, vs, vt, dd, c


def test_dd_skips_a_coin_without_its_own_x(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt, dd, c = _dd(tmp_path, monkeypatch, now, x_ok=False)
    now[0] += 1
    e.step([])
    assert dd["status"] == "closed" and dd["ratio"] is None and "không gắn X" in dd["reason"]


def test_dd_enters_at_once_when_x_is_ok_and_snipers_are_gone(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt, dd, c = _dd(tmp_path, monkeypatch, now)
    now[0] += 1
    e.step([])
    assert dd["status"] == "pending" and dd["due_t"] == now[0] + B.LATENCY_S
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=now[0] + 11, vsol=vs, vtok=vt)), now[0] + 11)
    e.step(drain(e))
    assert dd["status"] == "open"


def test_dd_waits_while_snipers_hold_above_10k_then_enters_after_they_dump(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt, dd, c = _dd(tmp_path, monkeypatch, now, hot=True)
    now[0] += 1
    e.step([])
    assert dd["status"] == "wait" and "sniper" in dd["reason"]
    for w in list(c.snipe5)[:2]:                                         # two of them sell everything
        c.hold[w] = 0.0
    now[0] += 120
    e.step([])
    assert dd["status"] == "pending"
    assert "chờ" in st.q("SELECT note FROM nc_paper WHERE id=?", (dd["id"],))[0]["note"]


def test_dd_gives_up_when_snipers_never_dump(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e, vs, vt, dd, c = _dd(tmp_path, monkeypatch, now, hot=True)
    now[0] += B.DD_WAIT_S + 5
    e.step([])
    assert dd["status"] == "closed" and dd["ratio"] is None and "quá 30 phút" in dd["reason"]


def test_livebot_ignores_dd(tmp_path, monkeypatch):
    from insiders import livebot
    assert "if p.get(\"cfg\") != \"E\"" in open(livebot.__file__, encoding="utf-8").read()   # real money follows E only


def _f(tmp_path, now, vsol=30_500_000_000, vtok=1_055_000_000_000_000, last=T0 + 40):
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 250.0
    e.put("c", 100, logs(create()), T0 + 1)
    e.put("b1", 101, logs(trade(W[0], 0.5, 18_000_000, ts=last, vsol=vsol, vtok=vtok)), last + 1)
    e.step(drain(e))
    now[0] = T0 + 46
    e.step([])
    return st, e


def test_plan_f_buys_any_live_coin_at_45s_in_the_mc_band_and_stops_at_minus_20(tmp_path):
    now = [T0 + 41]
    st, e = _f(tmp_path, now)                                            # ~29 SOL x 250 USD = ~7K USD
    f = st.q("SELECT * FROM nc_paper WHERE cfg='F'")
    assert len(f) == 1 and f[0]["status"] == "pending" and f[0]["due_t"] == T0 + 46 + B.F_LATENCY_S and "MC $7" in f[0]["note"]
    assert not st.q("SELECT 1 FROM nc_paper WHERE cfg != 'F'")           # no SCORE: the other plans stay out
    e.put("x1", 300, logs(trade(W[1], 0.1, 3_000_000, ts=T0 + 50, vsol=30_500_000_000, vtok=1_055_000_000_000_000)), T0 + 50)
    e.step(drain(e))
    assert st.q("SELECT status FROM nc_paper WHERE cfg='F'")[0]["status"] == "open"
    e.put("x2", 301, logs(trade(W[2], 2.0, 300_000_000, buy=False, ts=T0 + 60, vsol=27_000_000_000, vtok=1_190_000_000_000_000)), T0 + 60)
    e.step(drain(e))
    p = st.q("SELECT * FROM nc_paper WHERE cfg='F'")[0]
    assert p["status"] == "closed" and p["reason"] == "cắt lỗ -20%" and p["ratio"] < 0.8
    assert B.report(st)["configs"]["F"]["closed"] == 1


def test_plan_f_skips_coins_out_of_the_band_or_already_quiet(tmp_path):
    now = [T0 + 41]
    st, _ = _f(tmp_path / "a", now, vsol=60_000_000_000, vtok=536_000_000_000_000)   # ~28K USD
    assert not st.q("SELECT 1 FROM nc_paper WHERE cfg='F'")
    now2 = [T0 + 5]
    st2, e2 = eng(tmp_path / "c")
    e2.now = lambda: now2[0]
    e2.sol_usd = 250.0
    e2.put("c", 100, logs(create()), T0 + 1)
    e2.step(drain(e2))
    e2.coins[MINT].last_t = T0 - 100                                     # last trade long ago: not alive
    now2[0] = T0 + 46
    e2.step([])
    assert not st2.q("SELECT 1 FROM nc_paper WHERE cfg='F'")


def test_plan_m_needs_its_own_x_and_mc_5_to_7k_then_sells_half_at_x2(tmp_path):
    now = [T0 + 2]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 100.0                                                    # MC 60 SOL = $6K
    e.put("c", 100, logs(create()), T0 + 1)
    k = 30_000_000_000 * 1_073_000_000_000_000
    vs = int((60 / 1e9 * k / 1e6 * 1e9) ** 0.5)                         # curve state at price 60 SOL / 1e9 tokens
    e.put("b1", 101, logs(trade(W[0], 1.0, 1, ts=T0 + 20, vsol=vs, vtok=k // vs)), T0 + 21)
    now[0] = T0 + 22
    e.step(drain(e))
    m = st.q("SELECT * FROM nc_paper WHERE cfg='M'")
    assert len(m) == 1 and m[0]["status"] == "wait" and "MC $6" in m[0]["note"]
    e.bot.xcheck.res[MINT] = {"kind": "profile", "ok": True, "why": "có X @fox"}
    e.step([])
    assert st.q("SELECT status FROM nc_paper WHERE cfg='M'")[0]["status"] == "pending"
    e.put("b2", 102, logs(trade(W[1], 0.1, 1, ts=T0 + 30, vsol=vs, vtok=k // vs)), T0 + 30)
    now[0] = T0 + 30
    e.step(drain(e))
    assert st.q("SELECT status FROM nc_paper WHERE cfg='M'")[0]["status"] == "open"
    vs2 = int(vs * 1.5)                                                  # price x2.25
    e.put("b3", 103, logs(trade(W[2], 5.0, 1, ts=T0 + 40, vsol=vs2, vtok=k // vs2)), T0 + 40)
    now[0] = T0 + 40
    e.step(drain(e))
    p = st.q("SELECT * FROM nc_paper WHERE cfg='M'")[0]
    assert p["status"] == "open" and p["stage"] == 1 and p["sold"] == 0.5


def test_plan_m_skips_without_own_x_and_coins_that_went_higher(tmp_path):
    now = [T0 + 2]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 100.0
    e.put("c", 100, logs(create()), T0 + 1)
    k = 30_000_000_000 * 1_073_000_000_000_000
    vs = int((60 / 1e9 * k / 1e6 * 1e9) ** 0.5)
    e.put("b1", 101, logs(trade(W[0], 1.0, 1, ts=T0 + 20, vsol=vs, vtok=k // vs)), T0 + 21)
    now[0] = T0 + 22
    e.step(drain(e))
    e.bot.xcheck.res[MINT] = {"kind": "tweet", "ok": False, "why": "chỉ gắn bài đăng của người khác (@x)"}
    e.step([])
    assert st.q("SELECT reason FROM nc_paper WHERE cfg='M'")[0]["reason"].startswith("không vào: chỉ gắn")
    st2, e2 = eng(tmp_path / "b")
    e2.now = lambda: now[0]
    e2.sol_usd = 100.0
    e2.put("c", 100, logs(create()), T0 + 1)
    vh = int((150 / 1e9 * k / 1e6 * 1e9) ** 0.5)                        # MC $15K first, then back to $6K
    e2.put("b1", 101, logs(trade(W[0], 3.0, 1, ts=T0 + 10, vsol=vh, vtok=k // vh)), T0 + 11)
    e2.put("b2", 102, logs(trade(W[1], 2.0, 1, buy=False, ts=T0 + 20, vsol=vs, vtok=k // vs)), T0 + 21)
    e2.step(drain(e2))
    assert not st2.q("SELECT 1 FROM nc_paper WHERE cfg='M'")


def test_only_the_active_plans_open_new_positions(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "ACTIVE", frozenset({"X", "W"}))              # the owner's 2026-11-28 choice
    now = [T0 + 5]
    st, e, vs, vt = _strong(tmp_path, monkeypatch, now)
    assert st.q("SELECT * FROM nc_signal WHERE mint=? AND kind='SCORE'", (MINT,))                # the signal stays
    assert st.q("SELECT * FROM nc_paper WHERE cfg IN ('E', 'B', 'DD', 'F', 'M')") == []          # no new E / B / DD / F / M


def test_report_lists_only_running_plans_and_stopped_ones_still_open(tmp_path, monkeypatch):
    """Owner 2026-12-10: the bot table hides stopped plans unless they still hold a position."""
    from insiders import ncbot as NB
    from insiders.track import Store
    s = Store(tmp_path / "r.db")
    monkeypatch.setattr(NB, "ACTIVE", frozenset({"X", "XG"}))
    stopped = [k for k in NB.CONFIGS if k not in NB.ACTIVE][:2]
    assert len(stopped) == 2
    s.x("INSERT INTO nc_paper (mint, cfg, signal_t, size_sol, status, ratio) VALUES ('m1', ?, 10, 0.1, 'closed', 1.1)", (stopped[0],))
    s.x("INSERT INTO nc_paper (mint, cfg, signal_t, size_sol, status) VALUES ('m2', ?, 10, 0.1, 'open')", (stopped[1],))
    c = NB.report(s, 0)["configs"]
    assert stopped[0] not in c and stopped[1] in c and all(k in c for k in NB.ACTIVE if k in NB.CONFIGS)
