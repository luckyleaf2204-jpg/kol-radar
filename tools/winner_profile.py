"""Profile of the WINNERS over a coin's life (read only, research): what do 80-90 % of the coins that ran have in
common, at 15 / 30 / 60 / 120 s after launch, and how many losers have it too?

Coins: pump.fun, >= 8 trades by 60 s and still trading at 60 s. Winner = the best price in the 60 min after the 60 s
mark >= WIN_X x the price at 60 s (a buyer at 60 s could have made WIN_X). For each trait at each mark: the value that
COVER of the winners reach (their 10th / 20th percentile on the good side), the share of losers that reach it too,
and the precision (winners / all coins past it) against the base rate. Then all 90 %-traits of one mark together.
usage: python -X utf8 tools/winner_profile.py <insiders_track.db> <cache.pkl> [win_x]"""
from __future__ import annotations

import bisect
import collections
import multiprocessing as mp
import pickle
import sqlite3
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from insiders import flow as F  # noqa: E402
from x_traits import traits  # noqa: E402

MARKS = (15, 30, 60, 120)


def _coin(args):
    m, t0, cslot, tr = args
    tr8 = [x[:8] for x in tr]
    ts = [x[0] for x in tr8]
    i60 = bisect.bisect_right(ts, t0 + 60) - 1
    if i60 < 7 or i60 >= len(tr8) - 1 or t0 + 60 - ts[i60] > 30:
        return None
    p60 = tr8[i60][5]
    j = bisect.bisect_right(ts, t0 + 60 + 3600)
    best = max(x[5] for x in tr8[i60:j]) / p60
    out = {}
    for mk in MARKS:
        i = bisect.bisect_right(ts, t0 + mk) - 1
        if i < 2:
            continue
        sub = tr8[:i + 1]
        f = F.features(sub, t0, cslot, t0 + mk)
        jj = bisect.bisect_right(ts, t0 + mk + 3600)
        b_mk = max(x[5] for x in tr8[i:jj]) / tr8[i][5]          # the winner is judged from THIS mark's price (no look-ahead)
        out[mk] = (b_mk, traits(sub, t0, cslot, f, len({y[1] for y in tr[:i + 1] if y[8]})))
    return m, t0, best, out


def build(dbp, cache):
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=60)
    coins = {m: (t0, sl) for m, t0, sl in db.execute("SELECT mint, t_create, create_slot FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev, sm in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev, smart "
                                                          "FROM nc_trade WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev, sm or 0))
    jobs = [(m, coins[m][0], coins[m][1], tr) for m, tr in by.items() if m in coins and len(tr) >= 8]
    with mp.Pool(max(1, mp.cpu_count() - 2)) as pool:
        res = [r for r in pool.imap_unordered(_coin, jobs, chunksize=20) if r]
    pickle.dump(res, open(cache, "wb"))


def main(dbp, cache, win_x="3"):
    if not Path(cache).exists():
        build(dbp, cache)
    data = pickle.load(open(cache, "rb"))
    wx = float(win_x)
    win = [r for r in data if r[2] >= wx]
    base = len(win) / len(data)
    print(f"{len(data)} coin còn sống lúc 60 giây · thắng (đạt x{wx:g} so với giá lúc 60s trong 60 phút): {len(win)} = {base:.1%}\n")
    for mk in MARKS:
        rows = [(r[0], r[1], r[3][mk][0], {mk: r[3][mk][1]}) for r in data if mk in r[3]]
        w = [r for r in rows if r[2] >= wx]
        l = [r for r in rows if r[2] < wx]
        if len(w) < 20:
            continue
        print(f"=== mốc {mk} giây sau mở bán: {len(w)} thắng / {len(l)} thua")
        res = []
        for n in rows[0][3][mk]:
            if n == "giờ UTC":
                continue
            wv = sorted(r[3][mk][n] for r in w)
            lv = [r[3][mk][n] for r in l]
            med_w, med_l = st.median(wv), st.median(lv)
            hi = med_w >= med_l                                # which side is good for this trait
            for cover in (0.9, 0.8):
                q = wv[int(len(wv) * (1 - cover))] if hi else wv[int(len(wv) * cover) - 1]
                passl = sum((v >= q) if hi else (v <= q) for v in lv) / len(lv)
                passw = sum((v >= q) if hi else (v <= q) for v in wv) / len(wv)
                prec = passw * len(w) / (passw * len(w) + passl * len(l))
                res.append((n, cover, q, hi, passw, passl, prec, med_w, med_l))
        res.sort(key=lambda x: -(x[4] - x[5]))
        print(f"  {'đặc điểm':32s} {'ngưỡng':>10s}  thắng đạt  thua đạt  chính xác (gốc {len(w) / len(rows):.0%})   trung vị thắng / thua")
        for n, cover, q, hi, pw, pl, pr, mw, ml in [x for x in res if x[1] == 0.9][:10]:
            print(f"  {n:32s} {('≥' if hi else '≤') + f'{q:.3g}':>10s}  {pw:7.0%}  {pl:8.0%}  {pr:9.1%}               {mw:.3g} / {ml:.3g}")
        best9 = [x for x in res if x[1] == 0.9][:6]
        for k in (2, 3, 4, 6):
            sel = best9[:k]
            ok = lambda r: all((r[3][mk][n] >= q) if hi else (r[3][mk][n] <= q) for n, c, q, hi, *_ in sel)
            pw = sum(ok(r) for r in w) / len(w)
            pl = sum(ok(r) for r in l) / len(l)
            pr = pw * len(w) / max(1e-9, pw * len(w) + pl * len(l))
            print(f"  gộp {k} đặc điểm đầu: thắng đạt {pw:.0%} · thua đạt {pl:.0%} · chính xác {pr:.1%} "
                  f"(x{pr / (len(w) / len(rows)):.1f} so với gốc)")
        print()


if __name__ == "__main__":
    main(*sys.argv[1:])
