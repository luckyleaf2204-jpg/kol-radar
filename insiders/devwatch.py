"""Dev watch (the owner's idea, 2026-11-27/28): know a coin the moment a KNOWN dev creates it, before anyone calls it.

Watched wallets (insiders/devwatch_seed.json, built by tools/build_devwatch.py from the creators of the called coins:
the owner's ESM seed + the Telegram "SOL Pump Insiders" coins): the creators themselves and their first SOL funder
when that funder is not a hub / exchange. Never watched: the 3 bot wallets, hubs, devs that make many junk coins.

A new pump.fun coin is a hit when
  - its creator IS a watched wallet ("dev cũ dùng lại ví"), seen at creation (no RPC call), or
  - its creator was funded by a watched wallet ("ví mới do ví cũ cấp tiền"): one funder lookup per coin that reaches
    MC $DW_ASK_MC (side thread, the RPC of plans X / S; never the stream or engine thread).
A hit = signal DEV_WATCH on the coin, a row in dev_hit, an opt-in Telegram alert, and paper plan W (never real money).
A funded creator joins the watch ("child"), so its next coin is caught at creation. A watched creator that turns
out to make junk coins (>= SPAM_MIN coins in SPAM_WINDOW_S, >= SPAM_DEAD of them dead) is switched off.

2026-11-28 (the owner expects the old groups to launch again around 1 Dec): every wallet of the research cohorts
COHORTS (table `wallets`, read only - the cohorts themselves are never changed) is watched too (role "cohort"), for
both paths above, and for a third one:
  - "buy": a cohort wallet buys >= COHORT_MIN_USD (owner: smaller buys are tests / dust) within COHORT_EARLY_S of the coin's creation (their bundle /
    launch wallets). Wallets that bought > COHORT_FREQ_MAX coins in the last 24 h are skipped there (bots / traders)."""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

BOTS = frozenset({"H9kuqGKNYgPFYCA17uUTkaqXGum7MK8y1GwbS7cxsjDg",    # sniper: 99 % of its buys within 5 s
                  "mwamTohZTS8VVDXhJBwEFzmWbbaax5sSYY8e8Vxu6HG",     # flips in ~18 s
                  "5tztZwcg3z3Cdri7AA63tFR2XNBt9UwBtY6CCmMW68vz"})   # flips in ~18 s
HUBS = frozenset({"5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"})   # funded 7 of the creators: exchange / hub
SPAM_MIN, SPAM_DEAD, SPAM_DEAD_MC_SOL, SPAM_WINDOW_S = 3, 0.7, 40.0, 48 * 3600
DW_ASK_MC = 4_000.0                                             # USD MC from which the creator's funder is looked up
SEED = Path(__file__).with_name("devwatch_seed.json")
HOW = {"creator": "dev cũ dùng lại ví", "funded": "ví mới do ví cũ cấp tiền", "buy": "ví nhóm cũ mua ngay lúc mở"}
COHORTS = ("DEPTH", "STANK", "INSIDERS")
COHORT_SKIP_SOURCES = ("successor:deposit",)                    # exchange deposit addresses: not a person
COHORT_EARLY_S, COHORT_MIN_USD, COHORT_FREQ_MAX = 120.0, 15.0, 10
COHORT_MIN_SOL = 0.1                                            # used while the SOL price is not known yet


class DevWatch:
    def __init__(self, store, rpc=None, seed: Path | None = SEED, now=time.time):
        from insiders.ncbot import FundCheck
        self.s, self.now = store, now
        self.fc = FundCheck(rpc)                                # its funder() / is_busy() only, not its thread
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.res: dict[str, dict] = {}                          # mint -> {"matched", "how"} found by the side thread
        self.stat = {"watched": 0, "asked": 0, "checked": 0, "hits": 0, "spam_off": 0, "error": None}
        self.watch: dict[str, dict] = {}
        self.freq: dict[str, dict] = {}                         # cohort wallet -> {mint: t of its first buy} (24 h)
        self.cohort: dict[str, dict] = {}                       # cohort wallet -> {"role", "coin", "note"} (whatever its watch role)
        self._load(seed)

    @property
    def rpc(self):
        return self.fc.rpc

    @rpc.setter
    def rpc(self, r) -> None:
        self.fc.rpc = r

    def _load(self, seed) -> None:
        with self.s.lock:
            if seed and Path(seed).exists():
                d = json.loads(Path(seed).read_text(encoding="utf-8"))
                for w, info in (d.get("wallets") or {}).items():
                    if w in BOTS or w in HUBS:
                        continue
                    self.s.db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,'on',?)",
                                      (w, info.get("role"), info.get("mint"), info.get("symbol"), d.get("built_at") or 0, info.get("of")))
                self.s.db.commit()
            try:
                rows = list(self.s.db.execute(f"SELECT wallet, cohort, source FROM wallets WHERE cohort IN "
                                              f"({','.join('?' * len(COHORTS))})", COHORTS))
            except Exception:                                    # no research cohorts in this state dir
                rows = []
            for r in rows:
                w, src = r[0], r[2] or ""
                if w in BOTS or w in HUBS or any(k in src for k in COHORT_SKIP_SOURCES):
                    continue
                self.s.db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,'on',?)",
                                  (w, "cohort", r[1], r[1], self.now(), src[:120]))
                self.cohort[w] = {"role": "cohort", "coin": r[1], "symbol": r[1], "note": src[:120]}
            self.s.db.commit()
            for r in self.s.db.execute("SELECT * FROM dev_watch WHERE status='on'"):
                self.watch[r["wallet"]] = dict(r)
            coh = list(self.cohort)
            if coh:                                              # how busy each cohort wallet was in the last 24 h
                for w, m, t in self.s.db.execute(f"SELECT wallet, mint, MIN(t) FROM nc_trade WHERE buy=1 AND t>=? AND wallet IN "
                                                 f"({','.join('?' * len(coh))}) GROUP BY wallet, mint", (self.now() - 86400, *coh)):
                    self.freq.setdefault(w, {})[m] = t
        self.stat["watched"] = len(self.watch)
        self.stat["cohort"] = len(self.cohort)

    # -- engine thread
    def on_create(self, engine, db, c, now: float) -> list:
        w = c.row.get("creator")
        if w and w in self.watch:
            return self._hit(engine, db, c, w, "creator", now)
        return []

    def on_buy(self, engine, db, c, w: str, sol: float, t: float, now: float) -> list:
        """A cohort wallet buying at the launch (the engine thread, on each non-dev buy of a pump.fun coin)."""
        if w not in self.cohort or "DEV_WATCH" in c.signals:
            return []
        seen = self.freq.setdefault(w, {})
        seen.setdefault(c.mint, t)
        for m in [m for m, x in seen.items() if x < now - 86400]:
            del seen[m]
        px = engine.sol_usd
        small = sol * px < COHORT_MIN_USD if px else sol < COHORT_MIN_SOL
        if t - c.t0 > COHORT_EARLY_S or small or len(seen) > COHORT_FREQ_MAX:
            return []
        return self._hit(engine, db, c, w, "buy", now)

    def look(self, c, mc_usd: float | None) -> None:
        """Ask once per coin, from MC $DW_ASK_MC, for the creator's funder (the side thread answers)."""
        if c.dwq or mc_usd is None or mc_usd < DW_ASK_MC or self.rpc is None:
            return
        c.dwq = True
        if c.row.get("creator") in self.watch or "DEV_WATCH" in c.signals:
            return
        try:
            self.q.put_nowait((c.mint, c.row.get("creator"), c.row.get("create_sig")))
            self.stat["asked"] += 1
        except queue.Full:
            pass

    def poll(self, engine, db, now: float) -> list:
        out = []
        for mint in list(self.res):
            r = self.res.pop(mint)
            c = engine.coins.get(mint)
            if c is not None and "DEV_WATCH" not in c.signals:
                out += self._hit(engine, db, c, r["matched"], "funded", now)
        return out

    def _spam(self, db, w: str, mint: str, now: float) -> tuple[int, int]:
        n, dead = db.execute("SELECT COUNT(*), COALESCE(SUM(mc_sol < ?), 0) FROM nc_coin WHERE creator=? AND mint<>? AND t_create>=? "
                             "AND t_create<?", (SPAM_DEAD_MC_SOL, w, mint, now - SPAM_WINDOW_S, now - 600)).fetchone()
        return n, dead

    def _hit(self, engine, db, c, matched: str, how: str, now: float) -> list:
        creator = c.row.get("creator")
        info = (self.cohort.get(matched) if how == "buy" else None) or self.watch.get(matched) or self.cohort.get(matched) or {}
        n, dead = self._spam(db, creator, c.mint, now)
        px = engine.sol_usd
        mc = (c.row.get("mc_sol") or 0) * px if px else None
        if n >= SPAM_MIN and dead / n >= SPAM_DEAD:              # a junk-coin maker: off the watch, no signal
            note = f"bỏ: {n} coin trong 48 giờ, {dead} chết ngay (tạo nhiều coin rác)"
            db.execute("INSERT OR IGNORE INTO dev_hit VALUES (?,?,?,?,?,?,?,?)", (c.mint, c.row.get("symbol"), now, creator, matched, "spam", mc, note))
            if creator in self.watch:
                db.execute("UPDATE dev_watch SET status='spam', note=? WHERE wallet=?", (note, creator))
                del self.watch[creator]
                self.stat["spam_off"] += 1
            return []
        src = f"{info.get('symbol') or (info.get('coin') or '')[:6]}"
        if info.get("role") == "cohort":
            why = f"{HOW[how]}: {matched[:6]}… (nhóm {info.get('coin')}: {(info.get('note') or '')[:60]})"
        else:
            why = f"{HOW[how]}: {matched[:6]}… ({info.get('role') or '?'} của {src or 'coin đã gọi kèo'})"
        engine._signal(db, c, "DEV_WATCH", now, now, [creator, matched], {"why": why, "how": how, "matched": matched,
                                                                         "role": info.get("role"), "coin": info.get("coin"), "symbol": info.get("symbol")})
        db.execute("INSERT OR IGNORE INTO dev_hit VALUES (?,?,?,?,?,?,?,?)", (c.mint, c.row.get("symbol"), now, creator, matched, how, mc, why))
        if how in ("funded", "buy") and creator not in self.watch:   # the creator's next coin is caught at creation
            row = {"wallet": creator, "role": "child", "coin": info.get("coin"), "symbol": info.get("symbol"), "added_t": now,
                   "status": "on", "note": f"được {matched[:6]}… cấp tiền" if how == "funded" else f"coin có {matched[:6]}… (nhóm cũ) mua lúc mở"}
            db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,?,?)", tuple(row.values()))
            self.watch[creator] = row
            self.stat["watched"] = len(self.watch)
        self.stat["hits"] += 1
        engine.bot.open_w(db, c, now, why)
        minute = max(0.0, (now - c.t0) / 60)
        return [{"kind": "DEV_WATCH", "mint": c.mint, "symbol": c.row.get("symbol"), "name": c.row.get("name"), "minute": minute, "why": why}]

    # -- side thread
    def check(self, creator: str, create_sig: str | None) -> dict | None:
        f = self.fc.funder(creator, create_sig)
        if f and f in self.watch and f not in BOTS and f not in HUBS:
            return {"matched": f}
        return None

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                mint, creator, sig = self.q.get(timeout=1)
            except queue.Empty:
                continue
            try:
                r = self.check(creator, sig) if creator else None
                if r:
                    self.res[mint] = r
                self.stat["error"] = None
            except Exception as e:                               # RPC down: this coin is not checked (shown on /healthz)
                self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
            self.stat["checked"] += 1
            if len(self.fc.cache) > 20000:
                self.fc.cache.clear()


def hits(store, limit: int = 100) -> dict:
    rows = store.q("SELECT * FROM dev_hit ORDER BY t DESC LIMIT ?", (limit,))
    w = store.q("SELECT role, status, COUNT(*) AS n FROM dev_watch GROUP BY role, status")
    return {"hits": rows, "watch": w}
