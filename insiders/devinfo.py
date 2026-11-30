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

import os
import threading
import time

SUPPLY = 1e9
CURVE_MAX_MC_SOL = 450.0             # a standard pump.fun curve tops out ~411 SOL MC: a higher "peak" is bad data
DEV_WIN_USD = 20_000.0                # "successful" coin = ATH at least this (owner: MC 20-30K is a typical ceiling)
STATS_TTL_S = 600.0                  # a dev's history barely moves in 10 min; a refresh of the page's 400 devs costs ~5 s
DEV_CAP = 300                         # a serial maker (up to ~2,000 coins): only its newest DEV_CAP coins are read, the count stays exact
PROFILE_TTL_S = 86400.0
PROFILE_MISS_TTL_S = 3600.0
PROFILE_GAP_S = 1.5
SOL_TTL_S = 600.0
BIG_SOL = 10.0                        # paper plan DB: a dev wallet holds at least this at the coin's birth (top ~4 %)
FOLLOW_MIN = 1000                     # paper plan DF: a dev wallet's pump.fun profile has at least this many followers
BORN_MAX_AGE_S = 90.0                 # a new coin's dev wallets are checked within this time, else given up (counted)
# Telegram "dev mạnh" alert (owner 2026-11-30): a new coin whose dev has > ALERT_FOLLOWERS pump.fun followers, a wallet
# worth > ALERT_USD (SOL at birth x SOL/USD) and a past coin with ATH > ALERT_ATH_USD. ALERT_MODE all = every condition
# (default), any = one is enough. A dev passing the cheap checks (SOL, history) gets its profile fetched first and is
# kept ALERT_MAX_AGE_S instead of BORN_MAX_AGE_S, so the slow pump.fun API does not make it miss.
ALERT_FOLLOWERS = int(os.environ.get("DEV_ALERT_FOLLOWERS") or 3000)
ALERT_USD = float(os.environ.get("DEV_ALERT_USD") or 5_000)          # owner 2026-11-30: $10K -> $5K
# owner 2026-11-30: no alert when the dev's last ALERT_STREAK_N coins (this one excluded) all stayed under ALERT_STREAK_USD
ALERT_STREAK_N = int(os.environ.get("DEV_ALERT_STREAK_N") or 3)
ALERT_STREAK_USD = float(os.environ.get("DEV_ALERT_STREAK_USD") or 20_000)
# owner 2026-11-30: a serial maker (ALERT_MAX_COINS+ past coins over its dev wallets, e.g. 200 launches, nearly all
# pump-and-dumps) is never alerted, whatever its wallet, followers or best ATH
ALERT_MAX_COINS = int(os.environ.get("DEV_ALERT_MAX_COINS") or 20)
ALERT_ATH_USD = float(os.environ.get("DEV_ALERT_ATH") or 20_000)
ALERT_MODE = (os.environ.get("DEV_ALERT_MODE") or "all").lower()
ALERT_MAX_AGE_S = 600.0
MAX_CREATORS = 400
RECENT = 30


def _rq(store):
    return getattr(store, "qr", None) or store.q


class DevInfo:
    def __init__(self, store, sol_usd=lambda: None, pumpinfo=None, rpc=None, now=time.time, sleep=time.sleep, get_user=None):
        """pumpinfo: truthy = fetch pump.fun profiles (get_user, default insiders.pumpinfo._get: 404 -> None)."""
        from insiders.pumpinfo import _get
        self.s, self.sol_usd, self.pi, self.rpc, self.now, self.sleep = store, sol_usd, pumpinfo, rpc, now, sleep
        self.get_user = get_user or _get
        self.sol_todo: set[str] = set()
        self.prof_todo: list[str] = []
        self.prof_set: set[str] = set()
        self.backoff = PROFILE_GAP_S
        self.stats_c: dict[str, tuple[float, dict]] = {}
        self.total_c: dict[str, int] = {}                     # creator -> all its coins (when more than DEV_CAP were read)
        self.fetch_lock = threading.Lock()                    # one refresh at a time: other page requests use what is known
        self.born: list[dict] = []                            # new coins whose dev wallets are being checked (plans DB / DF)
        self.on_hit = None                                    # callback(kind "DB" | "DF", mint, why, t_create)
        self.alert = None                                     # callback(text): Telegram "dev mạnh" (see ALERT_*)
        self.alerts: list[dict] = []                          # the last 50 alerts, newest first (healthz)
        self.prof: dict[str, tuple[float, dict | None]] = {}
        self.sol: dict[str, tuple[float, float | None]] = {}
        self.lock = threading.Lock()
        self.stat = {"profiles": 0, "profile_errors": 0, "profile_error": None, "sol_calls": 0, "sol_errors": 0, "queue": 0,
                     "born": 0, "born_sol_checked": 0, "born_prof_checked": 0, "born_prof_missed": 0, "hits_db": 0, "hits_df": 0,
                     "alert_cands": 0, "alerts": 0, "alert_errors": 0, "alert_missed": 0, "alert_skip_streak": 0, "alert_skip_serial": 0}

    # ------------------------------------------------------------------ coins and ATH (our data)
    def raw(self, creators) -> dict[str, list[dict]]:
        """creator -> its coins seen by the stream (indexed queries per 200 creators, cached STATS_TTL_S). Unknown creators
        are read now (one request at a time); expired ones are refreshed by ONE request while the others use the old
        record (concurrent page polls used to redo the same ~5 s of reads in parallel: 50 s responses)."""
        now = self.now()
        want = [c for c in dict.fromkeys(creators) if c][:MAX_CREATORS]
        with self.lock:
            missing = [c for c in want if c not in self.stats_c]
            stale = [c for c in want if c in self.stats_c and now - self.stats_c[c][0] >= STATS_TTL_S]
        if missing:
            with self.fetch_lock:
                with self.lock:
                    missing = [c for c in missing if c not in self.stats_c]
                self._load(missing, now)
        if stale and self.fetch_lock.acquire(blocking=False):
            try:
                self._load(stale, now)
            finally:
                self.fetch_lock.release()
        with self.lock:
            return {c: self.stats_c[c][1] for c in want if c in self.stats_c}

    _COLS = ("c.mint, c.symbol, c.t_create, c.price, c.dev_sold, "
             "(SELECT MAX(o.max_price) FROM nc_obs o WHERE o.mint = c.mint) AS mx, "
             "(SELECT MAX(o.migrated) FROM nc_obs o WHERE o.mint = c.mint) AS grad ")

    def _load(self, miss: list[str], now: float) -> None:
        q = _rq(self.s)
        for i in range(0, len(miss), 200):
            part = miss[i:i + 200]
            ph = ",".join("?" * len(part))
            n = {r["creator"]: r["n"] for r in q(f"SELECT creator, COUNT(*) AS n FROM nc_coin WHERE creator IN ({ph}) GROUP BY creator", part)}
            light = [c for c in part if n.get(c, 0) <= DEV_CAP]
            by = {c: [] for c in part}
            if light:
                for r in q(f"SELECT c.creator, {self._COLS} FROM nc_coin c WHERE c.creator IN ({','.join('?' * len(light))})", light):
                    by[r["creator"]].append(r)
            for c in part:
                if n.get(c, 0) > DEV_CAP:                         # newest DEV_CAP only (the (creator) index, then a sort)
                    by[c] = q(f"SELECT c.creator, {self._COLS} FROM nc_coin c WHERE c.creator=? ORDER BY c.t_create DESC LIMIT ?", (c, DEV_CAP))
            for r in q(                                           # coins these wallets SIGNED for another creator
                    f"SELECT s.signer, {self._COLS} FROM nc_signer s JOIN nc_coin c ON c.mint = s.mint WHERE s.signer IN ({ph}) "
                    f"LIMIT {DEV_CAP * 4}", part):
                by[r["signer"]].append({**r, "signed": True})
            with self.lock:
                for c, v in by.items():
                    self.stats_c[c] = (now, v)
                    if n.get(c, 0) > DEV_CAP:
                        self.total_c[c] = n[c]
                    else:
                        self.total_c.pop(c, None)
                if len(self.stats_c) > 20000:
                    for k in sorted(self.stats_c, key=lambda k: self.stats_c[k][0])[:5000]:
                        del self.stats_c[k]
                        self.total_c.pop(k, None)

    def _count(self, w: str, s: dict) -> dict:
        """A serial maker read capped: its coin count is the real one (minus the coin shown)."""
        t = self.total_c.get(w)
        if t:
            s["coins"] = max(s["coins"], t - 1)
            s["capped"] = DEV_CAP
        return s

    @staticmethod
    def summary(coins: list[dict], px: float | None, exclude: set[str]) -> dict:
        items = []
        for r in coins:
            if r["mint"] in exclude:
                continue
            peak = max(r.get("mx") or 0, r.get("price") or 0)
            if peak * SUPPLY > CURVE_MAX_MC_SOL:                # above what a standard curve can reach: a bad price
                peak = 0
            ath = round(peak * SUPPLY * px, 0) if px and peak else None
            items.append({"mint": r["mint"], "symbol": r.get("symbol"), "t_create": r.get("t_create"), "ath_usd": ath,
                          "grad": bool(r.get("grad")), "dev_sold": bool(r.get("dev_sold")), "signed": bool(r.get("signed"))})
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
                "signed_for_others": sum(1 for x in items if x["signed"]),
                "dev_sold": sum(1 for x in items if x["dev_sold"]), "since": min((x["t_create"] for x in items if x["t_create"]), default=None),
                "recent": items[:RECENT]}

    # ------------------------------------------------------------------ followers and SOL (side thread)
    def ask(self, creators) -> None:
        """Queue the dev wallets of the page: SOL in batches of 100 (fast), profiles one by one, newest asked first."""
        now = self.now()
        with self.lock:
            for c in reversed([c for c in creators if c]):        # the list is newest first: the newest ends on top
                s, p = self.sol.get(c), self.prof.get(c)
                if not s or now - s[0] >= SOL_TTL_S:
                    self.sol_todo.add(c)
                if self.pi is not None and (not p or now >= p[0]) and c not in self.prof_set:
                    self.prof_todo.append(c)
                    self.prof_set.add(c)
            if len(self.prof_todo) > 3000:                      # old asks are dropped first
                drop = self.prof_todo[:-3000]
                self.prof_todo = self.prof_todo[-3000:]
                self.prof_set.difference_update(drop)
            self.stat["queue"] = len(self.prof_todo)

    def facts(self, c: str) -> dict:
        """What is known now (never waits): followers / username / X, SOL and its USD. profile: None = not known yet,
        False = the wallet has no pump.fun profile, else the profile."""
        p, s, px = self.prof.get(c), self.sol.get(c), self.sol_usd()
        prof = p[1] if p else None
        sol = s[1] if s else None
        return {"profile_known": p is not None, "has_profile": bool(prof), "username": (prof or {}).get("username"),
                "followers": (prof or {}).get("followers") if prof else (0 if p else None),
                "x": (prof or {}).get("x"), "sol": sol, "sol_usd": round(sol * px, 2) if sol is not None and px else None,
                "sol_t": s[0] if s else None}

    def _profile(self, c: str):
        """pump.fun profile: dict, False (404: no profile), or raises (network / rate limit: asked again later)."""
        from insiders.pumpinfo import API
        d = self.get_user(f"{API}/users/{c}")
        if not isinstance(d, dict) or not d.get("username"):
            return False
        return {"username": d.get("username"), "followers": d.get("followers"), "x": d.get("x_username")}

    def _dev_check(self, b: dict) -> None:
        """The 'dev mạnh' alert for one new coin, over its dev wallets together (creator and signer = one dev): best
        followers, richest wallet in USD, best past ATH (this coin excluded). Sent once; unknown followers wait."""
        if b.get("alerted") or b["sol"] is None:
            return
        px = self.sol_usd()
        if "ath" not in b:                                      # history once per coin (cached reads, read-only)
            try:
                raw = self.raw(b["ws"])
                best = [self.summary(raw.get(w, []), px, {b["mint"]}) for w in b["ws"]]
                top = max(best, key=lambda s: s.get("ath_best_usd") or 0, default={})
                b["ath"], b["ath_sym"] = top.get("ath_best_usd"), top.get("ath_best_symbol")
                b["n_coins"], b["n_wins"] = sum(s["coins"] for s in best), sum(s["wins"] for s in best)
                seen, last = set(), []                          # newest coins over all dev wallets
                for x in sorted((x for s in best for x in s["recent"]), key=lambda x: -(x["t_create"] or 0)):
                    if x["mint"] not in seen:
                        seen.add(x["mint"])
                        last.append(x["ath_usd"])
                last = last[:ALERT_STREAK_N]
                b["flop_streak"] = bool(px) and ALERT_STREAK_N > 0 and len(last) == ALERT_STREAK_N and                     all((a or 0) < ALERT_STREAK_USD for a in last)
            except Exception:
                b["ath"], b["ath_sym"], b["n_coins"], b["n_wins"], b["flop_streak"] = None, None, 0, 0, False
        if ALERT_MAX_COINS > 0 and (b.get("n_coins") or 0) >= ALERT_MAX_COINS:   # serial maker: a rug machine
            if not b.get("serial_counted"):
                b["serial_counted"] = True
                self.stat["alert_skip_serial"] += 1
            return
        if b.get("flop_streak"):                                # last 3 coins all under $20K: not worth a ring
            if not b.get("flop_counted"):
                b["flop_counted"] = True
                self.stat["alert_skip_streak"] += 1
            return
        sol = max((v for v in b["sol"].values() if v is not None), default=0.0)
        usd = sol * px if px else None
        rich = usd is not None and usd > ALERT_USD
        hist = (b["ath"] or 0) > ALERT_ATH_USD
        profs = [self.prof[w][1] for w in b["ws"] if w in self.prof]
        fol = max(((u or {}).get("followers") or 0 for u in profs), default=None)
        user = next(((u or {}).get("username") for u in profs if u and (u.get("followers") or 0) == fol), None)
        known = len(profs) == len(b["ws"])
        famous = fol is not None and fol > ALERT_FOLLOWERS
        if ALERT_MODE == "any":
            ok = rich or hist or famous
        else:
            if not (rich and hist):
                return
            if not b.get("cand"):
                b["cand"] = True                                # profile fetched first, kept longer
                self.stat["alert_cands"] += 1
            if not famous and not known:
                return                                          # followers not known yet
            ok = famous
        if not ok:
            return
        b["alerted"] = True
        sym = self._symbol(b["mint"])
        fol_line = (f"Followers pump.fun: {fol:,}" + (f" ({user})" if user else "")) if fol is not None else "Followers: chưa rõ"
        if b.get("ath"):
            ath_line = f"Coin cũ ATH cao nhất: ${b['ath']:,.0f}" + (f" ({b['ath_sym']})" if b.get("ath_sym") else "")
            ath_line += f" · {b['n_wins']}/{b['n_coins']} coin ≥ ${DEV_WIN_USD:,.0f}"
        else:
            ath_line = "Coin cũ: chưa thấy"
        lines = [f"🔔 <b>DEV MẠNH</b> {sym} · https://pump.fun/coin/{b['mint']}", fol_line,
                 f"Ví dev: {sol:,.1f} SOL" + (f" ≈ ${usd:,.0f}" if usd is not None else ""), ath_line,
                 f"Dev: {b['ws'][0]}" + (f" · ví bấm tạo {b['ws'][1]}" if len(b["ws"]) > 1 else ""),
                 f"Biết sau {self.now() - b['t']:.0f}s kể từ lúc tạo. Chỉ là cảnh báo, không phải lời khuyên mua."]
        self.alerts.insert(0, {"mint": b["mint"], "symbol": sym, "t": self.now(), "followers": fol, "sol": sol,
                               "usd": round(usd, 0) if usd is not None else None, "ath": b.get("ath")})
        del self.alerts[50:]
        self.stat["alerts"] += 1
        if self.alert is not None:
            try:
                self.alert("\n".join(lines))
            except Exception as e:
                self.stat["alert_errors"] += 1
                self.stat["alert_error"] = type(e).__name__

    def _symbol(self, mint: str) -> str:
        try:
            r = _rq(self.s)("SELECT symbol FROM nc_coin WHERE mint=?", (mint,))
            return (r[0]["symbol"] if r else None) or mint[:6]
        except Exception:
            return mint[:6]

    def on_create(self, mint: str, wallets, t_create: float) -> None:
        """A new coin: its dev wallets (creator, and the signer when another) get a FRESH balance and their pump.fun
        profile checked first; a hit calls on_hit (paper plans DB / DF)."""
        ws = [w for w in dict.fromkeys(wallets) if w]
        with self.lock:
            self.born.append({"mint": mint, "ws": ws, "t": t_create, "asked": self.now(), "sol": None, "hits": set(),
                              "prof_done": False})
            self.stat["born"] += 1
            if len(self.born) > 3000:
                self.born = self.born[-3000:]

    def _hit(self, b: dict, kind: str, why: str) -> None:
        if kind in b["hits"] or self.on_hit is None:
            return
        b["hits"].add(kind)
        self.stat["hits_" + kind.lower()] += 1
        try:
            self.on_hit(kind, b["mint"], why, b["t"])
        except Exception as e:
            self.stat["hit_error"] = f"{type(e).__name__}: {str(e)[:80]}"

    @staticmethod
    def _role(b: dict, w: str) -> str:
        return "người tạo" if w == b["ws"][0] else "ví bấm tạo"

    def _born_round(self) -> int:
        """Fresh SOL of the new coins' dev wallets (one call for up to 100 wallets), then their followers if known."""
        n = 0
        with self.lock:
            todo = [b for b in self.born if b["sol"] is None][:50]
        ws = list(dict.fromkeys(w for b in todo for w in b["ws"]))[:100]
        if ws and self.rpc:
            try:
                res = self.rpc("getMultipleAccounts", [ws, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}
                self.stat["sol_calls"] += 1
                for w, acc in zip(ws, res.get("value") or []):
                    self.sol[w] = (self.now(), round(int((acc or {}).get("lamports") or 0) / 1e9, 4))
                for b in todo:
                    if all(w in ws for w in b["ws"]):
                        b["sol"] = {w: self.sol[w][1] for w in b["ws"]}
                        self.stat["born_sol_checked"] += 1
                        big = [(w, v) for w, v in b["sol"].items() if v >= BIG_SOL]
                        if big:
                            w, v = max(big, key=lambda x: x[1])
                            self._hit(b, "DB", f"{self._role(b, w)} có {v:,.1f} SOL lúc tạo coin")
                n += len(ws)
            except Exception:
                self.stat["sol_errors"] += 1
        with self.lock:
            live = list(self.born)
        for b in live:                                        # followers known (cache or just fetched)
            if b["prof_done"]:
                continue
            known = [w for w in b["ws"] if w in self.prof]
            for w in known:
                u = self.prof[w][1]
                if u and (u.get("followers") or 0) >= FOLLOW_MIN:
                    self._hit(b, "DF", f"{self._role(b, w)} có {u['followers']:,} follower pump.fun ({u.get('username')})")
            if len(known) == len(b["ws"]):
                b["prof_done"] = True
                self.stat["born_prof_checked"] += 1
        for b in live:                                        # the "dev mạnh" alert (needs SOL; waits for followers)
            try:
                self._dev_check(b)
            except Exception as e:
                self.stat["alert_errors"] += 1
                self.stat["alert_error"] = type(e).__name__
        return n

    def _next_profile(self):
        """The wallet whose profile is fetched next: a new coin's dev (newest first, still in its window), else the page's."""
        now = self.now()
        with self.lock:
            for b in reversed(self.born):                       # alert candidates first (rich + good history)
                if not b.get("cand") or b.get("alerted"):
                    continue
                for w in b["ws"]:
                    p = self.prof.get(w)
                    if not p or now >= p[0]:
                        return w
            for b in reversed(self.born):
                if b["prof_done"] or now - b["asked"] > BORN_MAX_AGE_S - 1:
                    continue
                for w in b["ws"]:
                    p = self.prof.get(w)
                    if not p or now >= p[0]:
                        return w
            c = self.prof_todo.pop() if self.prof_todo else None
            if c:
                self.prof_set.discard(c)
            self.stat["queue"] = len(self.prof_todo)
            return c

    def work(self) -> int:
        """One round of the side thread: the new coins' dev wallets first (fresh SOL, followers), then the page's
        wallets (SOL of up to 100 in one call), then ONE profile."""
        n = self._born_round()
        with self.lock:
            part = list(self.sol_todo)[:100]
            self.sol_todo.difference_update(part)
        if part and self.rpc:
            try:
                res = self.rpc("getMultipleAccounts", [part, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}
                self.stat["sol_calls"] += 1
                for c, acc in zip(part, res.get("value") or []):
                    self.sol[c] = (self.now(), round(int((acc or {}).get("lamports") or 0) / 1e9, 4))
            except Exception:
                self.stat["sol_errors"] += 1
            n += len(part)
        c = self._next_profile() if self.pi is not None else None
        if c:
            try:
                u = self._profile(c)
                self.prof[c] = (self.now() + (PROFILE_TTL_S if u else PROFILE_MISS_TTL_S), u)
                self.stat["profiles"] += 1
                self.backoff = PROFILE_GAP_S
            except Exception as e:                              # not known: shown as unknown, asked again later
                self.stat["profile_errors"] += 1
                self.stat["profile_error"] = type(e).__name__
                self.backoff = min(300.0, self.backoff * 2)
            self.sleep(self.backoff)
            n += 1
        with self.lock:                                         # coins given up: followers not known in time
            now = self.now()
            def keep(b):
                life = ALERT_MAX_AGE_S if b.get("cand") and not b.get("alerted") else BORN_MAX_AGE_S
                return now - b["asked"] <= life
            gone = [b for b in self.born if not keep(b)]
            self.stat["born_prof_missed"] += sum(1 for b in gone if not b["prof_done"])
            self.stat["alert_missed"] += sum(1 for b in gone if b.get("cand") and not b.get("alerted"))
            self.born = [b for b in self.born if keep(b)]
            for d in (self.prof, self.sol):
                if len(d) > 50000:
                    for k in sorted(d, key=lambda k: d[k][0])[:10000]:
                        del d[k]
        return n

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                n = self.work()
            except Exception:
                n = 0
            if not n:
                stop.wait(2)

    # ------------------------------------------------------------------ what the page gets
    def signers(self, mints) -> dict[str, str]:
        """mint -> the wallet that signed its create, only where it is not the creator (insiders.newcoins nc_signer)."""
        ms = [m for m in mints if m]
        out = {}
        for i in range(0, len(ms), 500):
            part = ms[i:i + 500]
            try:
                out.update({r["mint"]: r["signer"] for r in _rq(self.s)(
                    f"SELECT mint, signer FROM nc_signer WHERE mint IN ({','.join('?' * len(part))})", part)})
            except Exception:                                   # an old database without the table
                return {}
        return out

    def for_list(self, coins: list[dict]) -> None:
        """Adds c["dev"] (the creator; short: no coin list) to each coin of the list, in place, and c["dev_signer"] when
        another wallet signed the create (two people, or two wallets: shown apart). A coin is not part of its own record."""
        sg = self.signers([c.get("mint") for c in coins])
        cr = [c.get("creator") for c in coins]
        raw, px = self.raw(cr + list(sg.values())), self.sol_usd()
        self.ask([w for c in coins for w in (c.get("creator"), sg.get(c.get("mint"))) if w][:300])   # newest coins first
        for c in coins:
            for key, w in (("dev", c.get("creator")), ("dev_signer", sg.get(c.get("mint")))):
                if w and w in raw:
                    s = self._count(w, self.summary(raw[w], px, {c["mint"]}))
                    s.pop("recent")
                    c[key] = {**s, **self.facts(w), "wallet": w}

    def for_coin(self, creator: str, mint: str, balances=None) -> dict:
        """The creator's full record (+ tokens when balances is given); see signer_for_coin for the signing wallet."""
        st = self._count(creator, self.summary(self.raw([creator]).get(creator) or [], self.sol_usd(), {mint}))
        self.ask([creator])
        out = {**st, **self.facts(creator), "win_usd": DEV_WIN_USD, "wallet": creator}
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

    def signer_for_coin(self, mint: str, balances=None) -> dict | None:
        """The wallet that signed this coin's create when it is not the creator: its own full record, or None."""
        w = self.signers([mint]).get(mint)
        return self.for_coin(w, mint, balances) if w else None
