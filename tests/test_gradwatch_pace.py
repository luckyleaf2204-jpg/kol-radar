"""Graduation prices (insiders.gradwatch) under the free Jupiter limit (2026-11-29: asking every coin at once got 429
on every round, so most graduations never had a price)."""
from insiders import gradwatch as GW
from insiders import ncbot as NB
from insiders import track as T


def test_a_round_asks_at_most_max_per_round_youngest_first(tmp_path):
    st = T.Store(tmp_path / "db.sqlite")
    asked = []
    t = [1_000_000.0]
    g = GW.GradWatch(st, prices=lambda ms: (asked.append(list(ms)), {m: 1e-5 for m in ms})[1], now=lambda: t[0])
    for i in range(GW.MAX_PER_ROUND + 50):
        g.add(st.db, f"M{i:04d}", "S", t[0] - i, None, None)    # M0000 is the youngest
    g.round()
    assert len(asked[0]) == GW.MAX_PER_ROUND and asked[0][0] == "M0000"
    assert g.stat["behind"] == 50
    g.round()                                                   # the 50 left wait their turn: asked next round
    assert len(asked[1]) == 50


def test_jupiter_keeps_what_came_when_a_later_request_fails(monkeypatch):
    calls = []

    def get(url):
        calls.append(url)
        if len(calls) == 2:
            raise RuntimeError("429")
        return {u: {"usdPrice": 2.0} for u in url.split("ids=")[1].split(",")}
    monkeypatch.setattr(NB, "jup_get", get)
    got = NB._jup([f"m{i}" for i in range(120)])
    assert len(got) == 50 and len(calls) == 2
