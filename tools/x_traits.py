"""What do the WINNERS of an X-like entry have in common, that the losers have less of? Read only, research.

Population: every pump.fun coin, at the first second of age 60..180 s with net flow > 0 in the last 15 s, >= 5
independent buyers and >= 2 real SOL (a loose X, so there are thousands of cases). Entry LAT_S later at the real
trade price; outcome = the live X exit (stop -20 %, from +20 % trailing 20 %, 15 min) net of COST, and the best
price within 15 min (MFE). At the signal ~40 traits of the coin so far (flow, order sizes, bots, snipers, holders,
flippers, smart wallets...). For each trait: rank correlation with the outcome and the result by fifths, measured on
TRAIN (coins of the first 2/3 of the time) and again on TEST (last 1/3) with TRAIN's cut points. Only a trait that
points the same way on both is worth anything.
usage: python -X utf8 tools/x_traits.py <insiders_track.db> <cache.pkl>"""
from __future__ import annotations

import bisect
import collections
import multiprocessing as mp
import pickle
import sqlite3
import statistics as st
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insiders import flow as F  # noqa: E402

LAT_S, COST, SL, ARM, TRAIL, HOLD = float(__import__("os").environ.get("LAT_S") or 3), 0.055, 0.20, 0.20, 0.20, 900
SUPPLY = 1e9


def outcome(px, k):
    p0, t0, pk = px[k][1], px[k][0], 1.0
    for j in range(k + 1, len(px)):
        t, m = px[j][0], px[j][1] / p0
        if t - t0 > HOLD:
            return px[j - 1][1] / p0 - 1 - COST, pk
        pk = max(pk, m)
        if m <= 1 - SL:
            return m - 1 - COST, pk
        if pk >= 1 + ARM and m <= pk * (1 - TRAIL):
            return m - 1 - COST, pk
    return px[-1][1] / p0 - 1 - COST, pk


def traits(tr, t0, cslot, f, smart_n):
    t = f["t"]
    b = [x for x in tr if x[2] and not x[7]]
    s = [x for x in tr if not x[2]]
    bs = [x[3] for x in b]
    first, nbuys = {}, collections.Counter()
    for x in b:
        first.setdefault(x[1], x)
        nbuys[x[1]] += 1
    cluster = {w for w, x in first.items() if x[6] == cslot or x[0] - t0 <= F.EARLY_S}
    held = collections.defaultdict(float)
    for x in tr:
        held[x[1]] += x[4] if x[2] else -x[4]
    hold = sorted((v for w, v in held.items() if v > 0), reverse=True)
    devs = {x[1] for x in tr if x[7]}
    dev_hold = sum(held[w] for w in devs)
    sellers = {x[1] for x in s}
    slots = collections.Counter(x[6] for w, x in first.items() if w not in cluster)
    ps = [x[5] for x in tr]
    l30 = [x for x in tr if x[0] > t - 30]
    p_first15 = [x for x in tr if x[0] - t0 <= 15]
    dev_buy = sum(x[3] for x in tr if x[7] and x[2])
    w = f["w"]
    return {
        "tuổi lúc tín hiệu (s)": f["age"],
        "MC lúc tín hiệu (SOL)": f["price"] * SUPPLY,
        "giá so với giá mở (x)": f["price"] / f["p0"] if f["p0"] else 1,
        "giá tăng 30s (x)": f["rise_30"],
        "cách đỉnh hiện tại (%)": 1 - f["price"] / max(ps),
        "SOL thật trong curve": f["real_sol"],
        "net flow 15s": w["15"]["net"], "net flow 60s": w["60"]["net"],
        "lực mua 15s / 15s trước": w["15"]["buy"] / w["15p"]["buy"] if w["15p"]["buy"] else 9,
        "người mua mới 15s": w["15"]["new"],
        "ví độc lập": f["independent"], "tổng ví mua": len(first),
        "1 ví lớn nhất % lực mua 60s": f["top_share"],
        "số lệnh": len(tr), "lệnh/giây 30s cuối": len(l30) / 30,
        "tỉ lệ lệnh bán": len(s) / len(tr),
        "SOL bán / SOL mua": sum(x[3] for x in s) / sum(bs) if bs else 0,
        "cỡ lệnh mua TB (SOL)": st.mean(bs) if bs else 0,
        "cỡ lệnh mua trung vị": st.median(bs) if bs else 0,
        "% lệnh mua < 0.05 SOL (bụi/bot)": sum(v < 0.05 for v in bs) / len(bs) if bs else 0,
        "% lệnh mua >= 1 SOL": sum(v >= 1 for v in bs) / len(bs) if bs else 0,
        "lệnh mua lớn nhất (SOL)": max(bs) if bs else 0,
        "% ví mua lại >= 3 lần": sum(c >= 3 for c in nbuys.values()) / len(nbuys) if nbuys else 0,
        "% ví mua đã bán (lướt)": len(sellers & set(first)) / len(first) if first else 0,
        "ví nhóm mở màn": len(cluster),
        "nhóm mở màn còn giữ % cung": sum(max(0, held[w]) for w in cluster) / SUPPLY,
        "top10 holder % cung": sum(hold[:10]) / SUPPLY,
        "top1 holder % cung": (hold[0] if hold else 0) / SUPPLY,
        "dev mua ban đầu (SOL)": dev_buy,
        "dev còn giữ % cung": max(0, dev_hold) / SUPPLY,
        "dev đã bán %": f["dev_sold"],
        "lệnh 15s đầu": len(p_first15),
        "nhiều ví mua cùng slot (max)": max(slots.values()) if slots else 0,
        "ví thông minh": smart_n,
        "giờ UTC": time.gmtime(t0).tm_hour,
    }


def _coin(args):
    m, t0, cslot, tr = args          # tr: (t, wallet, buy, sol, tokens, price, slot, dev, smart)
    tr8 = [x[:8] for x in tr]
    for i, x in enumerate(tr8):
        age = x[0] - t0
        if age > 180:
            return None
        if age < 60 or (i + 1 < len(tr8) and tr8[i + 1][0] == x[0]):
            continue
        f = F.features(tr8[:i + 1], t0, cslot, x[0])
        if not (f["w"]["15"]["net"] > 0 and f["independent"] >= 5 and f["real_sol"] >= 2):
            continue
        ts = [y[0] for y in tr8]
        k = bisect.bisect_left(ts, x[0] + LAT_S)
        if k >= len(tr8) - 1:
            return None
        j = bisect.bisect_right(ts, x[0] + HOLD + 60)
        px = [(y[0], y[5]) for y in tr8[k:j]]
        if len(px) < 2:
            return None                                      # no trade within 15 min of the entry
        ret, mfe = outcome(px, 0)
        smart_n = len({y[1] for y in tr[:i + 1] if y[8]})
        return m, t0, ret, mfe, traits(tr8[:i + 1], t0, cslot, f, smart_n), F.x_check(f) == []
    return None


def build(dbp, out):
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=60)
    coins = {m: (t0, sl) for m, t0, sl in db.execute("SELECT mint, t_create, create_slot FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev, sm in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev, smart "
                                                          "FROM nc_trade WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev, sm or 0))
    jobs = [(m, coins[m][0], coins[m][1], tr) for m, tr in by.items()
            if m in coins and sum(1 for x in tr if x[0] - coins[m][0] <= 180) >= 8]
    print(f"{len(jobs)} coins to judge", flush=True)
    with mp.Pool(max(1, mp.cpu_count() - 2)) as pool:
        res = [r for r in pool.imap_unordered(_coin, jobs, chunksize=20) if r]
    pickle.dump(res, open(out, "wb"))


def spearman(a, b):
    def rk(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        for n, i in enumerate(o):
            r[i] = n
        return r
    if len(a) < 10:
        return 0.0
    ra, rb = rk(a), rk(b)
    ma, mb = st.mean(ra), st.mean(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return num / den if den else 0.0


def main(dbp, cache):
    if not Path(cache).exists():
        build(dbp, cache)
    data = sorted(pickle.load(open(cache, "rb")), key=lambda r: r[1])
    cut = data[len(data) * 2 // 3][1]
    tr_, te = [r for r in data if r[1] < cut], [r for r in data if r[1] >= cut]
    win = lambda rs: sum(r[2] > 0 for r in rs) / len(rs)
    print(f"{len(data)} lần vào (X lỏng) · train {len(tr_)} / test {len(te)} · tách lúc {time.strftime('%d/%m %H:%M', time.localtime(cut))}")
    print(f"  cả tập: TB {st.mean(r[2] for r in data):+.1%}  thắng {win(data):.0%}  đỉnh >= +50% trong 15p: "
          f"{sum(r[3] >= 1.5 for r in data) / len(data):.0%}   (X thật trong tập: n {sum(r[5] for r in data)})\n")
    names = list(data[0][4])
    rows = []
    for n in names:
        a = spearman([r[4][n] for r in tr_], [r[2] for r in tr_])
        b = spearman([r[4][n] for r in te], [r[2] for r in te])
        rows.append((n, a, b))
    rows.sort(key=lambda x: -abs(x[1]))
    print("Tương quan hạng với kết quả (+ = càng cao càng tốt), TRAIN | TEST — cùng dấu và |r| >= 0.05 mới đáng xét:")
    for n, a, b in rows:
        ok = "  <- giữ được" if a * b > 0 and abs(a) >= 0.05 and abs(b) >= 0.05 else ""
        print(f"  {n:32s} {a:+.3f} | {b:+.3f}{ok}")
    print("\nTheo 5 nhóm (ngưỡng lấy từ TRAIN) — TB kết quả / tỉ lệ thắng, TRAIN || TEST:")
    for n, a, b in rows[:14]:
        v = sorted(r[4][n] for r in tr_)
        qs = [v[len(v) * i // 5] for i in range(1, 5)]
        out = []
        for part in (tr_, te):
            g = collections.defaultdict(list)
            for r in part:
                g[bisect.bisect_right(qs, r[4][n])].append(r[2])
            out.append("  ".join(f"{st.mean(g[i]):+5.1%}/{sum(x > 0 for x in g[i]) / len(g[i]):2.0%}" if g[i] else "   -   " for i in range(5)))
        print(f"  {n:32s} ngưỡng {', '.join(f'{q:.3g}' for q in qs)}\n      TRAIN {out[0]}\n      TEST  {out[1]}")


if __name__ == "__main__":
    main(*sys.argv[1:])
