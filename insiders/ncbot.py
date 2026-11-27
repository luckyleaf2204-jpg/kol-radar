"""New Coins: the "Điểm chú ý" score and the PAPER bot that buys on it (nothing is ever signed or sent).

Score (v1.1, 2026-11-27): computed for every coin at 1, 3, 5 and 10 minutes from what the log stream already has
(no RPC call). A coin is EXCLUDED when one gate fails; otherwise it gets 0..90 points:
  gates     dev holds > 10 % · bundle (wallets of the creation slot hold > 20 %) · top-10 holders > 50 %
            · sells > 80 % of buys (dumping) · fewer than 10 buyers.  ("dev sold" is shown, no longer a gate: the
            replay of 1 969 coins showed it kept winners out)
  momentum  40  real SOL in the curve per minute (4 SOL / min = full)                   [strongest signal in the research]
  buyers    25  new buyers per minute (15 = full) + buy pressure (sells < 50 % of buys)
  watched   25  OWNER GROUPS of watched wallets that bought >= 1 SOL (V2 grouping): 1 group = 12, >= 2 groups = 25
  project   10  not scored yet (needs the metadata fetch; kept out of the stream thread)
Every evaluation is stored (nc_score); the first one >= SCORE_MIN (65: few, better coins) raises SCORE.

Paper bot: on SCORE, each plan of OPEN_PLANS buys ~PAPER_USD (in SOL at the entry) at the curve state LATENCY_S later
(the first trade at or after it), pays FEE each side and the bonding-curve price impact. Plan E sells in parts:
stop -35 % until x2; x2 -> sell 50 % (the stake is back); x5 -> sell 25 %; the last 25 % rides a 40 % trailing stop
with no price cap; a coin that stops trading for 30 min before x2 is sold at its last price. When the coin leaves the
curve (graduation) or its 120-minute window, E follows the Jupiter USD price (a side thread, free API) up to 72 h.
Plan B (x2 / -40 % / 30 min) runs beside it for comparison. Positions: table nc_paper."""
from __future__ import annotations

import json
import os
import statistics as st
import threading
import time
import urllib.request

from insiders import pumplog as P

CHECKS = (60, 180, 300, 600)                                   # seconds after creation
SCORE_MIN = int(os.environ.get("NC_SCORE_MIN") or 65)
PAPER_USD = float(os.environ.get("NC_PAPER_USD") or 10)        # size of one buy: the user plans ~10 USD for the real bot
SIZE_SOL = float(os.environ.get("NC_PAPER_SOL") or 0.03)       # used when the SOL price is not known yet
LATENCY_S = float(os.environ.get("NC_PAPER_LATENCY_S") or 10)
FEE = 0.0125                                                   # pump.fun fee + creator fee, each side (approx.)
TX_SOL = 0.0004                                                # network + priority fee of one transaction (a real bot pays it)
RENT_SOL = 0.00204                                             # rent of the token account the first buy opens (not reclaimed)


def fixed_cost(stage: int, closed: bool) -> float:
    """SOL a real position pays whatever its size: the token account, the buy, each part sold, the final sell."""
    return RENT_SOL + TX_SOL * (1 + stage + (1 if closed else 0))
EXT_EVERY_S, EXT_STALE_S, MAX_HOLD_S, DEAD_S = 15, 1800, 72 * 3600, 1800
CONFIGS = {                                                    # exit plans; A, C, D only close positions opened earlier
    "E": {"scale": True, "sl": 0.35, "first": 2.0, "part1": 0.5, "second": 5.0, "part2": 0.25, "trail": 0.40,
          "label": "bán dần: cắt -35% · x2 bán 50% · x5 bán 25% · còn lại trailing -40% từ đỉnh, theo cả sau tốt nghiệp"},
    "B": {"tp": 2.0, "sl": 0.40, "hold": 1800, "label": "so sánh: chốt x2 · cắt -40% · tối đa 30 phút"},
    "A": {"tp": 1.5, "sl": 0.30, "hold": 900, "label": "(cũ) chốt +50% · cắt -30% · 15 phút"},
    "C": {"arm": 1.3, "trail": 0.25, "sl": 0.35, "hold": 3600, "label": "(cũ) trailing từ +30% bám đỉnh -25% · 60 phút"},
    "D": {"tp": 3.0, "sl": 0.50, "hold": 3600, "label": "(cũ) chốt x3 · cắt -50% · 60 phút"},
}
OPEN_PLANS = ("E", "B")


# ---------------------------------------------------------------------------------------------------------- score
def features(c, book, now: float) -> dict:
    r = c.row
    minute = max(1 / 60, (now - c.t0) / 60)
    hold = sorted((v for w, v in c.hold.items() if v > 0), reverse=True)
    slot_tok = sum(max(0.0, c.hold.get(w, 0)) for w in c.slot_buyers | c.tx_buyers)
    g = book.groups(set(c.smart)) if c.smart else {"groups": 0, "verified_independent": 0, "linked": 0, "unverified": 0}
    buy, sell = r["buy_sol"] or 0, r["sell_sol"] or 0
    # real SOL in the curve = virtual SOL - the 30 SOL the standard pump.fun curve starts with (exact, from each trade)
    curve = max(0.0, c.vs[0] / 1e9 - 30) if c.vs else (r.get("liq_sol") or 0)
    return {"minute": round(minute, 2), "curve_sol": round(curve, 3), "sol_per_min": round(curve / minute, 3),
            "buyers": len(c.buyers), "buyers_per_min": round(len(c.buyers) / minute, 2), "buy_sol": round(buy, 3), "sell_sol": round(sell, 3),
            "sell_ratio": round(sell / buy, 3) if buy else None, "dev_share": round(c.dev_tokens / P.SUPPLY, 4), "dev_sold": bool(c.dev_sold),
            "bundle_share": round(slot_tok / P.SUPPLY, 4), "top10_share": round(sum(hold[:10]) / P.SUPPLY, 4),
            "snipers": len(c.snipe5), "watched": len(c.smart), **{"w_" + k: v for k, v in g.items()}, "mc_sol": r.get("mc_sol")}


def gates(f: dict) -> list[str]:
    out = []
    if f["dev_share"] > 0.10:
        out.append(f"dev giữ {f['dev_share']:.0%}")
    if f["bundle_share"] > 0.20:
        out.append(f"bundle giữ {f['bundle_share']:.0%}")
    if f["top10_share"] > 0.50:
        out.append(f"10 ví lớn giữ {f['top10_share']:.0%}")
    if f["sell_ratio"] is not None and f["sell_ratio"] > 0.8:
        out.append(f"bán {f['sell_ratio']:.0%} lượng mua")
    if f["buyers"] < 10:
        out.append(f"mới {f['buyers']} người mua")
    return out


def score(f: dict) -> tuple[int, list[str]]:
    mom = min(40.0, 40 * f["sol_per_min"] / 4)
    buy = min(15.0, 15 * f["buyers_per_min"] / 15) + (10 if f["sell_ratio"] is not None and f["sell_ratio"] < 0.5 else
                                                         5 if f["sell_ratio"] is not None and f["sell_ratio"] < 0.7 else 0)
    wat = 25 if f["w_groups"] >= 2 else 12 if f["w_groups"] == 1 else 0
    why = [f"{f['sol_per_min']:.1f} SOL/phút vào curve", f"{f['buyers_per_min']:.0f} ví mua mới/phút"]
    if f["sell_ratio"] is not None:
        why.append(f"bán {f['sell_ratio']:.0%} lượng mua")
    if f["w_groups"]:
        why.insert(0, f"{f['w_groups']} nhóm ví theo dõi ({f['w_verified_independent']} độc lập đã xác minh)")
    if f.get("dev_sold"):
        why.append("⚠ dev đã bán")
    return int(round(mom + buy + wat)), why


def evaluate(engine, db, c, now: float) -> None:
    """At each checkpoint: store the evaluation; the first passing one raises SCORE and opens the paper positions."""
    for chk in CHECKS:
        if chk in c.scored or now < c.t0 + chk:
            continue
        c.scored.add(chk)
        f = features(c, engine.book, c.t0 + chk if now - (c.t0 + chk) < 30 else now)
        g = gates(f)
        s, why = score(f)
        db.execute("INSERT OR IGNORE INTO nc_score VALUES (?,?,?,?,?,?,?)",
                   (c.mint, chk, now, s, int(not g), json.dumps(g, ensure_ascii=False), json.dumps(f)))
        if not g and s >= SCORE_MIN and "SCORE" not in c.signals:
            engine._signal(db, c, "SCORE", now, now, list(c.smart), {"score": s, "minute": f["minute"], "why": why, "features": f})
            engine.bot.open(db, c, now, s, f["minute"])


# ---------------------------------------------------------------------------------------------------------- paper bot
def tokens_for(sol: float, vsol: int, vtok: int) -> float:
    """Raw tokens a buy of `sol` (after fee) gets on the curve (constant product on the virtual reserves)."""
    net = sol * (1 - FEE) * 1e9
    return vtok * net / (vsol + net)


def sol_for(tokens: float, vsol: int, vtok: int) -> float:
    """SOL a sale of `tokens` (raw) gets back on the curve, after fee."""
    return vsol * tokens / (vtok + tokens) / 1e9 * (1 - FEE)


class _Gone:
    """A coin seen for the last time: its last curve state, flagged as having left."""
    def __init__(self, c):
        self.vs, self.migrated = c.vs, True


def _jup(mints: list[str]) -> dict[str, float]:
    out = {}
    for i in range(0, len(mints), 50):
        req = urllib.request.Request("https://lite-api.jup.ag/price/v3?ids=" + ",".join(mints[i:i + 50]),
                                     headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read()) or {}
        out.update({m: float(v["usdPrice"]) for m, v in d.items() if isinstance(v, dict) and v.get("usdPrice")})
    return out


class PaperBot:
    """Paper positions. `m` = the position's multiple: what selling ALL of it now would give back / its cost."""

    def __init__(self, store, now, sol_usd=lambda: None, prices=_jup):
        self.s, self.now, self.sol_usd, self.prices = store, now, sol_usd, prices
        self.pos: dict[str, list[dict]] = {}                    # mint -> open / pending positions
        self.px: dict[str, tuple[float, float]] = {}            # mint -> (USD price, time) for positions off the curve
        self.stat = {"price_calls": 0, "price_error": None}
        self.live = None                                        # insiders.livebot.LiveBot when the owner turned it on
        for p in store.q("SELECT * FROM nc_paper WHERE status IN ('pending', 'open')"):
            self.pos.setdefault(p["mint"], []).append(p)

    # -- opening
    def open(self, db, c, t: float, s: int, minute: float) -> None:
        px = self.sol_usd()
        size = round(PAPER_USD / px, 6) if px else SIZE_SOL
        for name in OPEN_PLANS:
            cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status, sold, got_sol, "
                             "stage, mode) VALUES (?,?,?,?,?,?,?,?,?,0,0,0,'curve')",
                             (c.mint, c.row.get("symbol"), name, t, t + LATENCY_S, s, minute, size, "pending"))
            p = {"id": cur.lastrowid, "mint": c.mint, "symbol": c.row.get("symbol"), "cfg": name, "due_t": t + LATENCY_S, "status": "pending",
                 "signal_t": t, "size_sol": size, "peak": 1.0, "sold": 0.0, "got_sol": 0.0, "stage": 0, "mode": "curve"}
            self.pos.setdefault(c.mint, []).append(p)
            if self.live is not None:
                self.live.paper_event("open", p)                 # the real bot buys at once (only queued here)

    def _set(self, db, p, **kw):
        p.update(kw)
        db.execute(f"UPDATE nc_paper SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), p["id"]))

    # -- marks: on the curve (every trade) and off it (Jupiter USD price)
    def on_trade(self, db, mint: str, t: float, vsol, vtok) -> None:
        for p in self.pos.get(mint) or []:
            if p.get("mode", "curve") != "curve":
                continue
            if p["status"] == "pending":
                if t >= p["due_t"]:
                    tok = tokens_for(p["size_sol"], vsol, vtok)
                    self._set(db, p, status="open", entry_t=t, tokens=tok, entry_price=P.price_sol(vsol, vtok), peak=1.0, last_t=t)
                continue
            if p["status"] == "open":
                self._step(db, p, t, sol_for(p["tokens"], vsol, vtok) / p["size_sol"])
        self._drop(mint)

    def _ext_m(self, p) -> float | None:
        px, sol = self.px.get(p["mint"]), self.sol_usd()
        if not px or not sol or self.now() - px[1] > 120:
            return None
        return p["tokens"] / 10 ** P.TOKEN_DEC * px[0] / sol * (1 - FEE) / p["size_sol"]

    def _step(self, db, p, t: float, m: float, force: str | None = None) -> None:
        """One mark at multiple m: the plan's sells, then the close when nothing is left."""
        cfg = CONFIGS[p["cfg"]]
        peak = max(p.get("peak") or 1.0, m)
        p["peak"], p["last_m"], p["last_t"] = peak, m, t
        sold, got, stage = p.get("sold") or 0.0, p.get("got_sol") or 0.0, p.get("stage") or 0
        size, reason = p["size_sol"], force
        if cfg.get("scale"):
            if not reason and stage == 0 and m <= 1 - cfg["sl"]:
                reason = f"cắt lỗ -{cfg['sl']:.0%}"
            if not reason and stage == 0 and m >= cfg["first"]:
                got, sold, stage = got + cfg["part1"] * m * size, sold + cfg["part1"], 1
                self._set(db, p, sold=sold, got_sol=round(got, 9), stage=stage, peak=round(peak, 4))
                if self.live is not None:
                    self.live.paper_event("part", p, cfg["part1"])                       # 50 % of what is held
            if not reason and stage == 1 and m >= cfg["second"]:
                got, sold, stage = got + cfg["part2"] * m * size, sold + cfg["part2"], 2
                self._set(db, p, sold=sold, got_sol=round(got, 9), stage=stage, peak=round(peak, 4))
                if self.live is not None:
                    self.live.paper_event("part", p, cfg["part2"] / (1 - cfg["part1"]))  # 25 % of the start = 50 % of the rest
            if not reason and stage >= 1 and m <= peak * (1 - cfg["trail"]):
                reason = f"trailing -{cfg['trail']:.0%} từ đỉnh x{peak:.2f}"
            if not reason and p.get("entry_t") and t - p["entry_t"] >= MAX_HOLD_S:
                reason = "hết 72 giờ"
        else:
            if not reason and cfg.get("tp") and m >= cfg["tp"]:
                reason = f"chốt lời x{cfg['tp']}"
            elif not reason and m <= 1 - cfg["sl"]:
                reason = f"cắt lỗ -{cfg['sl']:.0%}"
            elif not reason and cfg.get("arm") and peak >= cfg["arm"] and m <= peak * (1 - cfg["trail"]):
                reason = f"trailing -{cfg['trail']:.0%} từ đỉnh x{peak:.2f}"
            elif not reason and t - p["entry_t"] >= cfg["hold"]:
                reason = f"hết {cfg['hold'] // 60} phút"
        if reason:
            got += (1 - sold) * m * size
            net = got - fixed_cost(stage, True)                  # the result a real wallet would see
            self._set(db, p, status="closed", exit_t=t, ratio=round(net / size, 4), exit_sol=round(net, 9), reason=reason,
                      peak=round(peak, 4), sold=1.0, got_sol=round(got, 9), stage=stage)
            if self.live is not None:
                self.live.paper_event("close", p)

    def tick(self, db, coins: dict, now: float) -> None:
        """Quiet coins, coins that left the curve / the window, and positions followed by price."""
        for mint in list(self.pos):
            self._tick_mint(db, mint, coins.get(mint), now)

    def _tick_mint(self, db, mint: str, c, now: float) -> None:
        for p in self.pos.get(mint) or []:
            if p["status"] == "pending":
                if c is None or c.migrated:
                    self._set(db, p, status="closed", reason="không khớp: coin rời curve / hết cửa sổ", ratio=None, exit_t=now)
                continue
            if p.get("mode", "curve") == "curve":
                left = c is None or c.migrated
                if not left:
                    if (CONFIGS[p["cfg"]].get("scale") and (p.get("stage") or 0) == 0 and p.get("last_t")
                            and now - p["last_t"] >= DEAD_S and c.vs):
                        self._step(db, p, now, sol_for(p["tokens"], *c.vs) / p["size_sol"], force="không còn giao dịch 30 phút")
                    elif not CONFIGS[p["cfg"]].get("scale") and c.vs and now - p["entry_t"] >= CONFIGS[p["cfg"]].get("hold", 1e12):
                        self._step(db, p, now, sol_for(p["tokens"], *c.vs) / p["size_sol"])
                    continue
                m = sol_for(p["tokens"], *c.vs) / p["size_sol"] if c is not None and c.vs else p.get("last_m")
                if CONFIGS[p["cfg"]].get("scale"):           # E keeps riding: followed by the USD price from now on
                    self._set(db, p, mode="ext", last_t=now)
                    p["last_m"] = m
                else:
                    self._step(db, p, now, m or 0.0, force="coin rời curve / hết cửa sổ 120 phút")
            else:                                            # off the curve: Jupiter price
                m = self._ext_m(p)
                if m is not None:
                    self._step(db, p, now, m)
                elif now - (p.get("last_t") or now) >= EXT_STALE_S:
                    self._step(db, p, now, p.get("last_m") or 0.0, force="không có giá 30 phút (ghi theo giá cuối)")
        self._drop(mint)

    def ext_mints(self) -> list[str]:
        return sorted({m for m, ps in self.pos.items() for p in ps if p.get("mode") == "ext" and p["status"] == "open"})

    def run_prices(self, stop: threading.Event) -> None:
        """Side thread: USD prices of the tokens followed off the curve (never in the stream thread)."""
        while not stop.is_set():
            ms = self.ext_mints()
            if ms:
                try:
                    got = self.prices(ms)
                    self.stat["price_calls"] += 1
                    t = time.time()
                    for k, v in got.items():
                        self.px[k] = (v, t)
                    self.stat["price_error"] = None
                except Exception as e:                           # retried next round, shown on /healthz
                    self.stat["price_error"] = f"{type(e).__name__}: {str(e)[:80]}"
            stop.wait(EXT_EVERY_S)

    def close_coin(self, db, c, now: float) -> None:
        """This coin leaves the engine (120-minute window): E moves to the price feed, the other plans close."""
        if c.mint in self.pos:
            self._tick_mint(db, c.mint, _Gone(c), now)

    def _drop(self, mint):
        ps = [p for p in self.pos.get(mint) or [] if p["status"] in ("pending", "open")]
        if ps:
            self.pos[mint] = ps
        else:
            self.pos.pop(mint, None)


def report(store, since: float = 0, engine=None) -> dict:
    """Per exit plan: trades, wins, net result after fees / impact / latency, and by score band."""
    rows = store.q("SELECT * FROM nc_paper WHERE signal_t >= ?", (since,))
    out = {"configs": {}, "size_sol": SIZE_SOL, "paper_usd": PAPER_USD, "latency_s": LATENCY_S, "fee": FEE, "score_min": SCORE_MIN,
           "signals": len({r["mint"] for r in rows}), "since": since}
    for name, cfg in CONFIGS.items():
        rs = [r for r in rows if r["cfg"] == name]
        if not rs and name not in OPEN_PLANS:
            continue
        done = [r for r in rs if r["status"] == "closed" and r["ratio"] is not None]
        nets = [r["ratio"] - 1 for r in done]
        eq, peak, dd = 0.0, 0.0, 0.0
        for r in sorted(done, key=lambda r: r["exit_t"] or 0):
            eq += (r["ratio"] - 1) * (r["size_sol"] or 0)
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        bands = {}
        for lo, hi in ((55, 65), (65, 75), (75, 101)):
            b = [r["ratio"] - 1 for r in done if lo <= (r["score"] or 0) < hi]
            bands[f"{lo}-{hi - 1}"] = {"n": len(b), "avg": round(st.mean(b), 4) if b else None, "win": round(sum(x > 0 for x in b) / len(b), 3) if b else None}
        out["configs"][name] = {"label": cfg["label"], "opened": len(rs), "closed": len(done), "open": sum(r["status"] == "open" for r in rs),
                                "unfilled": sum(1 for r in rs if r["status"] == "closed" and r["ratio"] is None),
                                "win": round(sum(x > 0 for x in nets) / len(nets), 3) if nets else None,
                                "avg": round(st.mean(nets), 4) if nets else None, "median": round(st.median(nets), 4) if nets else None,
                                "pnl_sol": round(sum((r["ratio"] - 1) * (r["size_sol"] or 0) for r in done), 4), "max_dd_sol": round(dd, 4),
                                "riding": sum(1 for r in rs if r["status"] == "open" and r.get("mode") == "ext"),
                                "partial": sum(1 for r in rs if r["status"] == "open" and (r.get("stage") or 0) > 0),
                                "best": round(max(nets), 3) if nets else None, "worst": round(min(nets), 3) if nets else None,
                                "top3_share": round(sum(sorted((x for x in nets if x > 0), reverse=True)[:3]) / sum(x for x in nets if x > 0), 3)
                                if any(x > 0 for x in nets) else None, "by_score": bands}
    out["recent"] = positions(store, engine)
    return out


def positions(store, engine=None, limit: int = 60) -> list[dict]:
    """The latest positions, each with: what was bought, for how much, what was sold and got back, what is still held,
    the coin's price now and the position's multiple now (what selling everything now would give / its cost)."""
    sol_usd = getattr(engine, "sol_usd", None) if engine else None
    live = {p["id"]: p for ps in (engine.bot.pos.values() if engine else []) for p in ps}
    rows = store.q("SELECT p.*, c.price AS coin_price, c.mc_sol AS coin_mc_sol, c.t_create FROM nc_paper p LEFT JOIN nc_coin c ON c.mint=p.mint "
                   "ORDER BY p.id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        mem = live.get(r["id"]) or {}
        size, sold, got = r["size_sol"] or 0, (mem.get("sold") if mem else r["sold"]) or 0, (mem.get("got_sol") if mem else r["got_sol"]) or 0
        m = mem.get("last_m")
        x = {"id": r["id"], "mint": r["mint"], "symbol": r["symbol"], "cfg": r["cfg"], "score": r["score"], "minute": r["minute"],
             "status": r["status"], "mode": mem.get("mode") or r["mode"], "reason": r["reason"], "signal_t": r["signal_t"],
             "entry_t": r["entry_t"], "exit_t": r["exit_t"], "size_sol": size, "size_usd": round(size * sol_usd, 2) if sol_usd else None,
             "entry_mc_sol": round(r["entry_price"] * P.SUPPLY, 1) if r["entry_price"] else None,
             "sold_pct": round(sold * 100), "got_sol": round(got, 6), "held_pct": round((1 - sold) * 100) if r["status"] != "closed" else 0,
             "peak": mem.get("peak") or r["peak"], "ratio": r["ratio"], "sol_usd": sol_usd}
        if r["status"] == "open":
            x["now_mult"] = round(m, 4) if m is not None else None                        # x of the entry price (full position)
            x["now_held_sol"] = round((1 - sold) * m * size, 6) if m is not None else None  # what the part still held is worth now
            stage = (mem.get("stage") if mem else r["stage"]) or 0
            x["now_total"] = (round((got + (1 - sold) * m * size - fixed_cost(stage, True)) / size, 4)   # if all sold now, fees in
                              if m is not None and size else None)
            if x["mode"] == "ext" and engine is not None and engine.bot.px.get(r["mint"]):
                x["now_price_usd"] = engine.bot.px[r["mint"]][0]
                x["now_mc_usd"] = round(engine.bot.px[r["mint"]][0] * P.SUPPLY)
            elif r["coin_mc_sol"]:
                x["now_mc_sol"] = round(r["coin_mc_sol"], 1)
        out.append(x)
    _attach_live(store, out)
    return out


def _attach_live(store, rows: list[dict]) -> None:
    """The real bot's fills beside the paper numbers: entry price vs the paper entry, and the real result."""
    ids = [x["id"] for x in rows if x["cfg"] == "E"]
    if not ids:
        return
    try:
        orders = store.q(f"SELECT pos_id, kind, status, dry, sol, tokens FROM live_order WHERE pos_id IN ({','.join('?' * len(ids))}) "
                         "AND status='ok' ORDER BY id", ids)
    except Exception:                                           # no live_order table yet (older schema)
        return
    by: dict[int, list] = {}
    for o in orders:
        by.setdefault(o["pos_id"], []).append(o)
    entry = {r["id"]: r["entry_price"] for r in store.q(f"SELECT id, entry_price FROM nc_paper WHERE id IN ({','.join('?' * len(ids))})", ids)}
    for x in rows:
        os_ = by.get(x["id"])
        if not os_:
            continue
        buy = next((o for o in os_ if o["kind"] == "buy"), None)
        back = sum(o["sol"] or 0 for o in os_ if o["kind"] != "buy")
        x["live"] = {"dry": bool(buy and buy["dry"]), "spent_sol": buy["sol"] if buy else None, "back_sol": round(back, 6),
                     "sells": sum(1 for o in os_ if o["kind"] != "buy")}
        if buy and buy["tokens"] and entry.get(x["id"]):
            live_px = buy["sol"] / (buy["tokens"] / 10 ** P.TOKEN_DEC)          # SOL per token really paid (fees in)
            x["live"]["entry_vs_paper"] = round(live_px / entry[x["id"]] - 1, 4)  # > 0: the real bot paid more than the paper
        if buy and x["status"] == "closed" and buy["sol"]:
            x["live"]["result"] = round(back / buy["sol"] - 1, 4)
