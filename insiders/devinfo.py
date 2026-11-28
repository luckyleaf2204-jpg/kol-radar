"""The creator (dev) of each new coin, for the New Coins table (owner, 2026-11-29): how many coins the dev made, how
high they went (ATH, never "graduated": a graduated coin only filled the curve), how many reached DEV_WIN_USD, the
dev's pump.fun followers, and what the dev holds now.

  coins / ATH   our own stream (nc_coin + nc_obs, read-only connection, the (creator) index), cached STATS_TTL_S.
                A coin's ATH = the highest curve price we saw x supply x SOL/USD now. After a coin graduates our stream
                no longer follows its price: such an ATH is a floor, flagged "grad" (shown as ">= $X").
  followers     pump.fun public profile (insiders.pumpinfo), fetched by one slow side thread (PROFILE_GAP_S between
                calls), kept a day; a page never waits for it (shown "…" until known).
  SOL           getMultipleAccounts, 100 wallets a call, by the same thread, kept SOL_TTL_S.
  tokens        only when a coin is opened (insiders.portfolio.Balances.tokens: budgeted lookups + Jupiter prices).
Our history starts when the stream started (a few days), and most devs use a fresh wallet per coin."""
from __future__ import annotations

import queue
import threading
import time

SUPPLY = 1e9
DEV_WIN_USD = 20_000.0                # "successful" coin = ATH at least this (owner: MC 20-30K is a typical ceiling)
STATS_TTL_S = 120.0
PROFILE_TTL_S = 86400.0
PROFILE_MISS_TTL_S = 3600.0
PROFILE_GAP_S = 1.5
SOL_TTL_S = 600.0
MAX_CREATORS = 400
RECENT = 30


def _rq(store):
    return getattr(store, "qr", None) or store.q


class DevInfo:
    def __init__(self, store, sol_usd=lambda: None, pumpinfo=None, rpc=None, now=time.time, sleep=time.sleep):
        self.s, self.sol_usd, self.pi, self.rpc, self.now, self.sleep = store, sol_usd, pumpinfo, rpc, now, sleep
        self.stats_c: dict[str, tuple[float, dict]] = {}
        self.prof: dict[str, tuple[float, dict | None]] = {}
        self.sol: dict[str, tuple[float, float | None]] = {}
        self.q: queue.Queue = queue.Queue(maxsize=5000)
        self.asked: set[str] = set()
        self.lock = threading.Lock()
        self.stat = {"profiles": 0, "profile_errors": 0, "sol_calls": 0, "sol_errors": 0, "queue": 0}

    # ------------------------------------------------------------------ coins and ATH (our data)
    def raw(self, creators) -> dict[str, list[dict]]:
        """creator -> its coins seen by the stream (one indexed query per 200 creators, cached STATS_TTL_S)."""
        now = self.now()
        want = [c for c in dict.fromkeys(creators) if c][:MAX_CREATORS]
        with self.lock:
            miss = [c for c in want if not (c in self.stats_c and now - self.stats_c[c][0] < STATS_TTL_S)]
        for i in range(0, len(miss), 200):
            part = miss[i:i + 200]
            rows = _rq(self.s)(
                "SELECT c.creator, c.mint, c.symbol, c.t_create, c.price, c.dev_sold, "
                "(SELECT MAX(o.max_price) FROM nc_obs o WHERE o.mint = c.mint) AS mx, "
                "(SELECT MAX(o.migrated) FROM nc_obs o WHERE o.mint = c.mint) AS grad "
                f"FROM nc_coin c WHERE c.creator IN ({','.join('?' * len(part))})", part)
            by = {c: [] for c in part}
            for r in rows:
                by[r["creator"]].append(r)
            with self.lock:
                for c, v in by.items():
                    self.stats_c[c] = (now, v)
                if len(self.stats_c) > 20000:
                    for k in sorted(self.stats_c, key=lambda k: self.stats_c[k][0])[:5000]:
                        del self.stats_c[k]
        with self.lock:
            return {c: self.stats_c[c][1] for c in want if c in self.stats_c}

    @staticmethod
    def summary(coins: list[dict], px: float | None, exclude: set[str]) -> dict:
        items = []
        for r in coins:
            if r["mint"] in exclude:
                continue
            peak = max(r.get("mx") or 0, r.get("price") or 0)
            ath = round(peak * SUPPLY * px, 0) if px and peak else None
            items.append({"mint": r["mint"], "symbol": r.get("symbol"), "t_create": r.get("t_create"), "ath_usd": ath,
                          "grad": bool(r.get("grad")), "dev_sold": bool(r.get("dev_sold"))})
        items.sort(key=lambda x: -(x["t_create"] or 0))
        known = [x for x in items if x["ath_usd"] is not None]
        wins = [x for x in known if x["ath_usd"] >= DEV_WIN_USD]
        best = max(known, key=lambda x: x["ath_usd"], default=None)
        aths = sorted(x["ath_usd"] for x in known)
        return {"coins": len(items), "wins": len(wins), "win_rate": round(len(wins) / len(known), 3) if known else None,
                "ath_best_usd": best["ath_usd"] if best else None, "ath_best_symbol": best["symbol"] if best else None,
                "ath_best_grad": best["grad"] if best else False,
                "ath_median_usd": aths[len(aths) // 2] if aths else None,
                "n10k": sum(1 for a in aths if a >= 10_000), "n50k": sum(1 for a in aths if a >= 50_000),
                "n100k": sum(1 for a in aths if a >= 100_000),
                "dev_sold": sum(1 for x in items if x["dev_sold"]), "since": min((x["t_create"] for x in items if x["t_create"]), default=None),
                "recent": items[:RECENT]}

    # ------------------------------------------------------------------ followers and SOL (side thread)
    def ask(self, creators) -> None:
        for c in creators:
            if c and c not in self.asked and self._stale(c):
                self.asked.add(c)
                try:
                    self.q.put_nowait(c)
                except queue.Full:
                    self.asked.discard(c)
                    break
        self.stat["queue"] = self.q.qsize()

    def _stale(self, c) -> bool:
        now = self.now()
        p, s = self.prof.get(c), self.sol.get(c)
        return not p or now >= p[0] or not s or now - s[0] >= SOL_TTL_S

    def facts(self, c: str) -> dict:
        """What is known now (never waits): followers / username / X, SOL and its USD."""
        p, s, px = self.prof.get(c), self.sol.get(c), self.sol_usd()
        prof = p[1] if p else None
        sol = s[1] if s else None
        return {"profile_known": p is not None, "username": (prof or {}).get("username"), "followers": (prof or {}).get("followers"),
                "x": (prof or {}).get("x"), "sol": sol, "sol_usd": round(sol * px, 2) if sol is not None and px else None,
                "sol_t": s[0] if s else None}

    def work(self, batch_max: int = 100) -> int:
        """One round of the side thread: SOL for up to 100 queued dev wallets (one call), then their profiles."""
        todo = []
        while len(todo) < batch_max:
            try:
                todo.append(self.q.get_nowait())
            except queue.Empty:
                break
        if not todo:
            return 0
        now = self.now()
        need_sol = [c for c in todo if not self.sol.get(c) or now - self.sol[c][0] >= SOL_TTL_S]
        if need_sol and self.rpc:
            try:
                res = self.rpc("getMultipleAccounts", [need_sol, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}
                self.stat["sol_calls"] += 1
                for c, acc in zip(need_sol, res.get("value") or []):
                    self.sol[c] = (self.now(), round(int((acc or {}).get("lamports") or 0) / 1e9, 4))
            except Exception:
                self.stat["sol_errors"] += 1
        for c in todo:
            p = self.prof.get(c)
            if self.pi and (not p or self.now() >= p[0]):
                try:
                    u = self.pi.user(c)
                    self.prof[c] = (self.now() + (PROFILE_TTL_S if u else PROFILE_MISS_TTL_S), u)
                    self.stat["profiles"] += 1
                except Exception:
                    self.stat["profile_errors"] += 1
                self.sleep(PROFILE_GAP_S)
            self.asked.discard(c)
        if len(self.prof) > 50000:
            for k in sorted(self.prof, key=lambda k: self.prof[k][0])[:10000]:
                del self.prof[k]
        if len(self.sol) > 50000:
            for k in sorted(self.sol, key=lambda k: self.sol[k][0])[:10000]:
                del self.sol[k]
        self.stat["queue"] = self.q.qsize()
        return len(todo)

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                n = self.work()
            except Exception:
                n = 0
            if not n:
                stop.wait(2)

    # ------------------------------------------------------------------ what the page gets
    def for_list(self, coins: list[dict]) -> None:
        """Adds c["dev"] (short: no coin list) to each coin of the list, in place. The coin itself is not part of its
        own dev's record."""
        cr = [c.get("creator") for c in coins]
        raw, px = self.raw(cr), self.sol_usd()
        self.ask(cr[:150])                                    # the newest coins first
        for c in coins:
            if c.get("creator") in raw:
                s = self.summary(raw[c["creator"]], px, {c["mint"]})
                s.pop("recent")
                c["dev"] = {**s, **self.facts(c["creator"])}

    def for_coin(self, creator: str, mint: str, balances=None) -> dict:
        st = self.summary(self.raw([creator]).get(creator) or [], self.sol_usd(), {mint})
        self.ask([creator])
        out = {**st, **self.facts(creator), "win_usd": DEV_WIN_USD}
        if balances is not None:
            try:
                t = balances.tokens(creator)
                out["tokens_usd"] = t.get("tokens_usd") if isinstance(t, dict) else None
                out["total_usd"] = t.get("total_usd") if isinstance(t, dict) else None
                out["tokens"] = (t.get("tokens") or [])[:8] if isinstance(t, dict) else []
                out["tokens_note"] = t.get("note") if isinstance(t, dict) else None
            except Exception as e:
                out["tokens_note"] = type(e).__name__
        return out
