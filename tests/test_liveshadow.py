import threading

from insiders import liveshadow as SH
from insiders.track import Store


def _store(tmp_path):
    return Store(tmp_path / "t.db")


def test_quotes_buy_and_sell_only_for_chosen_plans(tmp_path):
    s = _store(tmp_path)
    calls = []

    def jup(url):
        calls.append(url)
        if "inputMint=" + SH.WSOL in url:
            return {"outAmount": "1000000", "priceImpactPct": "0.01", "routePlan": [{"swapInfo": {"label": "Pump.fun"}}]}
        return {"outAmount": "120000000", "priceImpactPct": "0.02", "routePlan": [{"swapInfo": {"label": "Pump.fun Amm"}}]}

    sh = SH.Shadow(s, jup=jup, now=lambda: 100.0, plan_set={"XB30"})
    p = {"id": 7, "mint": "M1", "symbol": "AA", "cfg": "XB30", "size_sol": 0.1}
    sh.paper_event("open", {**p, "cfg": "XB"})              # another plan: ignored
    sh.paper_event("open", p)
    sh.paper_event("part", p, 0.5)                          # partial sells are not followed
    sh.paper_event("close", p)
    while not sh.q.empty():
        kind, x = sh.q.get()
        sh.handle(kind, x)
    assert len(calls) == 2 and "amount=100000000" in calls[0] and "amount=1000000&" in calls[1]
    row = s.q("SELECT * FROM nc_shadow")[0]
    assert row["tokens"] == 1000000 and row["sell_lamports"] == 120000000 and row["buy_route"] == "Pump.fun"
    assert abs(SH.ratio(row) - (0.12 - 2 * SH.TX_COST_SOL) / 0.1) < 1e-9
    assert not sh.on() and sh.kp is None and sh.status()["shadow"]["buys"] == 1


def test_no_route_is_recorded_not_raised(tmp_path):
    s = _store(tmp_path)
    sh = SH.Shadow(s, jup=lambda url: {"error": "no route"}, plan_set={"XB30"})
    sh.handle("open", {"id": 1, "mint": "M", "cfg": "XB30", "size_sol": 0.1})
    sh.handle("close", {"id": 1, "mint": "M", "cfg": "XB30"})
    row = s.q("SELECT * FROM nc_shadow")[0]
    assert row["tokens"] is None and "không có tuyến" in row["buy_err"] and SH.ratio(row) is None
    stop = threading.Event(); stop.set(); sh.run_forever(stop)
