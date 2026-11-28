"""The page reads on its own read-only connection: a long hold of the store lock (engine, retention) no longer queues
the New Coins requests (2026-11-28: 55 requests waited on the lock -> 502 through the phone's proxy)."""
import threading
import time

from insiders import newcoins as N
from insiders import track as T


def test_page_reads_do_not_wait_for_the_store_lock(tmp_path):
    st = T.Store(tmp_path / "insiders_track.db")
    now = time.time()
    st.db.execute("INSERT INTO nc_coin (mint, creator, t_create, buyers, signals) VALUES ('m1', 'dev', ?, 2, '[\"NEW\"]')", (now - 60,))
    st.db.commit()
    names = {r["name"] for r in st.q("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"nco_taken", "ncc_creator"} <= names
    held, release = threading.Event(), threading.Event()

    def hold():
        with st.lock:
            held.set()
            release.wait(10)
    th = threading.Thread(target=hold)
    th.start()
    held.wait(5)
    t0 = time.time()
    try:
        rows = N.coins(st, 7200, 50)
        hist = N.dev_history(st, "dev")
    finally:
        release.set()
        th.join()
    assert time.time() - t0 < 2 and [r["mint"] for r in rows] == ["m1"] and hist["coins_seen"] == 1


def test_memory_store_falls_back_to_the_locked_read():
    st = T.Store(":memory:")
    assert st.qr("SELECT 1 AS n") == [{"n": 1}]
