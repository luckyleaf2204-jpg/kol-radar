"""Replay the New Coins trades stored by the PC instance and measure the "Điểm chú ý" rules + paper exits on them.

READ ONLY on the database (a read-only connection; nothing is written, nothing is sent). For every coin whose trades
were all seen by the stream (created after the first stream start in the window and at least MIN_AGE ago), the trades
are replayed in order; at 1 / 3 / 5 / 10 minutes the same features as insiders.ncbot are computed; a rule variant
(gate set x score threshold) enters at its first passing checkpoint, filled LATENCY_S later at the curve state of the
first trade after it (reserves rebuilt from the trade price: constant product k = 30 SOL x 1 073 000 000 tokens),
pays the fee both ways and the price impact, and exits by each plan of ncbot.CONFIGS (or at the last trade seen).

usage: python tools/replay_score.py <db> [start_ts] [size_sol]"""
from __future__ import annotations

import math
import sqlite3
import statistics as st
import sys
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import ncbot as B  # noqa: E402
from insiders import pumplog as P  # noqa: E402

K = 30_000_000_000 * 1_073_000_000_000_000
MIN_AGE = 75 * 60


def reserves(price: float) -> tuple[int, int]:
    """Virtual reserves (lamports, raw tokens) of the standard pump.fun curve at a trade price (SOL per token)."""
    r = price * 1e9 / 1e6                                      # lamports per raw token
    vsol = math.sqrt(K * r)
    return int(vsol), int(K / vsol)


class Book:
    def groups(self, ws):
        return {"groups": len(ws), "verified_independent": 0, "linked": 0, "unverified": len(ws)}


GATES = {
    "đủ luật": lambda f: B.gates(f),
    "bỏ luật dev bán": lambda f: [g for g in B.gates(f) if g != "dev đã bán"],
    "bỏ dev bán + bỏ bán>80%": lambda f: [g for g in B.gates(f) if g != "dev đã bán" and not g.startswith("bán ")],
    "chỉ chống bundle/tập trung": lambda f: [g for g in B.gates(f) if g.startswith(("bundle", "10 ví", "dev giữ", "mới "))],
}
THRESHOLDS = (35, 45, 55, 65)


def coin_paths(db, start: float, now: float):
    coins = {r["mint"]: r for r in db.execute("SELECT mint, symbol, creator, t_create, create_slot, create_sig FROM nc_coin "
                                              "WHERE t_create >= ? AND t_create <= ? AND platform='pump.fun'", (start, now - MIN_AGE))}
    trades = defaultdict(list)
    for t in db.execute("SELECT mint, sig, wallet, buy, sol, tokens, price, t, slot, dev, smart FROM nc_trade WHERE t >= ? ORDER BY t, slot", (start,)):
        if t["mint"] in coins:
            trades[t["mint"]].append(t)
    return coins, trades


def replay(meta, ts):
    """Features at each checkpoint, and the curve path (t, vsol, vtok) of the coin."""
    c = SimpleNamespace(t0=meta["t_create"], hold={}, slot_buyers=set(), tx_buyers=set(), smart=[], dev_tokens=0.0, dev_sold=False,
                        buyers=set(), snipe5=set(), vs=None, row={"buy_sol": 0.0, "sell_sol": 0.0, "liq_sol": 0.0, "mc_sol": None})
    path, feats, i = [], {}, 0
    for chk in B.CHECKS:
        while i < len(ts) and ts[i]["t"] <= c.t0 + chk:
            t = ts[i]
            i += 1
            w, tok, dev = t["wallet"], t["tokens"], bool(t["dev"])
            c.hold[w] = c.hold.get(w, 0.0) + (tok if t["buy"] else -tok)
            if t["price"]:
                c.vs = reserves(t["price"])
                c.row["mc_sol"] = t["price"] * P.SUPPLY
            if t["buy"]:
                c.row["buy_sol"] += t["sol"]
                if dev:
                    c.dev_tokens += tok
                else:
                    c.buyers.add(w)
                    if t["sig"] == meta["create_sig"]:
                        c.tx_buyers.add(w)
                    elif t["t"] - c.t0 <= 5 and t["slot"] != meta["create_slot"]:
                        c.snipe5.add(w)
                    if t["slot"] == meta["create_slot"]:
                        c.slot_buyers.add(w)
                    if t["smart"] and w not in c.smart:
                        c.smart.append(w)
            else:
                c.row["sell_sol"] += t["sol"]
                if dev:
                    c.dev_sold = True
        feats[chk] = B.features(c, Book(), c.t0 + chk)
    for t in ts:
        if t["price"]:
            path.append((t["t"], *reserves(t["price"])))
    return feats, path


def simulate(path, signal_t, cfg, size=B.SIZE_SOL):
    fill = next((p for p in path if p[0] >= signal_t + B.LATENCY_S), None)
    if fill is None:
        return None
    tok = B.tokens_for(size, fill[1], fill[2])
    peak, last = 1.0, None
    for t, vs, vt in path:
        if t <= fill[0]:
            continue
        ratio = B.sol_for(tok, vs, vt) / size
        peak, last = max(peak, ratio), ratio
        if cfg.get("tp") and ratio >= cfg["tp"]:
            return ratio
        if ratio <= 1 - cfg["sl"]:
            return ratio
        if cfg.get("arm") and peak >= cfg["arm"] and ratio <= peak * (1 - cfg["trail"]):
            return ratio
        if t - fill[0] >= cfg["hold"]:
            return ratio
    return last if last is not None else B.sol_for(tok, fill[1], fill[2]) / size


def summarize(rets):
    if not rets:
        return None
    nets = [r - 1 for r in rets]
    top = sorted((x for x in nets if x > 0), reverse=True)
    return {"n": len(nets), "win": sum(x > 0 for x in nets) / len(nets), "avg": st.mean(nets), "median": st.median(nets),
            "avg_wo_top3": st.mean(sorted(nets)[:-3]) if len(nets) > 5 else None, "sum": sum(nets)}


def main():
    db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    now = time.time()
    start = float(sys.argv[2]) if len(sys.argv) > 2 else now - 11 * 3600
    coins, trades = coin_paths(db, start, now)
    print(f"coins replayed: {len(trades)} (created {time.strftime('%H:%M', time.gmtime(start))}..{time.strftime('%H:%M', time.gmtime(now - MIN_AGE))} UTC)")
    data = {m: replay(coins[m], ts) for m, ts in trades.items()}
    half = sorted(coins[m]["t_create"] for m in data)[len(data) // 2] if data else 0
    res = defaultdict(lambda: {"all": [], "h1": [], "h2": []})
    base = defaultdict(list)
    for m, (feats, path) in data.items():
        t0 = coins[m]["t_create"]
        if feats[180]["buyers"] >= 10:                          # baseline: every coin with >= 10 buyers at minute 3
            for name, cfg in B.CONFIGS.items():
                r = simulate(path, t0 + 180, cfg)
                if r is not None:
                    base[name].append(r)
        for gname, gfn in GATES.items():
            for th in THRESHOLDS:
                chk = next((k for k in B.CHECKS if not gfn(feats[k]) and B.score(feats[k])[0] >= th), None)
                if chk is None:
                    continue
                for name, cfg in B.CONFIGS.items():
                    r = simulate(path, t0 + chk, cfg)
                    if r is not None:
                        key = (gname, th, name)
                        res[key]["all"].append(r)
                        res[key]["h1" if t0 < half else "h2"].append(r)
    print("\nBASELINE (mọi coin >= 10 người mua ở phút 3, vào phút 3):")
    for name in B.CONFIGS:
        s = summarize(base[name])
        if s:
            print(f"  {name}: n={s['n']:4d} thắng {s['win']:.0%}  TB {s['avg']:+.1%}  trung vị {s['median']:+.1%}  tổng {s['sum']:+.2f}x")
    print("\nVARIANTS (luật · ngưỡng · cách bán): n, thắng, TB/lệnh, trung vị, TB bỏ 3 lệnh tốt nhất, nửa đầu / nửa sau")
    rows = []
    for (g, th, name), v in res.items():
        s, a, b = summarize(v["all"]), summarize(v["h1"]), summarize(v["h2"])
        rows.append((g, th, name, s, a, b))
    rows.sort(key=lambda r: -(r[3]["avg"] if r[3] else -9))
    for g, th, name, s, a, b in rows:
        print(f"  {g:26s} ≥{th:2d} {name}: n={s['n']:4d} thắng {s['win']:.0%}  TB {s['avg']:+6.1%}  trung vị {s['median']:+6.1%}  "
              f"bỏ top3 {(s['avg_wo_top3'] or 0):+6.1%}  | {a['avg'] if a else float('nan'):+.1%} / {b['avg'] if b else float('nan'):+.1%}")


if __name__ == "__main__":
    main()
