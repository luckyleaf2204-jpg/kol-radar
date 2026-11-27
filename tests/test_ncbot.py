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
    assert B.gates({**f, "dev_sold": True}) == ["dev đã bán"]
    assert B.gates({**f, "bundle_share": 0.35})[0].startswith("bundle")
    assert B.gates({**f, "top10_share": 0.6})[0].startswith("10 ví lớn")
    assert B.gates({**f, "buyers": 4})[0].startswith("mới 4")


def test_score_rewards_curve_momentum_buyers_and_independent_watched_groups():
    f = {"sol_per_min": 4.0, "buyers_per_min": 15, "sell_ratio": 0.3, "w_groups": 0, "w_verified_independent": 0}
    assert B.score(f)[0] == 65
    assert B.score({**f, "w_groups": 1})[0] == 77 and B.score({**f, "w_groups": 2})[0] == 90
    assert B.score({**f, "sol_per_min": 0.4, "buyers_per_min": 1.5, "sell_ratio": 0.9})[0] == 6


def test_a_strong_coin_gets_scored_and_paper_bought_after_the_latency(tmp_path, monkeypatch):
    now = [T0 + 5]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.put("c", 100, logs(create()), T0 + 1)
    vs, vt = 30_000_000_000, 1_073_000_000_000_000
    for i in range(40):                                                  # 40 buyers in the first minute, the curve fills
        vs += 400_000_000
        vt -= 12_000_000_000_000
        e.put(f"b{i}", 101 + i, logs(trade(W[i % 7] if i < 7 else addr(i), 0.4, 12_000_000,
                                           ts=T0 + 1 + i, vsol=vs, vtok=vt)), T0 + 2 + i)
    e.step(drain(e))
    now[0] = T0 + 61
    e.step([])
    sc = st.q("SELECT * FROM nc_score WHERE mint=?", (MINT,))
    assert [r["chk"] for r in sc] == [60] and json.loads(sc[0]["features"])["buyers"] >= 10
    sig = st.q("SELECT evidence FROM nc_signal WHERE mint=? AND kind='SCORE'", (MINT,))
    assert sig and json.loads(sig[0]["evidence"])["score"] >= B.SCORE_MIN
    pos = st.q("SELECT * FROM nc_paper WHERE mint=?", (MINT,))
    assert {p["cfg"] for p in pos} == set(B.CONFIGS) and {p["status"] for p in pos} == {"pending"}
    # a trade before the latency is over does not fill; the first one after it does, at its curve state
    e.put("x1", 300, logs(trade(W[0], 0.2, 5_000_000, ts=T0 + 63, vsol=vs, vtok=vt)), T0 + 63)
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper")} == {"pending"}
    e.put("x2", 301, logs(trade(W[1], 0.2, 5_000_000, ts=T0 + 75, vsol=vs, vtok=vt)), T0 + 75)
    e.step(drain(e))
    assert {p["status"] for p in st.q("SELECT status FROM nc_paper")} == {"open"}
    # the price triples: plans with a take-profit at x1.5 / x2 / x3 close; the stops do not
    e.put("x3", 302, logs(trade(W[2], 5.0, 1_000_000, ts=T0 + 90, vsol=vs * 2, vtok=vt // 2)), T0 + 90)
    e.step(drain(e))
    done = {p["cfg"]: p for p in st.q("SELECT * FROM nc_paper WHERE status='closed'")}
    assert {"A", "B"} <= set(done) and done["A"]["ratio"] > 1.5 and done["A"]["reason"].startswith("chốt lời")
    rep = B.report(st)
    assert rep["configs"]["A"]["closed"] == 1 and rep["configs"]["A"]["pnl_sol"] > 0


def test_a_dev_sale_keeps_a_coin_out_of_the_score(tmp_path):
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
    r = st.q("SELECT pass, gates FROM nc_score WHERE mint=?", (MINT,))[0]
    assert r["pass"] == 0 and "dev đã bán" in json.loads(r["gates"])
    assert not st.q("SELECT 1 FROM nc_paper")
