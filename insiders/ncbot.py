"""New Coins: the "Điểm chú ý" score and the PAPER bot that buys on it (nothing is ever signed or sent).

Score (v1, rules, 2026-11-27): computed for every coin at 1, 3, 5 and 10 minutes from what the log stream already has
(no RPC call). A coin is EXCLUDED when one gate fails; otherwise it gets 0..90 points:
  gates     dev sold · dev holds > 10 % · bundle (wallets of the creation slot hold > 20 %) · top-10 holders > 50 %
            · sells > 80 % of buys (dumping) · fewer than 10 buyers
  momentum  40  real SOL in the curve per minute (4 SOL / min = full)                   [strongest signal in the research]
  buyers    25  new buyers per minute (15 = full) + buy pressure (sells < 50 % of buys)
  watched   25  OWNER GROUPS of watched wallets that bought >= 1 SOL (V2 grouping): 1 group = 12, >= 2 groups = 25
  project   10  not scored yet (needs the metadata fetch; kept out of the stream thread)
Every evaluation is stored (nc_score) so the rules can be tuned on real outcomes; the first one >= SCORE_MIN with all
gates passed raises the signal SCORE (nc_signal).

Paper bot: on SCORE, each exit plan in CONFIGS buys SIZE_SOL at the curve state LATENCY_S later (the first trade at or
after it: what a real order sent then would meet), pays FEE each side and the bonding-curve price impact (constant
product on the virtual reserves), and exits on take-profit / stop-loss / trailing stop / max hold, or when the coin
leaves the curve (migration) or its 120-minute window ends (last curve state). Positions: table nc_paper."""
from __future__ import annotations

import json
import os
import statistics as st

from insiders import pumplog as P

CHECKS = (60, 180, 300, 600)                                   # seconds after creation
SCORE_MIN = int(os.environ.get("NC_SCORE_MIN") or 55)
SIZE_SOL = float(os.environ.get("NC_PAPER_SOL") or 0.1)
LATENCY_S = float(os.environ.get("NC_PAPER_LATENCY_S") or 10)
FEE = 0.0125                                                   # pump.fun fee + creator fee, each side (approx.)
CONFIGS = {                                                    # exit plans measured side by side
    "A": {"tp": 1.5, "sl": 0.30, "hold": 900, "label": "chốt +50% · cắt -30% · tối đa 15 phút"},
    "B": {"tp": 2.0, "sl": 0.40, "hold": 1800, "label": "chốt x2 · cắt -40% · tối đa 30 phút"},
    "C": {"arm": 1.3, "trail": 0.25, "sl": 0.35, "hold": 3600, "label": "trailing: từ +30% bám đỉnh -25% · cắt -35% · 60 phút"},
    "D": {"tp": 3.0, "sl": 0.50, "hold": 3600, "label": "chốt x3 · cắt -50% · tối đa 60 phút"},
}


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
    if f["dev_sold"]:
        out.append("dev đã bán")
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


class PaperBot:
    def __init__(self, store, now):
        self.s, self.now = store, now
        self.pos: dict[str, list[dict]] = {}                    # mint -> open / pending positions
        for p in store.q("SELECT * FROM nc_paper WHERE status IN ('pending', 'open')"):
            self.pos.setdefault(p["mint"], []).append(p)

    def open(self, db, c, t: float, s: int, minute: float) -> None:
        for name in CONFIGS:
            cur = db.execute("INSERT INTO nc_paper (mint, symbol, cfg, signal_t, due_t, score, minute, size_sol, status) VALUES (?,?,?,?,?,?,?,?,?)",
                             (c.mint, c.row.get("symbol"), name, t, t + LATENCY_S, s, minute, SIZE_SOL, "pending"))
            self.pos.setdefault(c.mint, []).append({"id": cur.lastrowid, "mint": c.mint, "cfg": name, "due_t": t + LATENCY_S,
                                                   "status": "pending", "signal_t": t, "size_sol": SIZE_SOL, "peak": 1.0})

    def _set(self, db, p, **kw):
        p.update(kw)
        db.execute(f"UPDATE nc_paper SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), p["id"]))

    def on_trade(self, db, mint: str, t: float, vsol, vtok) -> None:
        for p in self.pos.get(mint) or []:
            self._mark(db, p, t, vsol, vtok)
        self._drop(mint)

    def _mark(self, db, p, t, vsol, vtok, force: str | None = None) -> None:
        if not vsol or not vtok:
            return
        if p["status"] == "pending":
            if t < p["due_t"] and not force:
                return
            if force:                                          # the coin ended before the order could be filled
                self._set(db, p, status="closed", reason="không khớp: " + force, ratio=None, exit_t=t)
                return
            tok = tokens_for(p["size_sol"], vsol, vtok)
            self._set(db, p, status="open", entry_t=t, tokens=tok, entry_price=P.price_sol(vsol, vtok), peak=1.0)
            return
        if p["status"] != "open":
            return
        cfg = CONFIGS[p["cfg"]]
        ratio = sol_for(p["tokens"], vsol, vtok) / p["size_sol"]
        peak = max(p.get("peak") or 1.0, ratio)
        reason = force
        if not reason and cfg.get("tp") and ratio >= cfg["tp"]:
            reason = f"chốt lời x{cfg['tp']}"
        elif not reason and ratio <= 1 - cfg["sl"]:
            reason = f"cắt lỗ -{cfg['sl']:.0%}"
        elif not reason and cfg.get("arm") and peak >= cfg["arm"] and ratio <= peak * (1 - cfg["trail"]):
            reason = f"trailing -{cfg['trail']:.0%} từ đỉnh x{peak:.2f}"
        elif not reason and t - p["entry_t"] >= cfg["hold"]:
            reason = f"hết {cfg['hold'] // 60} phút"
        if reason:
            self._set(db, p, status="closed", exit_t=t, ratio=round(ratio, 4), exit_sol=round(ratio * p["size_sol"], 6), reason=reason, peak=round(peak, 4))
        elif peak != p.get("peak"):
            p["peak"] = peak                                   # kept in memory; written at the close

    def tick(self, db, coins: dict, now: float) -> None:
        """Time stops on quiet coins, and positions of coins that left the window / the curve."""
        for mint in list(self.pos):
            c = coins.get(mint)
            vs = c.vs if c is not None else None
            for p in self.pos[mint]:
                if c is None:
                    self._close_dead(db, p, now, "coin hết cửa sổ theo dõi")
                elif c.migrated and vs:
                    self._mark(db, p, now, *vs, force="coin rời curve (tốt nghiệp)")
                elif vs:
                    self._mark(db, p, now, *vs)
            self._drop(mint)

    def _close_dead(self, db, p, now, why):
        if p["status"] == "pending":
            self._set(db, p, status="closed", reason="không khớp: " + why, ratio=None, exit_t=now)
        elif p["status"] == "open":                            # no curve state left: valued at its last mark
            self._set(db, p, status="closed", reason=why, exit_t=now, ratio=p.get("ratio"), exit_sol=None)

    def close_coin(self, db, c, now: float) -> None:
        for p in self.pos.get(c.mint) or []:
            if c.vs:
                self._mark(db, p, now, *c.vs, force="hết cửa sổ 120 phút")
            else:
                self._close_dead(db, p, now, "hết cửa sổ 120 phút")
        self._drop(c.mint)

    def _drop(self, mint):
        ps = [p for p in self.pos.get(mint) or [] if p["status"] in ("pending", "open")]
        if ps:
            self.pos[mint] = ps
        else:
            self.pos.pop(mint, None)


def report(store, since: float = 0) -> dict:
    """Per exit plan: trades, wins, net result after fees / impact / latency, and by score band."""
    rows = store.q("SELECT * FROM nc_paper WHERE signal_t >= ?", (since,))
    out = {"configs": {}, "size_sol": SIZE_SOL, "latency_s": LATENCY_S, "fee": FEE, "score_min": SCORE_MIN,
           "signals": len({r["mint"] for r in rows}), "since": since}
    for name, cfg in CONFIGS.items():
        rs = [r for r in rows if r["cfg"] == name]
        done = [r for r in rs if r["status"] == "closed" and r["ratio"] is not None]
        nets = [r["ratio"] - 1 for r in done]
        eq, peak, dd = 0.0, 0.0, 0.0
        for r in sorted(done, key=lambda r: r["exit_t"] or 0):
            eq += (r["ratio"] - 1) * r["size_sol"]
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
                                "pnl_sol": round(sum(x * SIZE_SOL for x in nets), 4), "max_dd_sol": round(dd, 4),
                                "best": round(max(nets), 3) if nets else None, "worst": round(min(nets), 3) if nets else None,
                                "top3_share": round(sum(sorted((x for x in nets if x > 0), reverse=True)[:3]) / sum(x for x in nets if x > 0), 3)
                                if any(x > 0 for x in nets) else None, "by_score": bands}
    out["recent"] = store.q("SELECT mint, symbol, cfg, score, minute, signal_t, entry_t, exit_t, ratio, reason, status FROM nc_paper "
                            "ORDER BY id DESC LIMIT 60")
    return out
