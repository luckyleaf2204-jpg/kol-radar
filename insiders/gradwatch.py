"""Prices AFTER graduation (research, 2026-11-28): every pump.fun coin that completes its curve is followed by its USD
price (Jupiter price API, free, no key) for 72 h, so entries off the curve can be tested later on real data.
No signal, no position: data only. Side thread; the engine thread only registers the graduation.

Samples: every 1 min for the first 2 h, every 5 min up to 24 h, every 30 min up to 72 h (about 480 rows per coin,
~90 graduations a day). Rows older than KEEP_S are deleted."""
from __future__ import annotations

import threading
import time

SCHEDULE = ((7200, 60), (86400, 300), (72 * 3600, 1800))       # (age up to, seconds between samples)
KEEP_S = 30 * 86400
MAX_PER_ROUND = 200                    # 2026-11-29: ~650 graduations a day; asking all at once got 429 on every round


class GradWatch:
    def __init__(self, store, prices=None, now=time.time):
        if prices is None:
            from insiders.ncbot import _jup as prices
        self.s, self.prices, self.now = store, prices, now
        self.mints: dict[str, dict] = {}
        self.stat = {"graduated": 0, "following": 0, "samples": 0, "calls": 0, "error": None}
        for r in store.q("SELECT mint, t_grad, last_t FROM nc_grad WHERE done=0"):
            self.mints[r["mint"]] = {"t": r["t_grad"], "last": r["last_t"] or 0.0}

    def add(self, db, mint: str, symbol: str | None, t: float, mc_usd: float | None, sol_usd: float | None) -> None:
        """Engine thread (inside its lock / transaction)."""
        if mint in self.mints:
            return
        cur = db.execute("INSERT OR IGNORE INTO nc_grad (mint, symbol, t_grad, grad_mc_usd, sol_usd, n, last_t, done) "
                         "VALUES (?,?,?,?,?,0,NULL,0)", (mint, symbol, t, mc_usd, sol_usd))
        if cur.rowcount:
            self.mints[mint] = {"t": t, "last": 0.0}
            self.stat["graduated"] += 1

    def due(self, now: float) -> tuple[list[str], list[str]]:
        go, done = [], []
        for m, v in self.mints.items():
            age = now - v["t"]
            step = next((s for lim, s in SCHEDULE if age <= lim), None)
            if step is None:
                done.append(m)
            elif now - v["last"] >= step:
                go.append(m)
        return go, done

    def round(self) -> None:
        now = self.now()
        go, done = self.due(now)
        go.sort(key=lambda m: now - self.mints[m]["t"])         # the youngest first (their minutes matter most)
        go = go[:MAX_PER_ROUND]                                 # the rest keep their turn for the next round
        got = {}
        if go:
            self.stat["calls"] += 1
            try:
                got = self.prices(go)
            except Exception:
                go = []                                          # nothing came: all keep their turn
                raise
            finally:
                self.stat["behind"] = len(self.due(now)[0]) - len(go)
        with self.s.lock:
            db = self.s.db
            for m in go:
                self.mints[m]["last"] = now                     # no price (not indexed yet / no pool): tried again next step
                if got.get(m):
                    db.execute("INSERT OR IGNORE INTO nc_grad_px VALUES (?,?,?)", (m, round(now, 1), got[m]))
                    db.execute("UPDATE nc_grad SET n=n+1, last_t=? WHERE mint=?", (now, m))
                    self.stat["samples"] += 1
            for m in done:
                db.execute("UPDATE nc_grad SET done=1 WHERE mint=?", (m,))
                self.mints.pop(m, None)
            if done:
                db.execute("DELETE FROM nc_grad_px WHERE t < ?", (now - KEEP_S,))
            db.commit()
        self.stat["following"] = len(self.mints)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.round()
                self.stat["error"] = None
            except Exception as e:                               # Jupiter down: retried next round (shown on /healthz)
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(30)
