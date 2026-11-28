"""Variants of plan X (Early Flow) on the recorded pump.fun trades, with an out-of-sample split. Read only, research.

Step 1 (slow, cached): for every coin and every second with trades at age 30..180 s, the measures of insiders/flow.py
(the same function the live plan uses). Step 2: each entry variant = the first moment that passes its rules; each
exit variant simulated on the real trade prices after LAT_S, net of COST (same as tools/replay_xs.py).
Coins are split by creation time: TRAIN = first 2/3, TEST = last 1/3. Variants are ranked on TRAIN only (average
without the top 3, n >= MIN_N); TEST shows whether that holds on coins the choice never saw.
usage: python -X utf8 tools/x_variants.py <insiders_track.db> <cache.pkl> [lat_s]"""
from __future__ import annotations

import bisect
import collections
import itertools
import multiprocessing as mp
import pickle
import sqlite3
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import flow as F  # noqa: E402

COST, AGE_LO, AGE_HI, TAIL_S, MIN_N = 0.055, 30, 180, 3600, 60
KEYS = ("age", "net15", "net15p", "net60", "indep", "new15", "new15p", "buy15", "buy15p", "top", "rise30", "rise0",
        "dev_sold", "dev30", "csell", "real", "buyers", "mc")


def _coin(args):
    m, t0, cslot, tr = args
    ts = [x[0] for x in tr]
    rows = []
    for i, x in enumerate(tr):
        age = x[0] - t0
        if age > AGE_HI:
            break
        if age < AGE_LO or (i + 1 < len(tr) and tr[i + 1][0] == x[0]):
            continue
        f = F.features(tr[:i + 1], t0, cslot, x[0])
        w = f["w"]
        rows.append((age, w["15"]["net"], w["15p"]["net"], w["60"]["net"], f["independent"], w["15"]["new"], w["15p"]["new"],
                     w["15"]["buy"], w["15p"]["buy"], f["top_share"], f["rise_30"],
                     f["price"] / f["p0"] if f["p0"] else 1.0, f["dev_sold"], f["dev_sell_30"], f["cluster_sell_30"],
                     f["real_sol"], f["buyers"], f["price"] * 1e9))
    if not rows:
        return None
    j = bisect.bisect_right(ts, t0 + AGE_HI + TAIL_S + 60)
    return m, t0, rows, [(x[0], x[5]) for x in tr[:j]]


def build(dbp: str, out: str) -> None:
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=60)
    coins = {m: (t0, sl) for m, t0, sl in db.execute("SELECT mint, t_create, create_slot FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev FROM nc_trade "
                                                      "WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev))
    jobs = []
    for m, tr in by.items():
        if m in coins and sum(1 for x in tr if x[0] - coins[m][0] <= AGE_HI) >= 8:
            jobs.append((m, coins[m][0], coins[m][1], tr))
    print(f"{len(by)} coins with trades, {len(jobs)} with >= 8 trades by {AGE_HI} s", flush=True)
    t = time.time()
    with mp.Pool(max(1, mp.cpu_count() - 2)) as pool:
        res = [r for r in pool.imap_unordered(_coin, jobs, chunksize=20) if r]
    print(f"measures in {time.time() - t:.0f} s", flush=True)
    pickle.dump(res, open(out, "wb"))


# -- entry rules: the live X is BASE; each variant changes a few of its numbers
BASE = dict(lo=60, hi=120, two=True, indep=5, new=2, newup=True, keep=0.8, top=0.30, net60=True, rise30=1.6, rise0=5.0,
            real=2.0, mc_lo=0.0, mc_hi=1e9)


def passes(r, v) -> bool:
    (age, n15, n15p, n60, ind, new, newp, b15, b15p, top, r30, r0, ds, d30, cs, real, buyers, mc) = r
    return (v["lo"] <= age <= v["hi"] and n15 > 0 and (n15p > 0 or not v["two"]) and ind >= v["indep"]
            and new >= v["new"] and (new >= newp or not v["newup"]) and b15 >= v["keep"] * b15p and top <= v["top"]
            and (n60 >= 0 or not v["net60"]) and r30 <= v["rise30"] and r0 <= v["rise0"] and ds <= 0.20 and not d30
            and cs <= F.CLUSTER_SELL and real >= v["real"] and v["mc_lo"] <= mc < v["mc_hi"])


def sim(px, k, e):
    """px: [(t, price)], entry at index k. e: sl, arm, trail, hold, (scale: x2 sell half, the rest trails)."""
    p0, t0, pk, got, left = px[k][1], px[k][0], 1.0, 0.0, 1.0
    for j in range(k + 1, len(px)):
        t, m = px[j][0], px[j][1] / p0
        if t - t0 > e["hold"]:
            return got + left * px[j - 1][1] / p0 - COST
        pk = max(pk, m)
        if m <= 1 - e["sl"] and left == 1.0:
            return m - COST
        if e.get("scale") and left == 1.0 and m >= 2.0:
            got, left = 1.0, 0.5
        if pk >= 1 + e["arm"] and m <= pk * (1 - e["trail"]):
            return got + left * m - COST
    return got + left * px[-1][1] / p0 - COST


def stats(r):
    if not r:
        return dict(n=0, avg=0, no3=0, win=0, pf=0)
    s = sorted(r)
    w, l = sum(x for x in r if x > 0), -sum(x for x in r if x <= 0)
    return dict(n=len(r), avg=st.mean(r), no3=st.mean(s[:-3]) if len(s) > 3 else 0, win=sum(x > 0 for x in r) / len(r),
                pf=w / l if l else 0)


def fmt(s):
    return f"n {s['n']:4d} TB {s['avg']:+6.1%} bỏ3 {s['no3']:+6.1%} thắng {s['win']:3.0%} PF {s['pf']:4.2f}"


def main(dbp: str, cache: str, lat: str = "3") -> None:
    if not Path(cache).exists():
        build(dbp, cache)
    data = pickle.load(open(cache, "rb"))
    lat_s = float(lat)
    split = sorted(x[1] for x in data)[len(data) * 2 // 3]
    print(f"{len(data)} coins · train < {time.strftime('%d/%m %H:%M', time.localtime(split))} <= test · latency {lat_s:.0f} s "
          f"· cost {COST:.1%}\n")
    grid = dict(win=[(60, 120), (30, 90), (45, 120), (60, 180), (90, 180)], indep=[5, 8, 12], top=[0.30, 0.20],
                rise=[(1.6, 5.0), (1.3, 3.0)], mc=[(0, 1e9), (0, 40), (25, 60)])
    exits = {"X (live)": dict(sl=0.20, arm=0.20, trail=0.20, hold=900),
             "sl15": dict(sl=0.15, arm=0.20, trail=0.20, hold=900),
             "sl30": dict(sl=0.30, arm=0.20, trail=0.20, hold=900),
             "arm30/tr25": dict(sl=0.20, arm=0.30, trail=0.25, hold=900),
             "arm50/tr30 30p": dict(sl=0.20, arm=0.50, trail=0.30, hold=1800),
             "nhanh 5p": dict(sl=0.20, arm=0.20, trail=0.15, hold=300),
             "x2 bán nửa 60p": dict(sl=0.25, arm=1.0, trail=0.35, hold=3600, scale=True)}
    entries = {}
    for wn, ind, top, rise, mc in itertools.product(*grid.values()):
        v = dict(BASE, lo=wn[0], hi=wn[1], indep=ind, top=top, rise30=rise[0], rise0=rise[1], mc_lo=mc[0], mc_hi=mc[1])
        entries[f"{wn[0]}-{wn[1]}s ví≥{ind} top≤{top:.0%} dựng{rise[0]} mc{mc[0]}-{mc[1] if mc[1] < 1e8 else '∞'}"] = v
    res = []
    for en, v in entries.items():
        picks = []
        for m, t0, rows, px in data:
            r = next((r for r in rows if passes(r, v)), None)
            if r is None:
                continue
            k = bisect.bisect_left([p[0] for p in px], t0 + r[0] + lat_s)
            if k < len(px) - 1:
                picks.append((t0, px, k))
        for xn, e in exits.items():
            tr_ = [sim(px, k, e) - 1 for t0, px, k in picks if t0 < split]
            te = [sim(px, k, e) - 1 for t0, px, k in picks if t0 >= split]
            res.append((en, xn, stats(tr_), stats(te)))
    base = next(r for r in res if r[0].startswith("60-120s ví≥5 top≤30% dựng1.6 mc0-∞") and r[1] == "X (live)")
    print(f"X đang chạy   TRAIN {fmt(base[2])}\n              TEST  {fmt(base[3])}\n")
    ok = sorted((r for r in res if r[2]["n"] >= MIN_N), key=lambda r: -r[2]["no3"])
    print(f"Top 20 theo TRAIN (bỏ top3), n train >= {MIN_N}  — và kết quả của chính biến thể đó trên TEST:")
    for en, xn, a, b in ok[:20]:
        print(f"  {en:44s} | {xn:14s}\n      TRAIN {fmt(a)}\n      TEST  {fmt(b)}")
    pos = [r for r in ok[:20] if r[3]["n"] >= 20 and r[3]["no3"] > 0]
    print(f"\n{len(pos)}/20 biến thể tốt nhất TRAIN còn dương (bỏ top3) trên TEST với n test >= 20")
    by_exit = collections.defaultdict(list)
    for en, xn, a, b in res:
        if a["n"] >= MIN_N:
            by_exit[xn].append((a["no3"], b["no3"]))
    print("\nTheo cách thoát (trung vị qua mọi cách vào, bỏ top3):  " +
          "  ".join(f"{k}: train {st.median(x[0] for x in v):+.1%} test {st.median(x[1] for x in v):+.1%}" for k, v in by_exit.items()))


if __name__ == "__main__":
    main(*sys.argv[1:])
