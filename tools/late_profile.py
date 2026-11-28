"""Entering LATER (5 / 10 / 15 min after launch): what do the winners have in common at that moment? Read only.

Coins: pump.fun still trading at the mark (a trade in the last 60 s) and still on the curve. Winner = the best price
in the 60 min after the mark >= WIN_X x the price at the mark. Profit = a real exit from the mark + LAT_S (stop -25 %,
from +30 % trailing 25 %, 60 min) net of COST. Traits: the x_traits set + the coin's whole path so far (peak, fall from
the peak, time since the peak, flow and new buyers over 1 / 2 / 5 min, holders...).
For each mark: coverage of the winners vs share of losers per trait (90 % cover), then rules made of the best traits
chosen on TRAIN (first 2/3 of the coins in time) and their profit on TEST.
usage: python -X utf8 tools/late_profile.py <insiders_track.db> <cache.pkl> [win_x]"""
from __future__ import annotations

import bisect
import collections
import itertools
import multiprocessing as mp
import os
import pickle
import sqlite3
import statistics as st
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from insiders import flow as F  # noqa: E402
from x_traits import traits  # noqa: E402

MARKS = (300, 600, 900)
LAT_S, COST, SL, ARM, TRAIL, HOLD = float(os.environ.get("LAT_S") or 10), 0.055, 0.25, 0.30, 0.25, 3600
SUPPLY = 1e9
GRAD_SOL = 85.0                                                  # real SOL at which the curve completes (approx.)


def exit_(px, k):
    p0, t0, pk = px[k][1], px[k][0], 1.0
    for j in range(k + 1, len(px)):
        t, m = px[j][0], px[j][1] / p0
        if t - t0 > HOLD:
            return px[j - 1][1] / p0 - 1 - COST
        pk = max(pk, m)
        if m <= 1 - SL or (pk >= 1 + ARM and m <= pk * (1 - TRAIL)):
            return m - 1 - COST
    return px[-1][1] / p0 - 1 - COST


def path(tr, t0, t):
    """The whole path so far: peak, fall, flows and buyers over longer windows."""
    ps = [x[5] for x in tr]
    pk_i = max(range(len(ps)), key=lambda i: ps[i])
    first = {}
    for x in tr:
        if x[2] and not x[7]:
            first.setdefault(x[1], x[0])

    def win(s):
        xs = [x for x in tr if x[0] > t - s]
        b = sum(x[3] for x in xs if x[2] and not x[7])
        se = sum(x[3] for x in xs if not x[2])
        return b - se, b, sum(1 for v in first.values() if v > t - s), len(xs)
    out = {}
    for s, lbl in ((60, "1p"), (120, "2p"), (300, "5p")):
        net, buy, new, n = win(s)
        out[f"net flow {lbl} (SOL)"] = net
        out[f"lực mua {lbl} (SOL)"] = buy
        out[f"người mua mới {lbl}"] = new
        out[f"số lệnh {lbl}"] = n
    out["đỉnh so với giá mở (x)"] = ps[pk_i] / ps[0]
    out["giá hiện tại / đỉnh"] = ps[-1] / ps[pk_i]
    out["phút từ lúc đỉnh"] = (t - tr[pk_i][0]) / 60
    out["MC đỉnh (SOL)"] = ps[pk_i] * SUPPLY
    lo_after = min(ps[pk_i:])
    out["hồi từ đáy sau đỉnh (x)"] = ps[-1] / lo_after
    held = collections.defaultdict(float)
    for x in tr:
        held[x[1]] += x[4] if x[2] else -x[4]
    out["số holder (> 0.1% cung)"] = sum(v > SUPPLY * 0.001 for v in held.values())
    out["tiến độ curve (%)"] = F.real_sol(ps[-1]) / GRAD_SOL
    return out


def _coin(args):
    m, t0, cslot, tr = args
    tr8 = [x[:8] for x in tr]
    ts = [x[0] for x in tr8]
    res = {}
    for mk in MARKS:
        i = bisect.bisect_right(ts, t0 + mk) - 1
        if i < 20 or t0 + mk - ts[i] > 60 or i >= len(tr8) - 1:
            continue
        if F.real_sol(tr8[i][5]) >= GRAD_SOL * 0.95:
            continue                                              # about to leave the curve: no curve trades after
        sub = tr8[:i + 1]
        f = F.features(sub, t0, cslot, t0 + mk)
        tv = traits(sub, t0, cslot, f, len({y[1] for y in tr[:i + 1] if y[8]}))
        for k in ("lệnh 15s đầu", "giờ UTC", "lực mua 15s / 15s trước"):
            tv.pop(k, None)
        tv.update(path(sub, t0, t0 + mk))
        jj = bisect.bisect_right(ts, t0 + mk + HOLD + 60)
        best = max(x[5] for x in tr8[i:jj]) / tr8[i][5]
        k = bisect.bisect_left(ts, t0 + mk + LAT_S)
        if k >= jj - 1:
            continue
        res[mk] = (best, exit_([(x[0], x[5]) for x in tr8[k:jj]], 0), tv)
    return (m, t0, res) if res else None


def build(dbp, cache):
    db = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=60)
    coins = {m: (t0, sl) for m, t0, sl in db.execute("SELECT mint, t_create, create_slot FROM nc_coin WHERE platform='pump.fun'")}
    by = collections.defaultdict(list)
    for m, t, w, b, s, tok, p, sl, dev, sm in db.execute("SELECT mint, t, wallet, buy, sol, tokens, price, slot, dev, smart "
                                                          "FROM nc_trade WHERE price > 0 ORDER BY mint, t"):
        by[m].append((t, w, b, s, tok, p, sl, dev, sm or 0))
    jobs = [(m, coins[m][0], coins[m][1], tr) for m, tr in by.items() if m in coins and len(tr) >= 20]
    with mp.Pool(max(1, mp.cpu_count() - 2)) as pool:
        res = [r for r in pool.imap_unordered(_coin, jobs, chunksize=10) if r]
    pickle.dump(res, open(cache, "wb"))


def pl(rs):
    if len(rs) < 5:
        return f"n {len(rs)}"
    r = sorted(x[2] for x in rs)
    W, L = sum(x for x in r if x > 0), -sum(x for x in r if x <= 0)
    return (f"n {len(r):4d} TB {st.mean(r):+6.1%} bỏ3 {st.mean(r[:-3]):+6.1%} thắng {sum(x > 0 for x in r) / len(r):3.0%} "
            f"PF {W / L if L else 0:4.2f}")


def main(dbp, cache, win_x="2"):
    if not Path(cache).exists():
        build(dbp, cache)
    data = sorted(pickle.load(open(cache, "rb")), key=lambda r: r[1])
    wx = float(win_x)
    cut = data[len(data) * 2 // 3][1]
    for mk in MARKS:
        rows = [(r[1],) + r[2][mk] for r in data if mk in r[2]]          # (t0, best, ret, traits)
        w = [r for r in rows if r[1] >= wx]
        l = [r for r in rows if r[1] < wx]
        print(f"=== vào lúc {mk // 60} phút: {len(rows)} coin còn sống · thắng (x{wx:g} trong 60p) {len(w)} = {len(w) / len(rows):.0%}"
              f" · mua tất cả: {pl(rows)}")
        res = []
        for n in rows[0][3]:
            wv = sorted(r[3][n] for r in w)
            lv = [r[3][n] for r in l]
            hi = st.median(wv) >= st.median(lv)
            q = wv[int(len(wv) * 0.1)] if hi else wv[int(len(wv) * 0.9) - 1]
            ok = (lambda v, q=q, hi=hi: v >= q if hi else v <= q)
            pw, plo = sum(ok(v) for v in wv) / len(wv), sum(ok(v) for v in lv) / len(lv)
            res.append((n, q, hi, pw, plo, st.median(wv), st.median(lv)))
        res.sort(key=lambda x: -(x[3] - x[4]))
        print(f"  {'đặc điểm (90% coin thắng đạt)':34s} {'ngưỡng':>9s} thua đạt  trung vị thắng / thua")
        for n, q, hi, pw, plo, mw, ml in res[:10]:
            print(f"  {n:34s} {('≥' if hi else '≤') + f'{q:.3g}':>9s} {plo:7.0%}   {mw:.3g} / {ml:.3g}")
        # rules from the strongest traits, cut points = winners' 25 / 50 % on TRAIN, judged on TEST
        tr_ = [r for r in rows if r[0] < cut]
        te = [r for r in rows if r[0] >= cut]
        top = [x[0] for x in res[:8]]
        cand = []
        for k in (1, 2, 3):
            for combo in itertools.combinations(top, k):
                for qq in (0.25, 0.5):
                    rule = []
                    for n in combo:
                        hi = next(x[2] for x in res if x[0] == n)
                        wv = sorted(r[3][n] for r in tr_ if r[1] >= wx)
                        if not wv:
                            break
                        rule.append((n, wv[int(len(wv) * qq)] if hi else wv[int(len(wv) * (1 - qq)) - 1], hi))
                    sel = lambda r, rule=rule: all((r[3][n] >= q) if hi else (r[3][n] <= q) for n, q, hi in rule)
                    a = [r for r in tr_ if sel(r)]
                    if len(a) >= 60:
                        cand.append((st.mean(sorted(x[2] for x in a)[:-3]), rule, a, [r for r in te if sel(r)]))
        cand.sort(key=lambda x: -x[0])
        print(f"  luật tốt nhất trên TRAIN (chọn từ 8 đặc điểm trên) và kết quả TEST — thoát: cắt -25%, +30% trailing 25%, 60p:")
        print(f"     mua tất cả      TRAIN {pl(tr_)}\n                     TEST  {pl(te)}")
        for score, rule, a, b in cand[:5]:
            txt = " & ".join(f"{n} {'≥' if hi else '≤'}{q:.3g}" for n, q, hi in rule)
            print(f"   - {txt}\n        TRAIN {pl(a)}\n        TEST  {pl(b)}")
        print()


if __name__ == "__main__":
    main(*sys.argv[1:])
