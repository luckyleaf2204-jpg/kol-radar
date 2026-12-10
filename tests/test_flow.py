"""Plans X / S (insiders/flow.py) and the funding check of the top buyers. Synthetic trades, no network."""
from insiders import flow as F
from insiders import ncbot as B

T0, SLOT = 1_000_000.0, 500
P0 = 2.8e-8                                                            # launch price (SOL per token)


def tr(t, w, buy, sol, price, slot=None, dev=0, sig=None):
    return (T0 + t, w, int(buy), sol, sol / price, price, slot or SLOT + 10 + int(t), dev, sig or f"s{t}{w}")


def flowing(n=12, step=5.0, start=4):
    """A coin with steady new buyers every `step` s, the price rising slowly."""
    out, p = [tr(0, "dev", 1, 1.0, P0, slot=SLOT, dev=1)], P0 * 1.3
    for i in range(n * 3):
        t = start + i * step / 3
        p *= 1.01
        out.append(tr(t, f"w{i}", 1, 0.3 + 0.01 * i, p))
    return out


def test_x_enters_on_steady_independent_flow_and_not_on_one_whale():
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    f = F.features(trs, T0, SLOT, trs[-1][0])
    assert f["independent"] >= 5 and F.x_check(f) == []
    whale = trs + [tr(65.5, "whale", 1, 20.0, trs[-1][5] * 1.05)]
    assert any("chiếm" in w for w in F.x_check(F.features(whale, T0, SLOT, whale[-1][0])))


def test_x_skips_a_dev_that_sells_and_a_vertical_chart():
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    sold = trs + [tr(65.2, "dev", 0, 0.5, trs[-1][5], dev=1)]
    f = F.features(sold, T0, SLOT, sold[-1][0])
    assert "dev vừa bán" in F.x_check(f)
    pump = trs + [tr(65.4, "z", 1, 0.3, trs[-1][5] * 3)]
    assert "giá tăng dựng đứng" in F.x_check(F.features(pump, T0, SLOT, pump[-1][0]))


def _pullback(depth):
    """A run to x2, a pullback of `depth`, quiet selling, then new buyers breaking the bounce high."""
    out = [tr(0, "dev", 1, 1.0, P0, slot=SLOT, dev=1)]
    p = P0 * 1.4
    for i in range(30):                                                   # the run (0..90 s)
        p *= 1.03
        out.append(tr(3 + i * 3, f"a{i}", 1, 0.5, p))
    peak = p
    for i in range(10):                                                   # pullback (93..120 s): heavy, then lighter selling
        out.append(tr(93 + i * 3, f"a{i}", 0, 0.6 - 0.05 * i, peak * (1 - depth * (i + 1) / 10)))
    low = peak * (1 - depth)
    for i in range(6):                                                    # buyers return (124..139 s)
        out.append(tr(124 + i * 3, f"n{i}", 1, 0.4, low * (1.02 + 0.015 * i)))
    return out, peak


def test_s_enters_on_the_first_pullback_and_waits_when_it_is_too_deep():
    trs, peak = _pullback(0.18)
    pb = F.Pullback()
    for x in trs:
        pb.feed(x[0], x[5])
    f = F.features(trs, T0, SLOT, trs[-1][0])
    assert F.s_check(f, pb, trs) == [], F.s_check(f, pb, trs)
    deep, _ = _pullback(0.40)
    pb2 = F.Pullback()
    for x in deep:
        pb2.feed(x[0], x[5])
    assert "quá 25%" in F.s_check(F.features(deep, T0, SLOT, deep[-1][0]), pb2, deep)[0]


def test_metrics_profit_factor_expectancy_drawdown():
    rows = [{"ratio": r, "peak": r + 0.2, "trough": min(r, 0.9), "exit_t": i} for i, r in enumerate((1.5, 0.8, 0.8, 1.2, 0.2))]
    m = F.metrics(rows)
    assert m["n"] == 5 and m["win"] == 0.4 and abs(m["profit_factor"] - 0.7 / 1.2) < 1e-3
    assert abs(m["expectancy"] - (-0.1)) < 1e-9 and abs(m["max_dd"] - (-1.0)) < 1e-9
    assert m["rug"] == 0.2


class FakeRpc:
    def __init__(self, funders, busy=()):
        self.funders, self.busy = funders, set(busy)

    def __call__(self, method, params):
        w = params[0]
        if method == "getSignaturesForAddress":
            n = 1000 if w in self.busy else 1
            return [{"signature": f"tx-{w}"}] * n
        src = self.funders.get(w.replace("tx-", ""))
        return {"transaction": {"message": {"instructions": [{"program": "system", "parsed": {
            "type": "transfer", "info": {"source": src, "destination": w.replace("tx-", "")}}}] if src else []}}, "meta": {}}


def test_fundcheck_skips_buyers_split_from_one_funder_but_not_an_exchange():
    fc = B.FundCheck(FakeRpc({"a": "F1", "b": "F1", "c": "F2"}))
    assert not fc.check([("a", "s1"), ("b", "s2"), ("c", "s3")])["ok"]
    fc2 = B.FundCheck(FakeRpc({"a": "CEX", "b": "CEX"}, busy={"CEX"}))
    assert fc2.check([("a", "s1"), ("b", "s2")])["ok"]
    assert B.FundCheck().check([("a", "s")])["ok"]                        # no RPC: the rules alone decide


def test_engine_opens_x_waits_for_the_funding_check_then_fills(tmp_path):
    from test_ncbot import addr
    from test_newcoins import create, drain, eng, logs, trade
    from test_newcoins import T0 as E0
    from test_newcoins import MINT as MINT_
    now = [E0 + 2]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 250.0
    e.put("c", 100, logs(create()), E0 + 1)
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    for i in range(34):                                                  # a new buyer every 2 s, 4 .. 70 s
        vs += 300_000_000
        e.put(f"b{i}", 101 + i, logs(trade(addr(i), 0.3, 1, ts=E0 + 4 + 2 * i, vsol=vs, vtok=k // vs)), E0 + 5 + 2 * i)
    now[0] = E0 + 71
    e.step(drain(e))
    x = st.q("SELECT * FROM nc_paper WHERE cfg='X'")
    assert len(x) == 1 and x[0]["status"] == "wait" and "ví độc lập" in x[0]["note"]
    xs = st.q("SELECT cfg, status FROM nc_paper WHERE cfg IN ('XS', 'XSF')")
    assert [r["cfg"] for r in xs][:1] == ["XS"] and {r["status"] for r in xs} == {"wait"}   # same signal, one funding check
    e.bot.fund.res[x[0]["id"]] = {"ok": True, "why": "3 ví mua lớn: nguồn vốn khác nhau"}
    e.step([])
    x = st.q("SELECT * FROM nc_paper WHERE cfg='X'")[0]
    assert x["status"] == "pending" and "nguồn vốn khác nhau" in x["note"]
    vs += 300_000_000
    e.put("late", 300, logs(trade(addr(99), 0.3, 1, ts=E0 + 80, vsol=vs, vtok=k // vs)), E0 + 80)
    now[0] = E0 + 80
    e.step(drain(e))
    assert st.q("SELECT status FROM nc_paper WHERE cfg='X'")[0]["status"] == "open"
    assert st.q("SELECT status FROM nc_paper WHERE cfg='XS'")[0]["status"] == "open"
    assert "XS" in e.coins[MINT_].xs_done                                 # no second entry for XS on this coin (S later)
    rep = B.report(st)
    assert "X" in rep["configs"] and "S" in rep["configs"]


def test_xs_takes_x_first_then_s_only_on_coins_x_did_not_take(monkeypatch):
    from types import SimpleNamespace as NS
    calls = []
    bot = NS(sol_usd=lambda: 250.0, open_xs=lambda db, c, plans, now, note, buys: calls.append((c.mint, list(plans))))
    eng_ = NS(bot=bot, now=lambda: 0)
    monkeypatch.setattr(F, "x_check", lambda f, plan="X": [])
    monkeypatch.setattr(F, "s_check", lambda f, pb, trs: [])
    monkeypatch.setattr(B, "ACTIVE", frozenset({"X", "S", "XS", "XSF"}))      # X2 / XB judged on its own (test_x2_...)

    def coin(mint, age, done=()):
        return NS(mint=mint, t0=T0, create_slot=SLOT, pb=F.Pullback(), xs_done=set(done),
                  tr=[tr(0, "dev", 1, 1.0, P0, slot=SLOT, dev=1), tr(age, "a", 1, 0.5, 1e-7)])
    a = coin("A", 70)                                                     # X passes: X + XS (MC 100 SOL x 250 = 25K: no XSF)
    B.xs_eval(eng_, None, a)
    a.tr.append(tr(150, "b", 1, 0.5, 1e-7))
    B.xs_eval(eng_, None, a)                                              # S later on the same coin: S only
    b = coin("B", 150, done={"X"})                                        # X never passed on B: S + XS
    B.xs_eval(eng_, None, b)
    assert calls == [("A", ["X", "XS"]), ("A", ["S"]), ("B", ["S", "XS"])]
    c = coin("C", 70)
    c.tr[-1] = tr(70, "a", 1, 0.5, 3e-8)                                  # MC 30 SOL x 250 = 7.5K: F's band
    B.xs_eval(eng_, None, c)
    assert calls[-1] == ("C", ["X", "XS", "XSF"])


def test_x2_is_x_with_stricter_numbers():
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    f = F.features(trs, T0, SLOT, trs[-1][0])
    assert F.x_check(f) == [] and F.x_check(f, "X2") == []               # many independent buyers, a slow rise: both
    few = dict(f, independent=6)
    assert F.x_check(few) == [] and any("ví mua độc lập" in w for w in F.x_check(few, "X2"))
    steep = dict(f, rise_30=1.45)
    assert F.x_check(steep) == [] and "giá tăng dựng đứng" in F.x_check(steep, "X2")
    late = dict(f, age=150)
    assert F.x_check(late) and F.x_check(late, "X2") == []               # X2 still looks at 120-180 s
    assert B.CONFIGS["X2"]["sl"] == 0.30 and "X2" in B.FUND_PLANS and "X2" in B.XS_PLANS


def test_xb_wants_few_dust_buys_and_new_buyers_judged_once():
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    f = F.features(trs, T0, SLOT, trs[-1][0])
    assert F.xb_loose(f) and F.dust_share(trs, f["t"]) == 0.0
    assert F.xb_check(dict(f, w=dict(f["w"], **{"15": dict(f["w"]["15"], new=5)})), trs) == []
    bots = trs + [tr(64 + i / 100, f"bot{i}", 1, 0.01, trs[-1][5]) for i in range(20)]
    assert any("bụi" in w for w in F.xb_check(dict(f, t=bots[-1][0]), bots))                  # 20 dust buys of 0.01 SOL: no
    assert any("người mua mới" in w for w in F.xb_check(dict(f, w=dict(f["w"], **{"15": dict(f["w"]["15"], new=2)})), trs))
    assert "XB" in B.XS_PLANS and "XB" in B.FUND_PLANS and B.CONFIGS["XB"]["sl"] == 0.20


def test_xb30_also_wants_thirty_independent_buyers():
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    f = dict(F.features(trs, T0, SLOT, trs[-1][0]))
    f["w"] = dict(f["w"], **{"15": dict(f["w"]["15"], new=6)})
    assert F.xb_check(dict(f, independent=12), trs) == []
    assert any("ví độc lập" in w for w in F.xb_check(dict(f, independent=12), trs, "XB30"))
    assert F.xb_check(dict(f, independent=35), trs, "XB30") == []
    assert "XB30" in B.XS_PLANS and "XB30" in B.FUND_PLANS and "XB30" in B.CONFIGS


def test_xg_is_xb_plus_a_curve_mc_of_300_sol():
    """Owner 2026-12-10: XG = XB + curve MC >= 300 SOL at the signal (pre-registered, frozen)."""
    trs = [x for x in flowing() if x[0] - T0 <= 65]
    f = dict(F.features(trs, T0, SLOT, trs[-1][0]))
    f["w"] = dict(f["w"], **{"15": dict(f["w"]["15"], new=6)})
    assert F.XG_MIN_MC_SOL == 300.0 and F.XB_INDEP["XG"] == 5
    assert any("MC" in w for w in F.xb_check(dict(f, independent=12, price=299 / 1e9), trs, "XG"))
    assert F.xb_check(dict(f, independent=12, price=300 / 1e9), trs, "XG") == []
    assert F.xb_check(dict(f, independent=12, price=100 / 1e9), trs, "XB") == []          # XB itself unchanged
    assert "XG" in B.XS_PLANS and "XG" in B.FUND_PLANS and "XG" in B.ACTIVE and B.CONFIGS["XG"]["sl"] == 0.20
