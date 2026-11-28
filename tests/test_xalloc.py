"""Split allocation of the X signal (insiders.xalloc): the add-on rules and the engine path (legs, stops, costs)."""
from insiders import ncbot as B
from insiders import xalloc as XA


def feat(net=1.0, buy=2.0, buy_p=1.5, new=3, new_p=2, sell=0.5, indep=10, top=0.2, real=10.0, dev_sold=0.0):
    w = {"15": {"net": net, "buy": buy, "sell": sell, "new": new, "buyers": 5},
         "15p": {"net": 0.5, "buy": buy_p, "sell": 0.2, "new": new_p, "buyers": 4}}
    w["60"] = w["30"] = w["15pp"] = w["15"]
    return {"w": w, "independent": indep, "top_share": top, "real_sol": real, "dev_sold": dev_sold,
            "dev_sell_30": False, "cluster_sell_30": 0.0}


F0 = feat(indep=8, real=10.0)


def test_baseline_never_adds():
    assert XA.next_add("XA", 1, feat(), F0, 2.0, 1.0, 1.0, 30) == (False, "")


def test_pyramid_needs_the_rise_and_the_flow():
    assert not XA.next_add("XPY", 1, feat(), F0, 1.04, 1.0, 1.04, 20)[0]           # +4 %: not yet
    ok, why = XA.next_add("XPY", 1, feat(), F0, 1.06, 1.0, 1.06, 20)
    assert ok and "+6%" in why
    ok, why = XA.next_add("XPY", 1, feat(buy=1.0, buy_p=2.0), F0, 1.06, 1.0, 1.06, 20)
    assert not ok and "lực mua yếu đi" in why                                       # buying fades: no add-on
    assert not XA.next_add("XPY", 1, feat(dev_sold=0.5), F0, 1.06, 1.0, 1.06, 20)[0]
    assert XA.next_add("XPY", 2, feat(), F0, 1.11, 1.0, 1.2, 20)[0]                # leg 3 at +10 %
    assert XA.next_add("XPY", 2, feat(), F0, 1.08, 1.0, 1.07, 20)[0]               # or a new high over +5 %
    assert not XA.next_add("XPY", 2, feat(), F0, 1.08, 1.0, 1.09, 20)[0]
    assert not XA.next_add("XPY", 3, feat(), F0, 1.5, 1.0, 1.0, 20)[0]             # all legs bought


def test_averaging_only_while_the_coin_is_normal():
    assert not XA.next_add("XAV", 1, feat(), F0, 0.97, 1.0, 1.0, 20)[0]
    assert XA.next_add("XAV", 1, feat(), F0, 0.94, 1.0, 1.0, 20)[0]
    assert not XA.next_add("XAV", 1, feat(sell=3.0), F0, 0.94, 1.0, 1.0, 20)[0]     # sells dominate
    assert not XA.next_add("XAV", 1, feat(real=5.0), F0, 0.94, 1.0, 1.0, 20)[0]     # liquidity fell under 70 %
    assert not XA.next_add("XAV", 2, feat(), F0, 0.94, 1.0, 1.0, 20)[0]             # leg 3 needs -10 %
    assert XA.next_add("XAV", 2, feat(), F0, 0.89, 1.0, 1.0, 20)[0]


def test_reserve_needs_a_stronger_flow_soon_and_not_too_far():
    assert not XA.next_add("XRS", 1, feat(indep=12), F0, 1.02, 1.0, 1.0, 5)[0]      # too soon
    assert XA.next_add("XRS", 1, feat(indep=12), F0, 1.02, 1.0, 1.0, 30)[0]
    assert not XA.next_add("XRS", 1, feat(indep=8), F0, 1.02, 1.0, 1.0, 30)[0]      # no more independent buyers
    assert not XA.next_add("XRS", 1, feat(indep=12), F0, 1.15, 1.0, 1.0, 30)[0]     # already +15 %
    assert not XA.next_add("XRS", 1, feat(indep=12, top=0.5), F0, 1.02, 1.0, 1.0, 30)[0]
    assert not XA.next_add("XRS", 1, feat(indep=12), F0, 1.02, 1.0, 1.0, 200)[0]    # after the window
    assert XA.leg_sol("XRS", 0.08, 2) == 0.04 and XA.leg_sol("XPY", 0.08, 1) == 0.032


def test_engine_legs_cap_and_the_first_fill_stop(tmp_path, monkeypatch):
    from test_ncbot import addr
    from test_newcoins import MINT, create, drain, eng, logs, trade
    from test_newcoins import T0 as E0
    now = [E0 + 2]
    st, e = eng(tmp_path)
    e.now = lambda: now[0]
    e.sol_usd = 250.0
    e.put("c", 100, logs(create()), E0 + 1)
    vs, k = 30_000_000_000, 30_000_000_000 * 1_073_000_000_000_000
    for i in range(34):
        vs += 300_000_000
        e.put(f"b{i}", 101 + i, logs(trade(addr(i), 0.3, 1, ts=E0 + 4 + 2 * i, vsol=vs, vtok=k // vs)), E0 + 5 + 2 * i)
    now[0] = E0 + 71
    e.step(drain(e))
    rows = {r["cfg"]: r for r in st.q("SELECT * FROM nc_paper")}
    assert {"X", "XA", "XPY", "XAV", "XRS"} <= set(rows)
    assert abs(rows["XA"]["size_sol"] - 0.08) < 1e-9 and abs(rows["XPY"]["size_sol"] - 0.032) < 1e-9   # $20 at $250
    assert abs(rows["X"]["size_sol"] - 0.04) < 1e-9                                                      # X itself unchanged ($10)
    e.bot.fund.res[rows["X"]["id"]] = {"ok": True, "why": "nguồn vốn khác nhau"}
    e.step([])
    vs += 300_000_000
    e.put("fill", 300, logs(trade(addr(99), 0.3, 1, ts=E0 + 80, vsol=vs, vtok=k // vs)), E0 + 80)
    now[0] = E0 + 80
    e.step(drain(e))
    legs = st.q("SELECT p.cfg, l.n, l.sol FROM nc_leg l JOIN nc_paper p ON p.id = l.pos_id ORDER BY p.cfg")
    assert {(r["cfg"], r["n"]) for r in legs} == {("XA", 1), ("XPY", 1), ("XAV", 1), ("XRS", 1)}
    pyr = next(p for p in e.bot.pos[MINT] if p["cfg"] == "XPY")
    monkeypatch.setattr(XA, "next_add", lambda *a, **k: (True, "test: điều kiện đạt"))
    now[0] = E0 + 81
    e.step([])                                                           # first look: the reference flow f0
    now[0] = E0 + 82
    e.step([])                                                           # the add-on is asked (3 s later)
    assert pyr.get("add_due") is not None and pyr["add_due"] <= E0 + 82 + B.F_LATENCY_S   # filled 3 s after it is asked
    vs += 100_000_000
    e.put("add", 301, logs(trade(addr(98), 0.1, 1, ts=E0 + 86, vsol=vs, vtok=k // vs)), E0 + 86)
    now[0] = E0 + 86
    e.step(drain(e))
    assert pyr["legs"] == 2 and abs(pyr["size_sol"] - 0.056) < 1e-9
    monkeypatch.setattr(XA, "next_add", lambda *a, **k: (False, ""))
    crash = vs * 0.85                                                    # price x0.72 of the first fill: everything stops
    e.put("dump", 302, logs(trade(addr(97), 5.0, 0, ts=E0 + 90, vsol=int(crash), vtok=int(k // crash))), E0 + 90)
    now[0] = E0 + 90
    e.step(drain(e))
    done = {r["cfg"]: r for r in st.q("SELECT * FROM nc_paper WHERE cfg IN ('XA','XPY','XAV','XRS')")}
    assert all(r["status"] == "closed" and r["reason"].startswith("cắt lỗ") for r in done.values())
    assert done["XPY"]["ratio"] < 0.8 and abs(done["XPY"]["size_sol"] - 0.056) < 1e-9
