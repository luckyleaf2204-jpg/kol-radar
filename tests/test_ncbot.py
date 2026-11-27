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
    assert {p["cfg"] for p in pos} == set(B.OPEN_PLANS) and {p["status"] for p in pos} == {"pending"}
    assert abs(pos[0]["size_sol"] - 10 / 250) < 1e-9                     # ~10 USD in SOL at the entry
    e.put("x1", 300, logs(trade(W[0], 0.2, 5_000_000, ts=T0 + 63, vsol=vs, vtok=vt)), T0 + 63)   # before the latency: no fill
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper")} == {"pending"}
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper")} == {"open"}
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
    assert abs(B.fixed_cost(0, True) - (B.RENT_SOL + 2 * B.TX_SOL)) < 1e-12      # buy + one sell + the token account
    assert abs(B.fixed_cost(2, True) - (B.RENT_SOL + 4 * B.TX_SOL)) < 1e-12      # buy + x2 + x5 + the last sell
    st = T.Store(tmp_path / "db.sqlite")
    st.x("INSERT INTO nc_paper (id, mint, symbol, cfg, signal_t, score, minute, size_sol, status, entry_price, ratio, reason, sold, got_sol, stage, mode) "
         "VALUES (1, 'M', 'X', 'E', 1, 70, 3, 0.04, 'closed', 0.00000004, 1.5, 'trailing', 1, 0.063, 1, 'curve')")
    st.x("INSERT INTO live_order (pos_id, mint, kind, t, status, dry, sol, tokens) VALUES (1, 'M', 'buy', 1, 'ok', 0, 0.0421, 1000000000000)")
    st.x("INSERT INTO live_order (pos_id, mint, kind, t, status, dry, sol, tokens) VALUES (1, 'M', 'sell_all', 2, 'ok', 0, 0.0600, 1000000000000)")
    x = B.positions(st)[0]
    assert x["live"]["dry"] is False and abs(x["live"]["entry_vs_paper"] - (0.0421 / 1e6 / 0.00000004 - 1)) < 1e-3   # paid 5 % more
    assert abs(x["live"]["result"] - (0.06 / 0.0421 - 1)) < 1e-4 and x["live"]["sells"] == 1
