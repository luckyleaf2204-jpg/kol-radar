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
  - "buy": a cohort wallet buys >= COHORT_MIN_SOL (owner: smaller buys are tests / dust) within COHORT_EARLY_S of the coin's creation (their bundle /
    launch wallets). Wallets that bought > COHORT_FREQ_MAX coins in the last 24 h are skipped there (bots / traders).
The old research network (insiders/devwatch_network.json from insiders/result.json, ~1,250 wallets: funding trees 8
hops deep, linked / external / holders, repeat early buyers, entities; hubs and exchanges dropped) is watched the same
way (role "network").

Only the GROUP (owner, same day): the cohorts' holders / successors and "holds STANK" wallets are investors and are
not watched (COHORT_SKIP_SOURCES); rows of them loaded before are switched off at start.

Builders (owner, same day): a coin that reaches BUILDER_MC_USD within BUILDER_AGE_S is a group's launch: its creator,
its bundle (buyers in the creation transaction / slot, bots and busy traders left out) and their SOL funders (hubs /
busy wallets left out) join the watch (role "builder"), so the next launch of that group is caught.

Children (owner, same day): a side thread scans the SOL each watched wallet SENDS (every SCAN_EVERY_S): a transfer
>= KID_MIN_SOL to a wallet not watched yet adds it ("child", depth + 1, up to KID_DEPTH), so a fresh wallet the group
funds is caught when it creates or buys. Wallets with >= BUSY_PER_DAY transactions a day are not scanned (traders /
bots: their transfers are not a group's), nor exchange / hub wallets."""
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
NETWORK = Path(__file__).with_name("devwatch_network.json")
SCAN_EVERY_S, SCAN_SIGS, SCAN_BACK_S = 2 * 3600, 25, 7 * 86400
KID_MIN_SOL, KID_DEPTH, KIDS_MAX, BUSY_PER_DAY = 0.1, 2, 5000, 25
HOW = {"creator": "dev cũ dùng lại ví", "funded": "ví mới do ví cũ cấp tiền", "buy": "ví nhóm cũ mua ngay lúc mở"}
COHORTS = ("DEPTH", "STANK", "INSIDERS")
COHORT_SKIP_SOURCES = ("successor:", "holder", "ví giữ STANK")   # deposit addresses, holders and their successors
BUILDER_MC_USD, BUILDER_AGE_S, BUILDER_MAX, BUILDER_BUSY_COINS = 50_000.0, 3600, 10, 10
COHORT_EARLY_S, COHORT_MIN_SOL, COHORT_FREQ_MAX = 120.0, 1.0, 3       # owner 2026-11-28: from 1 SOL; 11-29: > 3 coins / 24 h = trader
SERIAL_MIN = 3                      # owner 2026-11-29: a wallet that made >= 3 coins in 48 h is a serial maker, not the group's caller
GROUP_DEAD_S = 600.0                # a group coin under SPAM_DEAD_MC_SOL after 10 min is dead: off the page


class DevWatch:
    def __init__(self, store, rpc=None, seed: Path | None = SEED, now=time.time, network: Path | None = NETWORK):
        from insiders.ncbot import FundCheck
        self.s, self.now = store, now
        self.fc = FundCheck(rpc)                                # its funder() / is_busy() only, not its thread
        self.q: queue.Queue = queue.Queue(maxsize=2000)
        self.res: dict[str, dict] = {}                          # mint -> {"matched", "how"} found by the side thread
        self.stat = {"watched": 0, "asked": 0, "checked": 0, "hits": 0, "spam_off": 0, "error": None,
                     "kids": 0, "kids_found": 0, "scanned": 0, "scan_round": 0, "scan_error": None,
                     "builder_coins": 0, "builder_wallets": 0, "off_investors": 0}
        self.bq: queue.Queue = queue.Queue(maxsize=500)        # builder tracing (the same side thread as the funders)
        self.network = network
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
            if self.network and Path(self.network).exists():      # the old research network
                d = json.loads(Path(self.network).read_text(encoding="utf-8"))
                for w, x in (d.get("wallets") or {}).items():
                    if w in BOTS or w in HUBS:
                        continue
                    note = "; ".join(x.get("src") or [])[:120]
                    self.s.db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,'on',?)",
                                      (w, "network", "mạng cũ", "mạng cũ", d.get("built_at") or 0, note))
                    self.cohort.setdefault(w, {"role": "network", "coin": "mạng cũ", "symbol": "mạng cũ", "note": note})
            keep = set(self.cohort)                              # cohort / network rows no longer on the lists: off
            for r in list(self.s.db.execute("SELECT wallet FROM dev_watch WHERE status='on' AND role IN ('cohort','network')")):
                if r[0] not in keep:
                    self.s.db.execute("UPDATE dev_watch SET status='off', note='không phải ví nhóm (nhà đầu tư)' WHERE wallet=?", (r[0],))
                    self.stat["off_investors"] += 1
            on = {r[0] for r in self.s.db.execute("SELECT wallet FROM dev_watch WHERE status='on'")}
            for r in list(self.s.db.execute("SELECT w.wallet, s.parent FROM dev_watch w LEFT JOIN dev_scan s ON s.wallet=w.wallet "
                                            "WHERE w.status='on' AND w.role='child' AND w.note LIKE 'nhận %'")):
                if not r[1] or r[1] not in on:                    # its parent is not a group wallet (any more)
                    self.s.db.execute("UPDATE dev_watch SET status='off', note='ví mẹ không phải ví nhóm' WHERE wallet=?", (r[0],))
                    self.stat["off_investors"] += 1
            self.s.db.commit()
            for r in self.s.db.execute("SELECT * FROM dev_watch WHERE status='on'"):
                self.watch[r["wallet"]] = dict(r)
                if r["role"] == "builder" or (r["role"] == "child" and str(r["note"] or "").startswith("nhận ")):
                    self.cohort.setdefault(r["wallet"], {"role": "child", "coin": r["coin"], "symbol": r["symbol"], "note": r["note"]})
            coh = list(self.cohort)
            if coh:                                              # how busy each cohort wallet was in the last 24 h
                for w, m, t in self.s.db.execute(f"SELECT wallet, mint, MIN(t) FROM nc_trade WHERE buy=1 AND t>=? AND wallet IN "
                                                 f"({','.join('?' * len(coh))}) GROUP BY wallet, mint", (self.now() - 86400, *coh)):
                    self.freq.setdefault(w, {})[m] = t
        self.stat["watched"] = len(self.watch)
        self.stat["cohort"] = len(self.cohort)
        self.stat["kids"] = sum(1 for r in self.watch.values() if r.get("role") == "child")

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
        if t - c.t0 > COHORT_EARLY_S or sol < COHORT_MIN_SOL or len(seen) > COHORT_FREQ_MAX:
            return []
        return self._hit(engine, db, c, w, "buy", now)

    def builder_look(self, c, mc_usd: float | None, now: float) -> None:
        """A coin that ran to BUILDER_MC_USD early: queue its creator + bundle for the builder tracing (once)."""
        if c.bgq or mc_usd is None or mc_usd < BUILDER_MC_USD or now - c.t0 > BUILDER_AGE_S or self.rpc is None:
            return
        c.bgq = True
        first = {}
        for x in c.tr:                                          # (t, wallet, buy, sol, tokens, price, slot, dev, sig)
            if x[2] and x[1] not in first:
                first[x[1]] = x[8]
        signer = getattr(c, "signer", None)
        bundle = [w for w in sorted(c.tx_buyers | c.slot_buyers) if w not in BOTS and w not in (c.creator, signer)][:BUILDER_MAX]
        ws = [(c.creator, c.row.get("create_sig"), "ví tạo coin")] + ([(signer, c.row.get("create_sig"), "ví bấm tạo coin")] if signer else []) \
            + [(w, first.get(w), "ví bundle") for w in bundle]
        try:
            self.bq.put_nowait((c.mint, c.row.get("symbol"), mc_usd, ws))
        except queue.Full:
            pass

    def builder_trace(self, mint: str, symbol, mc_usd: float, ws: list) -> int:
        """Side thread: the group behind one launch joins the watch (role 'builder'); returns the wallets added."""
        now, added = self.now(), 0
        tag = f"{symbol or mint[:6]} (MC ${mc_usd / 1000:.0f}K)"
        busy = set()                                            # per wallet on the (wallet, t) index: a GROUP BY over all
        for w, _sig, _role in ws:                               # of nc_trade held the store lock for minutes (2026-11-28)
            if not w:
                continue
            with self.s.lock:
                n = self.s.db.execute("SELECT COUNT(DISTINCT mint) FROM nc_trade WHERE wallet=? AND t>=? AND buy=1",
                                      (w, now - 86400)).fetchone()[0]
            if n > BUILDER_BUSY_COINS:
                busy.add(w)
        group = []
        for w, sig, role in ws:
            if not w or (role == "ví bundle" and w in busy):
                continue
            group.append((w, role))
            f = self.fc.funder(w, sig)
            if f and f not in BOTS and f not in HUBS and f not in busy and not self.fc.is_busy(f):
                group.append((f, f"ví cấp vốn cho {role} {w[:6]}…"))
        for w, role in group:
            if w in self.watch:
                continue
            row = {"wallet": w, "role": "builder", "coin": mint, "symbol": symbol, "added_t": now, "status": "on",
                   "note": f"{role} của {tag}"}
            with self.s.lock:
                self.s.db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,?,?)", tuple(row.values()))
                self.s.db.commit()
            self.watch[w] = row
            self.cohort.setdefault(w, {"role": "builder", "coin": tag, "symbol": symbol, "note": row["note"]})
            added += 1
        self.stat["builder_coins"] += 1
        self.stat["builder_wallets"] += added
        self.stat["watched"] = len(self.watch)
        return added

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
        made = db.execute("SELECT COUNT(*) FROM nc_coin WHERE creator=? AND mint<>? AND t_create>=?",
                          (creator, c.mint, now - SPAM_WINDOW_S)).fetchone()[0] + 1
        if made >= SERIAL_MIN:                                   # the group makes ONE coin, buys it, then calls it
            note = f"bỏ: ví tạo {made} coin trong 48 giờ (tạo hàng loạt, không phải ví gọi kèo)"
            db.execute("INSERT OR IGNORE INTO dev_hit VALUES (?,?,?,?,?,?,?,?)", (c.mint, c.row.get("symbol"), now, creator, matched, "spam", mc, note))
            if creator in self.watch:
                db.execute("UPDATE dev_watch SET status='spam', note=? WHERE wallet=?", (note, creator))
                del self.watch[creator]
                self.stat["spam_off"] += 1
            return []
        src = f"{info.get('symbol') or (info.get('coin') or '')[:6]}"
        if info.get("role") in ("cohort", "network", "builder") or (info.get("role") == "child" and how == "buy"):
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
        if info.get("role") != "builder":                     # paper W: the group's own wallets only (owner 2026-11-29);
            engine.bot.open_w(db, c, now, why)                  # builders (any $50K coin's makers) are shown, not bought
        minute = max(0.0, (now - c.t0) / 60)
        return [{"kind": "DEV_WATCH", "mint": c.mint, "symbol": c.row.get("symbol"), "name": c.row.get("name"), "minute": minute, "why": why}]

    # -- side thread
    def check(self, creator: str, create_sig: str | None) -> dict | None:
        f = self.fc.funder(creator, create_sig)
        if f and f in self.watch and f not in BOTS and f not in HUBS and not self.fc.is_busy(f):
            return {"matched": f}
        return None

    def verify_kids(self) -> int:
        """Children added before the busy check: an exchange / hub among them is switched off. Returns how many."""
        off = 0
        for w, row in list(self.watch.items()):
            if row.get("role") != "child" or not str(row.get("note") or "").startswith("nhận "):
                continue
            if self.fc.is_busy(w):
                with self.s.lock:
                    self.s.db.execute("UPDATE dev_watch SET status='off', note=? WHERE wallet=?",
                                      ("ví bận (sàn / hub): " + str(row.get("note"))[:80], w))
                    self.s.db.execute("UPDATE dev_scan SET busy=1 WHERE wallet=?", (w,))
                    self.s.db.commit()
                self.watch.pop(w, None)
                self.cohort.pop(w, None)
                off += 1
        self.stat["kids_busy_off"] = self.stat.get("kids_busy_off", 0) + off
        self.stat["kids"] -= off
        return off

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                b = self.bq.get_nowait()
            except queue.Empty:
                b = None
            if b is not None:
                try:
                    self.builder_trace(*b)
                except Exception as e:                           # RPC down: this launch is not traced
                    self.stat["error"] = f"{type(e).__name__}: {str(e)[:80]}"
                continue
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

    # -- side thread: children (the SOL a watched wallet sends out)
    def _sent(self, w: str, sig: str) -> list:
        try:
            tx = self.fc._call("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}]) or {}
        except RuntimeError:
            return []
        ins = list((tx.get("transaction") or {}).get("message", {}).get("instructions") or [])
        for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
            ins += inner.get("instructions") or []
        out = []
        for i in ins:
            pr = i.get("parsed") if isinstance(i, dict) else None
            if not isinstance(pr, dict) or i.get("program") != "system" or pr.get("type") != "transfer":
                continue
            info = pr.get("info") or {}
            if info.get("source") == w and info.get("destination") not in (None, w):
                out.append((info["destination"], (info.get("lamports") or 0) / 1e9))
        return out

    def scan_one(self, w: str, depth: int, now: float) -> int:
        """New transactions of one watched wallet since the last scan; returns the children added."""
        with self.s.lock:
            r = self.s.db.execute("SELECT * FROM dev_scan WHERE wallet=?", (w,)).fetchone()
        if r is not None and r["busy"]:
            return 0
        p = {"limit": SCAN_SIGS, **({"until": r["last_sig"]} if r is not None and r["last_sig"] else {})}
        sigs = self.fc._call("getSignaturesForAddress", [w, p]) or []
        busy = 0
        if len(sigs) >= SCAN_SIGS and sigs[-1].get("blockTime") and now - sigs[-1]["blockTime"] < 86400 * SCAN_SIGS / BUSY_PER_DAY:
            busy = 1                                              # >= BUSY_PER_DAY transactions a day: a trader / bot
        kids = 0
        if not busy:
            for x in sigs:
                if x.get("err") or (x.get("blockTime") or now) < now - SCAN_BACK_S:
                    continue
                for dst, sol in self._sent(w, x["signature"]):
                    if sol < KID_MIN_SOL or dst in self.watch or dst in BOTS or dst in HUBS or self.stat["kids"] >= KIDS_MAX:
                        continue
                    if self.fc.is_busy(dst):                    # an exchange / hub (>= 1000 transactions): not a group wallet
                        continue
                    parent = self.watch.get(w) or {}
                    note = f"nhận {sol:.2f} SOL từ {w[:6]}… (tầng {depth + 1}, {parent.get('coin') or parent.get('symbol') or '?'})"
                    row = {"wallet": dst, "role": "child", "coin": parent.get("coin"), "symbol": parent.get("symbol"),
                           "added_t": now, "status": "on", "note": note}
                    with self.s.lock:
                        self.s.db.execute("INSERT OR IGNORE INTO dev_watch VALUES (?,?,?,?,?,?,?)", tuple(row.values()))
                        self.s.db.execute("INSERT OR IGNORE INTO dev_scan (wallet, depth, parent) VALUES (?,?,?)", (dst, depth + 1, w))
                    self.watch[dst] = row
                    self.cohort.setdefault(dst, {"role": "child", "coin": row["coin"], "symbol": row["symbol"], "note": note})
                    kids += 1
                    self.stat["kids"] += 1
                    self.stat["kids_found"] += 1
        last = sigs[0]["signature"] if sigs else (r["last_sig"] if r is not None else None)
        with self.s.lock:
            self.s.db.execute("INSERT INTO dev_scan (wallet, depth, last_sig, last_t, busy, kids) VALUES (?,?,?,?,?,?) "
                              "ON CONFLICT(wallet) DO UPDATE SET last_sig=excluded.last_sig, last_t=excluded.last_t, "
                              "busy=excluded.busy, kids=dev_scan.kids + excluded.kids", (w, depth, last, now, busy, kids))
            self.s.db.commit()
        return kids

    def scan_round(self, stop=None) -> int:
        now, kids = self.now(), 0
        with self.s.lock:
            depth = {r["wallet"]: r["depth"] for r in self.s.db.execute("SELECT wallet, depth FROM dev_scan")}
        for w, row in list(self.watch.items()):
            if stop is not None and stop.is_set():
                break
            d = depth.get(w) or 0
            if d >= KID_DEPTH or w in BOTS or w in HUBS or row.get("status") != "on":
                continue
            try:
                kids += self.scan_one(w, d, now)
                self.stat["scan_error"] = None
            except Exception as e:                               # one wallet failing never stops the round
                self.stat["scan_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            self.stat["scanned"] += 1
        self.stat["scan_round"] += 1
        return kids

    def run_scan(self, stop: threading.Event) -> None:
        stop.wait(120)                                           # let the stream and the funder lookups start first
        if self.rpc is not None:
            try:
                self.verify_kids()
            except Exception as e:
                self.stat["scan_error"] = f"{type(e).__name__}: {str(e)[:80]}"
        while not stop.is_set():
            if self.rpc is not None:
                self.scan_round(stop)
            stop.wait(SCAN_EVERY_S)


def hits(store, limit: int = 100) -> dict:
    rows = store.q("SELECT * FROM dev_hit ORDER BY t DESC LIMIT ?", (limit,))
    w = store.q("SELECT role, status, COUNT(*) AS n FROM dev_watch GROUP BY role, status")
    return {"hits": rows, "watch": w}


GROUP_ROLES = ("creator", "funder", "cohort", "network", "child")   # the traced group; builders are any $50K coin's makers


def group_mints(store, since: float) -> list[str]:
    """Coins the traced group made or bought at launch since `since` (not builders, not junk makers)."""
    return [r["mint"] for r in (getattr(store, "qr", None) or store.q)(
        "SELECT DISTINCT h.mint FROM dev_hit h JOIN dev_watch w ON w.wallet=h.matched WHERE h.t>=? AND h.how<>'spam' "
        f"AND w.role IN ({','.join('?' * len(GROUP_ROLES))}) AND h.mint NOT IN (SELECT mint FROM dev_hit WHERE how='spam')",
        (since, *GROUP_ROLES))]


def group_list(store, coins: list[dict]) -> None:
    """c["grp"] on the page's coins: the group's hit (how, which wallet, its old coin), shown in "Nhóm ra coin" + alerted."""
    now = time.time()
    by = {c["mint"]: c for c in coins if not (now - (c.get("t_create") or now) > GROUP_DEAD_S and (c.get("mc_sol") or 0) < SPAM_DEAD_MC_SOL)}
    if not by:                                                   # dead coins (under 40 SOL after 10 min) are not shown
        return
    q = getattr(store, "qr", None) or store.q                    # the page's read-only connection: never holds the store lock
    ms = list(by)
    for i in range(0, len(ms), 500):
        part = ms[i:i + 500]
        hits_ = [r for r in q(f"SELECT h.mint, h.t, h.how, h.matched, h.note, w.role, w.symbol FROM dev_hit h JOIN dev_watch w "
                              f"ON w.wallet=h.matched WHERE h.how<>'spam' AND h.mint IN ({','.join('?' * len(part))}) ORDER BY h.t", part)
                 if r["role"] in GROUP_ROLES]
        cand = sorted({r["mint"] for r in hits_})
        if not cand:
            continue
        spam = {r["mint"] for r in q(f"SELECT mint FROM dev_hit WHERE how='spam' AND mint IN ({','.join('?' * len(cand))})", cand)}
        for c in q(f"SELECT mint, creator, t_create FROM nc_coin WHERE mint IN ({','.join('?' * len(cand))})", cand):
            if c["mint"] in spam or not c["creator"]:
                continue
            n = q("SELECT COUNT(*) AS n FROM (SELECT 1 FROM nc_coin WHERE creator=? AND t_create BETWEEN ? AND ? LIMIT ?)",
                  (c["creator"], c["t_create"] - SPAM_WINDOW_S, c["t_create"] + SPAM_WINDOW_S, SERIAL_MIN))[0]["n"]
            if n >= SERIAL_MIN:                                    # a serial maker's coin (it made more coins, before or later)
                spam.add(c["mint"])
        for r in hits_:
            if r["mint"] in spam or "grp" in by[r["mint"]]:
                continue
            by[r["mint"]]["grp"] = {"t": r["t"], "how": r["how"], "how_txt": HOW.get(r["how"], r["how"]), "wallet": r["matched"],
                                    "role": r["role"], "old": r["symbol"], "why": r["note"]}
