import threading

from insiders import track as T
from insiders.newcoins import Engine, KEEP_QUIET_COINS_S, KEEP_TRADES_S

NOW = 10 * 86400.0


def test_retention_in_batches_keeps_smart_and_recent_and_drops_quiet_coins(tmp_path, monkeypatch):
    st = T.Store(tmp_path / "insiders_track.db")
    old = NOW - KEEP_TRADES_S - 10
    st.db.executemany("INSERT INTO nc_trade (mint, sig, wallet, buy, t, smart) VALUES ('m', ?, 'w', 1, ?, ?)",
                      [(f"o{i}", old, 0) for i in range(12000)] + [("s1", old, 1), ("r1", NOW - 5, 0)])
    st.db.execute("INSERT INTO nc_coin (mint, t_create, buyers, signals) VALUES ('q', ?, 1, '[\"NEW\"]')", (NOW - KEEP_QUIET_COINS_S - 1,))
    st.db.execute("INSERT INTO nc_coin (mint, t_create, buyers, signals) VALUES ('k', ?, 9, '[\"NEW\"]')", (NOW - KEEP_QUIET_COINS_S - 1,))
    st.db.execute("INSERT INTO nc_signal (mint, kind, t) VALUES ('q', 'NEW', 0)")
    st.db.commit()
    e = Engine(st, now=lambda: NOW)
    monkeypatch.setattr(Engine, "RET_BATCH", 5000)
    taken = []
    real = st.lock

    class Count:                                             # the lock is taken many times (released between batches)
        def __enter__(self):
            taken.append(1)
            return real.__enter__()

        def __exit__(self, *a):
            return real.__exit__(*a)
    st.lock = Count()
    e.retention(NOW)
    st.lock = real
    assert {r["sig"] for r in st.q("SELECT sig FROM nc_trade")} == {"s1", "r1"}
    assert [r["mint"] for r in st.q("SELECT mint FROM nc_coin")] == ["k"]
    assert st.q("SELECT COUNT(*) n FROM nc_signal")[0]["n"] == 0
    assert len(taken) >= 4 and e.stat["retention"]["trades"] == 12000 and e.stat["retention"]["coins"] == 1


def test_step_runs_retention_in_a_side_thread(tmp_path, monkeypatch):
    st = T.Store(tmp_path / "insiders_track.db")
    e = Engine(st, now=lambda: NOW)
    done = threading.Event()
    monkeypatch.setattr(Engine, "retention", lambda self, t: done.wait(5))
    e.step([])
    assert e._ret_busy and e.last_retention == NOW          # step returned while the retention is still running
    done.set()
