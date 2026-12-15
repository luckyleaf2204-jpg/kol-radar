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
    monkeypatch.setattr(Engine, "RET_SPAN", 5000)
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


def test_old_signals_go_and_old_observations_keep_the_ath_and_graduation(tmp_path, monkeypatch):
    """Owner 2026-12-15: nc_signal / nc_obs older than 14 days go, but MAX(max_price) / MAX(migrated) per coin do not change."""
    from insiders.newcoins import KEEP_SIDE_S
    now = 40 * 86400.0
    monkeypatch.setattr(Engine, "RET_SIDE_SPAN", 2)
    st = T.Store(tmp_path / "insiders_track.db")
    old, new = now - KEEP_SIDE_S - 5 * 86400, now - 86400
    for m, t in (("a", old), ("b", old), ("n", new)):
        st.db.execute("INSERT INTO nc_coin (mint, t_create, buyers, signals) VALUES (?, ?, 9, '[]')", (m, t))
        for k in ("NEW", "RISK"):
            st.db.execute("INSERT INTO nc_signal (mint, kind, t) VALUES (?, ?, ?)", (m, k, t))
    obs = [("a", "15m", old, 1.0, 0), ("a", "1h", old + 9, 5.0, 0), ("a", "24h", old + 99, 5.0, 0),
           ("b", "15m", old, 7.0, 0), ("b", "1h", old + 9, 3.0, 1), ("b", "2h", old + 10, None, 0),
           ("gone", "15m", old, 2.0, 0), ("n", "15m", new, 1.0, 0), ("n", "1h", new + 9, 2.0, 0)]
    st.db.executemany("INSERT INTO nc_obs (mint, horizon, t, max_price, migrated) VALUES (?,?,?,?,?)", obs)
    st.db.commit()
    agg = "SELECT mint, MAX(max_price) mx, MAX(migrated) g FROM nc_obs WHERE mint != 'gone' GROUP BY mint ORDER BY mint"
    before = [tuple(r) for r in st.db.execute(agg)]
    e = Engine(st, now=lambda: now)
    e.retention(now)
    assert [tuple(r) for r in st.db.execute(agg)] == before
    left = {(r["mint"], r["horizon"]) for r in st.q("SELECT mint, horizon FROM nc_obs")}
    assert left == {("a", "24h"), ("b", "15m"), ("b", "1h"), ("n", "15m"), ("n", "1h")}
    assert {r["mint"] for r in st.q("SELECT mint FROM nc_signal")} == {"n"}
    assert e.stat["retention"]["side"] == {"nc_signal": 4, "nc_obs": 4}
    e.retention(now + 20 * 86400)                            # later the young ones age too: the pass resumes, the ATH row stays
    assert [tuple(r) for r in st.db.execute(agg)] == before
    assert st.q("SELECT COUNT(*) n FROM nc_signal")[0]["n"] == 0


def test_a_backup_leaves_more_free_than_the_disk_guard_needs():
    from insiders import backup as B, dbwatch as D
    assert B.RESERVE_BYTES > D.MIN_FREE_BYTES + (500 << 20)


def test_the_hourly_trade_pass_resumes_and_misses_nothing(tmp_path, monkeypatch):
    st = T.Store(tmp_path / "insiders_track.db")
    monkeypatch.setattr(Engine, "RET_SPAN", 10)
    old = NOW - KEEP_TRADES_S - 10
    st.db.executemany("INSERT INTO nc_trade (mint, sig, wallet, buy, t, smart) VALUES ('m', ?, 'w', 1, ?, ?)",
                      [(f"s{i}", old, 1) for i in range(100)] + [(f"r{i}", NOW - 5 + i / 100, 0) for i in range(35)])
    st.db.commit()
    e = Engine(st, now=lambda: NOW)
    e.retention(NOW)
    assert st.q("SELECT COUNT(*) n FROM nc_trade")[0]["n"] == 135 and e._ret_at["nc_trade"] == 101   # the old part is not read again
    e = Engine(st, now=lambda: NOW)                          # a restart goes on from the saved place
    assert e._ret_pos()["nc_trade"] == 101
    e.retention(NOW + KEEP_TRADES_S + 60)
    assert {r["sig"][0] for r in st.q("SELECT sig FROM nc_trade")} == {"s"}                        # every aged row went
